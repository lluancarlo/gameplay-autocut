"""Train and test the menu detector (src/moments/menus.py) on the labelled recordings in eval/.

Developer tooling: none of this is in the app or the .exe.

    python tools/menu_detector.py train                 # train-split recordings -> config/games/gta6/menus.npz
    python tools/menu_detector.py --game wardogs train-sparse   # sparse frame labels (1 frame / 25 s)
    python tools/menu_detector.py test                  # score it on the tune split, against today's menu score
    python tools/menu_detector.py test --rec gta6-sample-01 --show

A recording's `non_gameplay` spans are the menu seconds; everything else in its
`reviewed_spans` is gameplay. Frames within `--edge` seconds of a span edge are
left out of training and of the scores: a fade is neither, and labels drawn at
one frame per second are only that precise.

Training is an L2-regularised logistic regression on the SigLIP 2 frame
embeddings (Newton's method, no extra dependency). Each recording weighs the
same, and inside one recording menu and gameplay frames weigh the same, so a
5-minute pause screen does not drown out a 3-second map check. The
regularisation is chosen by leaving one recording out at a time; the tune split
is never used for any choice.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config, video_io  # noqa: E402
from src.evaluation.dataset import EvalSet, default_folder  # noqa: E402
from src.moments import concepts, engine, menus, vision, visual  # noqa: E402

LAMBDAS = (1e-7, 1e-6, 1e-5, 1e-4, 1e-3)   # unit-length 768-d embeddings need large weights
MIN_PRECISION = 0.99


@dataclass
class Data:
    rec_id: str
    emb: vision.Embeddings
    n: int
    spans: list[tuple[float, float]]
    reviewed: list[tuple[float, float]]

    def inside(self, t: np.ndarray, spans) -> np.ndarray:
        out = np.zeros(len(t), dtype=bool)
        for a, b in spans:
            out |= (t >= a) & (t < b)
        return out

    def near_edge(self, t: np.ndarray, edge: float) -> np.ndarray:
        out = np.zeros(len(t), dtype=bool)
        for a, b in self.spans:
            out |= (np.abs(t - a) < edge) | (np.abs(t - b) < edge)
        return out

    def frames(self, edge: float) -> tuple[np.ndarray, np.ndarray]:
        """(vectors, labels) of the frames that count."""
        t = self.emb.times.astype(np.float64)
        keep = self.inside(t, self.reviewed) & ~self.near_edge(t, edge)
        return self.emb.vectors[keep].astype(np.float32), self.inside(t, self.spans)[keep]

    def seconds(self, edge: float) -> tuple[np.ndarray, np.ndarray]:
        """(truth per second, which seconds count) -- a second is judged by its middle."""
        mid = np.arange(self.n) + 0.5
        return self.inside(mid, self.spans), self.inside(mid, self.reviewed) & ~self.near_edge(mid, edge)


def load_data(es: EvalSet, rec_id: str, cfg: dict) -> Data:
    entry = es.entries()[rec_id]
    labels = es.read_labels(rec_id)
    path = es.video(entry)
    track = int(entry.get("track", 0))
    voice = entry.get("voice_track")
    cache = engine._cache_dir(path, track, track if voice is None else int(voice))
    emb = vision.load_cached(cache, cfg["vision"])
    if emb is None:
        print(f"   {rec_id}: no embeddings cached, running the vision pass…")
        cache.mkdir(parents=True, exist_ok=True)
        emb = vision.embed(path, float(labels["duration"]), cfg["vision"], log=print, progress=lambda *a: None,
                           cancel=video_io.Canceller())
        vision.save(cache, emb)
    n = int(np.ceil(float(labels["duration"])))
    return Data(rec_id, emb, n, [tuple(s) for s in labels["non_gameplay"]],
                [tuple(s) for s in labels["reviewed_spans"]] or [(0.0, float(labels["duration"]))])


def fit(sets: list[tuple[np.ndarray, np.ndarray]], lam: float, iterations: int = 30) -> tuple[np.ndarray, float]:
    """Weighted logistic regression by Newton's method. Each recording, and each class in it, weighs the same."""
    xs, ys, ws = [], [], []
    for x, y in sets:
        w = np.zeros(len(y))
        for cls in (True, False):
            count = int((y == cls).sum())
            if count:
                w[y == cls] = 1.0 / count
        xs.append(x)
        ys.append(y.astype(np.float64))
        ws.append(w)
    x = np.hstack([np.concatenate(xs).astype(np.float64), np.ones((sum(len(v) for v in ys), 1))])
    y, w = np.concatenate(ys), np.concatenate(ws)
    w = w / w.sum()
    beta = np.zeros(x.shape[1])
    ridge = np.full(x.shape[1], lam)
    ridge[-1] = 0.0  # the bias is not shrunk
    for _ in range(iterations):
        p = 1.0 / (1.0 + np.exp(-np.clip(x @ beta, -30, 30)))
        grad = x.T @ (w * (p - y)) + ridge * beta
        hess = (x * (w * p * (1 - p))[:, None]).T @ x + np.diag(ridge)
        step = np.linalg.solve(hess, grad)
        beta -= step
        if np.abs(step).max() < 1e-6:
            break
    return beta[:-1].astype(np.float32), float(beta[-1])


