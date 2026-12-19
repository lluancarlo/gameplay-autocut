"""A3: the AI review's hook and score weights, and the speed-ups that must give the same results
(OCR decodes only the stretches it reads, Whisper loaded once, transcripts named by model, motion cached)."""

import json
import queue
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from src import video_io
from src.moments import engine, judge, motion, ocr, speech, voice
from src.moments.speech import Word


# -- OCR: seek to the stretches it needs, same frames as decoding the whole file ------------------------


def _video(path, rate: str, seconds: int, extra: list[str] | None = None):
    subprocess.run([video_io.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=s=320x180:r={rate}:d={seconds}", *(extra or []), "-c:v", "libx264", "-g", "250",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _frames(path, fps, stretches=None) -> dict[float, bytes]:
    out: queue.Queue = queue.Queue()
    ocr._read(path, fps, video_io.Canceller(), out, stretches)
    got = {}
    while (item := out.get()) is not None:
        if isinstance(item, BaseException):
            raise item
        got[item[0]] = item[1].tobytes()
    return got


@pytest.mark.parametrize("rate, extra", [
    ("30", None),
    ("60", None),
    ("30000/1001", None),
    ("60", ["-vf", "setpts='(N+0.3*sin(N))/(60*TB)'", "-fps_mode", "vfr"]),   # uneven frame times
])
def test_ocr_reads_the_same_frames_as_the_whole_file(tmp_path, rate, extra):
    clip = _video(tmp_path / "v.mp4", rate, 70, extra)
    fps, duration = 0.5, 70.0
    whole = _frames(clip, fps)
    want = np.zeros(70, dtype=bool)
    want[[0, 1, 13, 14, 30, 31, 32, 33, 58, 66, 67, 68, 69]] = True
    skip = np.zeros(70, dtype=bool)
    skip[32] = True
    samples = ocr.needed(duration, fps, skip, want)
    assert samples == [0, 7, 15, 29, 33, 34]                        # sample k is at 2k s; 32 s is a menu
    for join, expected in ((6, [(0, 1), (7, 1), (15, 1), (29, 1), (33, 2)]), (16, [(0, 16), (29, 6)])):
        stretches = ocr.runs(samples, fps, join_s=join)
        assert stretches == expected
        some = _frames(clip, fps, stretches)
        assert sorted(some) == [k / fps for a, n in stretches for k in range(a, a + n)]
        for t, image in some.items():
            assert image == whole[t], (join, t)


def test_ocr_groups_close_samples():
    assert ocr.runs([], 0.5) == []
    assert ocr.runs([1, 2, 5, 20, 21], 0.5, join_s=5) == [(1, 2), (5, 1), (20, 2)]
    assert ocr.runs([1, 2, 5, 20, 21], 0.5, join_s=30) == [(1, 21)]
    assert ocr.needed(4.0, 0.5, np.zeros(4, dtype=bool), None) == [0, 1]


def test_ocr_scan_reads_only_the_wanted_stretches(tmp_path, monkeypatch):
    clip = _video(tmp_path / "v.mp4", "30", 40)
    seen = []

    def reader(image):
        seen.append(image.shape)
        return SimpleNamespace(txts=["WASTED"], scores=[0.9], boxes=[[[400, 200], [560, 200], [560, 260], [400, 260]]])

    monkeypatch.setattr(ocr, "engine", lambda _gpu: reader)
    monkeypatch.setattr("src.moments.vision.gpu_available", lambda: False)
    want = np.zeros(40, dtype=bool)
    want[[10, 11, 30]] = True
    cfg = {"fps": 0.5, "min_score": 0.5, "lexicon": {"failure": ["wasted"]}}
    found = ocr.scan(clip, 40.0, cfg, np.zeros(40, dtype=bool), want, log=lambda *_: None,
                     progress=lambda *_: None, cancel=video_io.Canceller())
    assert [line["t"] for line in found.lines] == [10.0, 30.0]
    assert [e["kind"] for e in found.events] == ["failure", "failure"]


# -- Whisper: loaded once, transcripts named by the model that made them ---------------------------------


class _FakeModel:
    loads = 0

    def __init__(self, *_a, **_k):
        _FakeModel.loads += 1

    def detect_language(self, *_a, **_k):
        return "en", 1.0, [("en", 0.9), ("pt", 0.1)]

    def transcribe(self, *_a, **_k):
        word = SimpleNamespace(start=1.0, end=1.4, word=" hello")
        return [SimpleNamespace(start=0.5, end=1.5, words=[word])], None


def test_whisper_is_loaded_once_for_every_transcript_of_an_analysis(monkeypatch):
    _FakeModel.loads = 0
    monkeypatch.setattr(speech.models, "ensure_cuda", lambda _log: False)
    monkeypatch.setattr(speech, "_load_model", lambda device, log: _FakeModel())
    samples = np.zeros(16000 * 3, dtype=np.float32)
    whisper = speech.Whisper(lambda *_: None)
    for _ in range(2):
        language, words, _marks = speech.transcribe(samples, lambda *_: None, lambda *_: None, video_io.Canceller(),
                                                    markers=False, whisper=whisper)
        assert language == "en" and [w.text for w in words] == ["hello"]
    assert _FakeModel.loads == 1 and whisper.name == speech.CPU_MODEL
    speech.transcribe(samples, lambda *_: None, lambda *_: None, video_io.Canceller(), markers=False)
    assert _FakeModel.loads == 2                      # no Whisper given: one for that call, as before


def test_a_gpu_that_fails_falls_back_to_the_cpu_and_says_so(monkeypatch):
    monkeypatch.setattr(speech.models, "ensure_cuda", lambda _log: True)
    monkeypatch.setattr(speech.models, "enable_cuda", lambda: None)
    monkeypatch.setattr(speech, "best_model", lambda: speech.GPU_MODEL)

    def load(device, log):
        if device == "cuda":
            raise RuntimeError("cuDNN missing")
        return _FakeModel()

    monkeypatch.setattr(speech, "_load_model", load)
    whisper = speech.Whisper(lambda *_: None)
    assert whisper.language(np.zeros(16000, dtype=np.float32)) == "en"
    assert whisper.name == speech.CPU_MODEL and whisper.fallback


def _saved(tmp_path, name, fallback=False, stem="words-v3"):
    holder = SimpleNamespace(name=name, fallback=fallback)
    return speech.save_words(tmp_path, stem, {"language": "en", "words": [Word(1, 2, "hi", "en")], "markers": []},
                             holder)


def test_a_cpu_transcript_is_redone_once_the_gpu_model_is_there(tmp_path, monkeypatch):
    file = _saved(tmp_path, speech.CPU_MODEL)
    assert file.name == "words-v3-small.json"
    monkeypatch.setattr(speech, "best_model", lambda: speech.CPU_MODEL)
    data = speech.load_words(tmp_path, "words-v3")
    assert data["language"] == "en" and data["words"] == [Word(1, 2, "hi", "en")]
    monkeypatch.setattr(speech, "best_model", lambda: speech.GPU_MODEL)
    assert speech.load_words(tmp_path, "words-v3") is None           # a GPU now: transcribe again
    _saved(tmp_path, speech.GPU_MODEL)
    assert speech.load_words(tmp_path, "words-v3")["model"] == speech.GPU_MODEL


def test_a_cpu_transcript_made_because_the_gpu_failed_is_kept(tmp_path, monkeypatch):
    _saved(tmp_path, speech.CPU_MODEL, fallback=True)
    monkeypatch.setattr(speech, "best_model", lambda: speech.GPU_MODEL)
    assert speech.load_words(tmp_path, "words-v3") is not None       # it would only fail again


def test_an_old_unnamed_transcript_is_kept_on_every_computer(tmp_path, monkeypatch):
    (tmp_path / "words-v3.json").write_text(json.dumps({"language": "pt", "words": [], "markers": []}),
                                            encoding="utf-8")
    monkeypatch.setattr(speech, "best_model", lambda: speech.CPU_MODEL)
    assert speech.load_words(tmp_path, "words-v3")["language"] == "pt"
    monkeypatch.setattr(speech, "best_model", lambda: speech.GPU_MODEL)
    assert speech.load_words(tmp_path, "words-v3")["language"] == "pt"   # older builds made it with the best model


# -- motion: cached by window and settings -----------------------------------------------------------------


def test_motion_is_measured_once_per_window(tmp_path, monkeypatch):
    clip = _video(tmp_path / "v.mp4", "30", 6)
    first = motion.window(clip, 1.0, 4.0, 5.0, 16 / 9, video_io.Canceller(), cache=tmp_path)
    assert (tmp_path / motion.CACHE).is_file()
    monkeypatch.setattr(motion, "frames", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("cached")))
    again = motion.window(clip, 1.0, 4.0, 5.0, 16 / 9, video_io.Canceller(), cache=tmp_path)
    assert np.array_equal(first.camera, again.camera) and np.array_equal(first.local, again.local)
    assert first.fps == again.fps and first.summary() == again.summary()
    with pytest.raises(AssertionError):                             # another window: measured
        motion.window(clip, 1.0, 5.0, 5.0, 16 / 9, video_io.Canceller(), cache=tmp_path)


def test_a_broken_motion_cache_is_measured_again(tmp_path):
    clip = _video(tmp_path / "v.mp4", "30", 4)
    (tmp_path / motion.CACHE).write_text('{"0.000-3.000|5fps', encoding="utf-8")    # cut off mid-write
    out = motion.window(clip, 0.0, 3.0, 5.0, 16 / 9, video_io.Canceller(), cache=tmp_path)
    assert len(out.local) > 0 and len(json.loads((tmp_path / motion.CACHE).read_text(encoding="utf-8"))) == 1


def test_motion_without_a_cache_measures_as_before(tmp_path):
    clip = _video(tmp_path / "v.mp4", "30", 4)
    out = motion.window(clip, 0.0, 3.0, 5.0, 16 / 9, video_io.Canceller())
    assert len(out.local) > 0 and not list(tmp_path.glob("motion*"))


# -- the AI review: hook, score weights, channel note, pairs read the dossier ----------------------------


def test_the_hook_is_asked_after_where_the_action_starts():
    order = list(judge.SCHEMA["properties"])
    assert order.index("action_starts_frame") < order.index("hook") < order.index("title")
    assert order == judge.SCHEMA["required"] and judge.PROMPT_VERSION == "v9"
    assert judge.schema_for(5)["properties"]["hook"]["maximum"] == 10


@pytest.mark.parametrize("given, kept", [(7, 7), (14, 10), (-3, 0), ("6", 6), (6.6, 7), (None, None), ("x", None),
                                         (True, None), ([3], None),
                                         ("NaN", None), ("inf", None), (float("inf"), None)])
def test_the_hook_is_clamped_and_a_bad_one_is_dropped(given, kept):
    text = json.dumps({"score": 5, "event": "crash", "hook": given})
    assert judge.parse(text)["hook"] == kept
    assert judge.parse('{"score": 5}')["hook"] is None


def test_the_final_score_blends_ai_detectors_and_hook():
    cfg = {"score_weights": {"ai": 0.5, "detector": 0.35, "hook": 0.15}}
    assert judge.blend(8, 4, 60, cfg) == round(0.5 * 80 + 0.35 * 60 + 0.15 * 40)
    assert judge.blend(8, None, 60, cfg) == round(0.65 * 80 + 0.35 * 60)        # no hook: the AI score stands in
    assert judge.blend(8, 4, 60, {"score_weights": {"ai": 1, "detector": 0.7, "hook": 0.3}}) == \
        judge.blend(8, 4, 60, {"score_weights": {"ai": 0.5, "detector": 0.35, "hook": 0.15}})   # shares, any scale
    assert judge.blend(8, 4, 60, {"weight": 0.6}) == round(0.6 * 80 + 0.4 * 60)  # an old config: no hook


def test_apply_keeps_the_hook_and_uses_it():
    cfg = {"score_weights": {"ai": 0.5, "detector": 0.35, "hook": 0.15}, "pre_roll_s": 1.5, "look_before_s": 10}
    moment = engine.Moment(100.0, 130.0, 120.0, 40, [])
    moment.detector_score = 40
    judge._apply(moment, {"score": 6, "hook": 9, "event": "crash", "title": "t", "description": "d", "why": "w",
                          "window_start": 90.0, "action_starts_at": 10.0}, cfg)
    assert moment.ai["hook"] == 9 and moment.score == round(30 + 14 + 13.5)


def test_the_channel_note_is_one_line_of_the_prompt():
    assert judge.channel_line("") == "" and judge.channel_line("  ") == ""
    assert judge.channel_line("On this channel, chases do best.") == "\nOn this channel, chases do best."
    assert judge.channel_line("chases do best\nshort ones too") == "\nOn this channel, chases do best short ones too"


def _cfg(**more):
    return dict({"review_all": True, "model": "4b", "look_before_s": 10, "rerank_top": 2, "pre_roll_s": 1.5,
                 "game": "GTA 6", "language": "en", "frames": 4, "burst_frames": 0, "frame_width": 160,
                 "max_tokens": 100, "score_weights": {"ai": 0.5, "detector": 0.35, "hook": 0.15}}, **more)


class _FakeServer:
    def __init__(self):
        self.prompts = []

    def ask(self, content, max_tokens, schema=None, raw=False):
        self.prompts.append(content[0]["text"])
        if schema is judge.PAIR_SCHEMA:
            return {"better": "B", "why": "b"}
        return judge.parse(json.dumps({"what_happens": "w", "why": "y", "score": 7 if "02:" in content[0]["text"]
                                       else 5, "event": "chase", "action_starts_frame": 1, "hook": 8,
                                       "best_moment_frame": 2, "title": "t", "description": "d"}))


def test_review_tells_the_note_and_pairs_get_the_dossier(tmp_path, monkeypatch):
    fake = _FakeServer()
    monkeypatch.setattr(judge, "ensure", lambda log, model: ("exe", tmp_path / "m", tmp_path / "p"))
    monkeypatch.setattr(judge.Server, "__init__", lambda self, *a: None)
    monkeypatch.setattr(judge.Server, "start", lambda self, cancel: None)
    monkeypatch.setattr(judge.Server, "ask", lambda self, *a, **k: fake.ask(*a, **k))
    monkeypatch.setattr(judge.Server, "stop", lambda self: None)
    monkeypatch.setattr(judge, "frames_at", lambda path, a, b, offsets, width, cancel:
                        ([b"\xff\xd8x\xff\xd9"] * len(offsets), list(offsets)))
    monkeypatch.setattr(judge, "frames", lambda path, a, b, count, width, cancel: [b"\xff\xd8x\xff\xd9"] * count)
    heard = voice.Voice("mixed", player_words=[Word(125, 125.5, "caraca", "pt")],
                        game_words=[Word(205, 205.5, "freeze", "en")])
    a, b = engine.Moment(100.0, 130.0, 120.0, 60, []), engine.Moment(200.0, 230.0, 220.0, 50, [])
    for m in (a, b):
        m.detector_score = m.score
        m.explanation = ""
    summary = judge.review(tmp_path / "v.mp4", 300, [a, b], heard, None, _cfg(), tmp_path, log=lambda *_: None,
                           progress=lambda *_: None, cancel=video_io.Canceller(), note="short chases do best")
    clips, pair = fake.prompts[:2], fake.prompts[2]
    assert all("On this channel, short chases do best" in p for p in clips)
    assert "hook 0-10" in clips[0]
    assert "caraca" in pair and "freeze" in pair and "What is known about clip B" in pair
    assert "channel" not in pair
    assert summary["reviewed"] == 2 and summary["reranked"] == 1
    assert a.ai["hook"] == 8 and b.ai["hook"] == 8


# -- the pair answer: room to finish, and a failure says why ------------------------------------------------


class _Reply:
    def __init__(self, body: dict):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self):
        return self.body


