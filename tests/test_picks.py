import json

from src.evaluation import picks
from src.evaluation.dataset import EvalSet


def test_reels_become_rating_3_labels_and_a_rerender_replaces_its_label(tmp_path):
    video = tmp_path / "stream.mp4"
    video.write_bytes(b"")
    folder = tmp_path / "eval"
    rec = picks.record(video, "gta6", 7064.0, [{"start": 736.78, "end": 779.5, "label": "destruction",
                                                "title": "Truck flipped"},
                                               {"start": 2872.0, "end": 2890.7, "label": "unlabelled"}],
                       folder=folder)
    es = EvalSet(folder)
    assert es.entries()[rec]["split"] == "tune" and rec.startswith("gta6-stream")
    data = es.read_labels(rec)
    assert data["reviewed_spans"] == [[0, 7064.0]] and data["status"] == "draft"
    assert [(m["start"], m["rating"], m["label"]) for m in data["moments"]] == [(736.78, 3, "destruction"),
                                                                                 (2872.0, 3, None)]
    # a hand-written label survives; the same clip rendered again with a trimmed cut replaces the old one
    data["moments"].append({"start": 100, "end": 120, "rating": 2, "label": None})
    es.write_labels(rec, data)
    assert picks.record(video, "gta6", 7064.0, [{"start": 740.0, "end": 779.5, "label": "destruction"}],
                        folder=folder) == rec
    starts = [m["start"] for m in es.read_labels(rec)["moments"]]
    assert starts == [100, 740.0, 2872.0]
    assert es.recording(rec).truths[1].rating == 3
    json.loads(es.splits_file.read_text(encoding="utf-8"))
