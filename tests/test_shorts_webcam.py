import os
import re
import subprocess
from pathlib import Path

import pytest

from src import shorts, video_io

SAMPLE = Path(r"C:\Users\luan_\Downloads\wardogs.mp4")


def test_webcam_geometry_and_graph():
    s = shorts.Settings.load()
    g = shorts.webcam_geometry(1720, 720, s)
    assert g["game_crop"] == (500, 0, 720, 720)          # centred square
    assert g["cam_crop"][0] == 10 and g["cam_crop"][1] == 12
    assert g["cam_y"] + g["cam_h"] + s.gap == g["game_y"]
    assert g["game_y"] + g["game_h"] <= s.canvas_h
    assert g["game_h"] == 1080
    assert abs(g["cam_y"] - (s.canvas_h - g["game_y"] - g["game_h"])) <= 2  # centred
    graph, out = shorts.webcam_filtergraph(1720, 720, s, tag="3", out="v3")
    assert out == "v3" and graph.endswith("[v3]")
    assert "[0:v]split=3[bg3][c3][g3]" in graph and "[backdrop3]" in graph
    assert "crop=720:720:500:0" in graph


def test_cam_rect_override():
    s = shorts.Settings.load(cam_rect=(0.5, 0.5, 0.25, 0.25), gap=0)
    assert s.cam_rect == (0.5, 0.5, 0.25, 0.25) and s.gap == 0
    assert shorts.webcam_geometry(1720, 720, s)["cam_crop"] == (860, 360, 430, 180)


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample video missing")
def test_webcam_render_smoke(tmp_path):
    s = shorts.Settings.load()
    graph, out = shorts.webcam_filtergraph(1720, 720, s)
    dest = tmp_path / "webcam.mp4"
    cmd = [video_io.ffmpeg_exe(), "-y", "-loglevel", "error", "-threads", "2", "-ss", "60", "-t", "3",
           "-i", str(SAMPLE), "-filter_complex", graph, "-map", f"[{out}]", "-an",
           "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", str(dest)]
    flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    subprocess.run(cmd, check=True, creationflags=flags)
    probe = video_io.probe(dest)
    assert (probe.width, probe.height) == (1080, 1920)