@dataclass
class Score:
    tp: int
    fp: int
    fn: int
    counted: int

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else float("nan")

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else float("nan")

    def __add__(self, other: "Score") -> "Score":
        return Score(self.tp + other.tp, self.fp + other.fp, self.fn + other.fn, self.counted + other.counted)


def score(pred: np.ndarray, truth: np.ndarray, counted: np.ndarray) -> Score:
    p, t = pred[counted], truth[counted]
    return Score(int((p & t).sum()), int((p & ~t).sum()), int((~p & t).sum()), int(counted.sum()))


def runs(flags: np.ndarray) -> list[tuple[int, int]]:
    out, t = [], 0
    while t < len(flags):
        if flags[t]:
            u = t
            while u < len(flags) and flags[u]:
                u += 1
            out.append((t, u))
            t = u
        else:
            t += 1
    return out


def clock(s: float) -> str:
    return f"{int(s) // 60:02d}:{int(s) % 60:02d}"


def fmt(s: Score) -> str:
    return (f"precision {s.precision:6.1%}  recall {s.recall:6.1%}  "
            f"gameplay cut {s.fp:4d} s  menu missed {s.fn:4d} s  (of {s.counted} s judged)")


def train(args) -> int:
    cfg = config.load("moments")
    es = EvalSet(args.folder)
    ids = [r for r, e in es.entries().items() if e["split"] == "train" and e["game"] == args.game]
    if len(ids) < 2:
        print(f"Need at least 2 train-split recordings for {args.game}, found {ids}")
        return 1
    data = [load_data(es, r, cfg) for r in ids]
    sets = [d.frames(args.edge) for d in data]
    for d, (x, y) in zip(data, sets):
        print(f"   {d.rec_id}: {len(y):,} frames, {int(y.sum()):,} menu / {int((~y).sum()):,} gameplay")
    mcfg = cfg["menus"]

    print("\nLeave one recording out (per-second scores after smoothing):")
    best = None
    for lam in LAMBDAS:
        total = Score(0, 0, 0, 0)
        parts = []
        for i, d in enumerate(data):
            w, b = fit([s for j, s in enumerate(sets) if j != i], lam)
            det = menus.Detector(args.game, w, b, vision.ENCODER_ID, {})
            _prob, pred = menus.detect(d.emb, d.n, det, mcfg)
            truth, counted = d.seconds(args.edge)
            s = score(pred, truth, counted)
            parts.append(f"{d.rec_id}: P {s.precision:.1%} R {s.recall:.1%} FP {s.fp}s")
            total = total + s
        print(f"  lambda {lam:g}: {fmt(total)}")
        for p in parts:
            print(f"      {p}")
        # Cutting gameplay is the costly mistake: the most menu found among settings at least
        # MIN_PRECISION precise; if none is, the most precise. (Never "fewest cut": cutting nothing wins that.)
        precise = total.tp > 0 and total.precision >= MIN_PRECISION
        key = (not precise, total.fn if precise else -total.precision)
        if best is None or key < best[0]:
            best = (key, lam)
    lam = best[1]
    w, b = fit(sets, lam)
    info = {"recordings": ids, "lambda": lam, "edge_s": args.edge,
            "frames": int(sum(len(y) for _x, y in sets)), "menu_frames": int(sum(int(y.sum()) for _x, y in sets))}
    file = menus.save(menus.Detector(args.game, w, b, vision.ENCODER_ID, info))
    print(f"\nChosen lambda {lam:g}; detector written to {file}")
    return 0