def _server():
    server = judge.Server.__new__(judge.Server)
    server.port = 1
    return server


def test_a_cut_off_answer_says_it_ran_out_of_tokens(monkeypatch):
    body = {"choices": [{"message": {"content": '{ "better": "B", "why": "Clip B is more exc'},
                         "finish_reason": "length"}], "usage": {"completion_tokens": 150}}
    monkeypatch.setattr(judge.urllib.request, "urlopen", lambda *_a, **_k: _Reply(body))
    with pytest.raises(RuntimeError, match=r"stop: length, 150 tokens.*Clip B is more exc"):
        _server().ask([], 150, schema=judge.PAIR_SCHEMA, raw=True)
    with pytest.raises(RuntimeError, match="stop: length"):
        _server().ask([], 150)                                      # the clip answers too


def test_an_http_error_says_its_status_and_body(monkeypatch):
    import io
    import urllib.error

    def refuse(*_a, **_k):
        raise urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(b'{"error": "context too long"}'))

    monkeypatch.setattr(judge.urllib.request, "urlopen", refuse)
    with pytest.raises(RuntimeError, match="HTTP 400.*context too long"):
        _server().ask([], 150, schema=judge.PAIR_SCHEMA, raw=True)


def test_the_pair_answer_has_room_for_its_reason():
    assert judge.PAIR_SCHEMA["properties"]["why"]["maxLength"] <= 300
    assert judge.PAIR_TOKENS >= 200 and "one short sentence" in judge.PAIR_PROMPT