def test(args) -> int:
    cfg = config.load("moments")
    es = EvalSet(args.folder)
    det = menus.load(args.game)
    if det is None:
        print(f"No detector for {args.game}: run `python tools/menu_detector.py train` first")
        return 1
    ids = args.rec or [r for r, e in es.entries().items() if e["split"] == args.split and e["game"] == args.game]
    bank = concepts.load()
    vcfg = cfg["visual"]
    totals: dict[str, Score] = {}
    for rec_id in ids:
        d = load_data(es, rec_id, cfg)
        if rec_id in det.info.get("recordings", []):
            print(f"!! {rec_id} was used to train the detector: these numbers are not a test")
        truth, counted = d.seconds(args.edge)
        zero_shot = visual.build(d.emb, bank, d.n, vcfg, {}).menu
        prob, pred = menus.detect(d.emb, d.n, det, cfg["menus"])
        methods = {
            "today: score >= 0.5 (the greyed curve)": zero_shot >= 0.5,
            "today: runs >= 0.75 for 3 s (clip edges)": engine._runs(zero_shot >= vcfg["menu_run"]["level"],
                                                                      int(vcfg["menu_run"]["seconds"])) > 0,
            "new detector": pred,
        }
        print(f"\n== {rec_id}: {int(truth.sum())} menu seconds in {len(truth)} "
              f"({len(runs(truth))} spans); {int(counted.sum())} s judged (edges +-{args.edge:g} s left out)")
        for name, flags in methods.items():
            s = score(flags, truth, counted)
            totals[name] = totals.get(name, Score(0, 0, 0, 0)) + s
            print(f"  {name:42s} {fmt(s)}")
        caught = [(a, b) for a, b in runs(truth) if pred[a:b].mean() >= 0.5]
        print(f"  spans found by the new detector: {len(caught)} of {len(runs(truth))}")
        if args.show:
            for a, b in runs(pred & counted & ~truth):
                print(f"    gameplay cut  {clock(a)}-{clock(b)}  (prob max {prob[a:b].max():.2f})")
            for a, b in runs(~pred & counted & truth):
                print(f"    menu missed   {clock(a)}-{clock(b)}  (prob max {prob[a:b].max():.2f})")
            print("    new detector spans:", ", ".join(f"{clock(a)}-{clock(b)}" for a, b in runs(pred)))
    if len(ids) > 1:
        print("\n== all")
        for name, s in totals.items():
            print(f"  {name:42s} {fmt(s)}")
    return 0


def sparse_frames(label: dict, frames_dir: Path | None) -> np.ndarray:
    """Embeddings (float32 [n, 768]) of the labelled frames of a sparse label file, in file order.

    Frames come from `frames_dir` (f00001.jpg ...) when given, else are cut from the video: one keyframe
    every 25 s (-skip_frame nokey, so the video is never decoded in full), 2 ffmpeg threads; the image model runs on DirectML like the app (the CPU fp16 graph fails to load)."""
    import subprocess
    import tempfile

    from PIL import Image

    keep = tempfile.TemporaryDirectory() if frames_dir is None else None
    folder = Path(keep.name) if keep else frames_dir
    try:
        if keep:
            subprocess.run([video_io.ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2",
                            "-skip_frame", "nokey", "-i", label["video"], "-vf", "fps=1/25,scale=860:-2",
                            "-q:v", "4", "-vsync", "vfr", str(folder / "f%05d.jpg")], check=True)
        try:
            sess, _provider = vision.session(vision.model_path(print))
        except Exception:  # noqa: BLE001 -- the fp16 graph fails to optimise on some CPU builds
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
            sess = ort.InferenceSession(str(vision.model_path(print)), options, providers=["CPUExecutionProvider"])
        name = sess.get_inputs()[0].name
        out = []
        for f in label["frames"]:
            image = Image.open(folder / f"f{f['frame']:05d}.jpg").convert("RGB").resize((vision.SIZE, vision.SIZE))
            vec = sess.run(["pooler_output"], {name: vision.to_pixels(np.asarray(image)[None])})[0][0]
            out.append(vec / np.linalg.norm(vec))
        return np.asarray(out, dtype=np.float32)
    finally:
        if keep:
            keep.cleanup()


def train_sparse(args) -> int:
    """Train from sparse frame labels (eval/labels/<game>-menus-*.json with a `frames` list)."""
    import json

    files = sorted((args.folder / "labels").glob(f"{args.game}-menus-*.json"))
    sets, names = [], []
    for file in files:
        label = json.loads(file.read_text(encoding="utf-8"))
        if "frames" not in label:
            continue
        dirs = {d.split("=")[0]: Path(d.split("=")[1]) for d in args.frames_dir or []}
        x = sparse_frames(label, dirs.get(label["recording"]))
        sets.append((x, np.array([f["label"] == "menu" for f in label["frames"]])))
        names.append(label["recording"])
        print(f"   {names[-1]}: {len(x)} frames, {int(sets[-1][1].sum())} menu")
    if len(sets) < 2:
        print("Need at least 2 sparse label files")
        return 1
    print("\nLeave one video out (per-frame, threshold 0.5):")
    best = None
    for lam in LAMBDAS:
        total = Score(0, 0, 0, 0)
        for i, (x, y) in enumerate(sets):
            w, b = fit([s for j, s in enumerate(sets) if j != i], lam)
            pred = (x @ w + b) >= 0.0
            total = total + score(pred, y, np.ones(len(y), dtype=bool))
        acc = 1 - (total.fp + total.fn) / total.counted
        print(f"  lambda {lam:g}: accuracy {acc:.1%}  precision {total.precision:.1%}  recall {total.recall:.1%}  "
              f"gameplay called menu {total.fp}  menu missed {total.fn}")
        precise = total.tp > 0 and total.precision >= MIN_PRECISION
        key = (not precise, total.fn if precise else -total.precision)
        if best is None or key < best[0]:
            best = (key, lam)
    lam = best[1]
    w, b = fit(sets, lam)
    info = {"recordings": names, "lambda": lam, "sparse": True, "frames": int(sum(len(y) for _x, y in sets)),
            "menu_frames": int(sum(int(y.sum()) for _x, y in sets))}
    print(f"\nChosen lambda {lam:g}; detector written to {menus.save(menus.Detector(args.game, w, b, vision.ENCODER_ID, info))}")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    parser = argparse.ArgumentParser(prog="menu_detector.py", description=__doc__.splitlines()[0])
    parser.add_argument("--folder", type=Path, default=default_folder(), help="Evaluation folder (default: eval/).")
    parser.add_argument("--game", default="gta6")
    parser.add_argument("--edge", type=float, default=1.0, help="Seconds around each label edge left out.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("train", help="Fit on the train split and write config/games/<game>/menus.npz.")
    sp = sub.add_parser("train-sparse", help="Fit on sparse frame labels (frames cut from the videos, 1 per 25 s).")
    sp.add_argument("--frames-dir", nargs="*", help="recording=dir of already cut frames, to skip the ffmpeg pass.")
    t = sub.add_parser("test", help="Score the detector (default: the tune split).")
    t.add_argument("--split", default="tune")
    t.add_argument("--rec", nargs="*", help="Recording ids to score instead of a split.")
    t.add_argument("--show", action="store_true", help="List every wrong span.")
    args = parser.parse_args(argv)
    return {"train": train, "train-sparse": train_sparse, "test": test}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
