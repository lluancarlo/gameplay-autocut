"""HDR sources are tone-mapped to SDR BT.709 in every render, and the short is tagged SDR."""

import subprocess
from pathlib import Path

import pytest

from src import shorts, video_io

HDR_SAMPLE = Path(r"E:\Media\PS5\CREATE\Video Clips\Grand Theft Auto VI\Grand Theft Auto VI_20261216185523.webm")


def _info(transfer: str) -> video_io.VideoInfo:
    return video_io.VideoInfo(Path("x.webm"), 3840, 2160, 59.94, 60, transfer)


def test_sdr_source_is_left_alone():
    info = _info("")
    assert not info.hdr
    assert video_io.sdr_filter("") == "" and video_io.color_args("") == []
    layout = shorts.plan(info, shorts.Settings.load())
    graph, _ = shorts.filtergraph(layout, shorts.Settings.load())
    assert "tonemap" not in graph and graph.startswith("[0:v]split=2")


def test_hdr_chain_scales_first_then_tonemaps_to_bt709():
    chain = video_io.sdr_filter("smpte2084", height=960)
    assert chain.startswith("scale=-2:960,zscale=t=linear")
    assert "tonemap=reinhard" in chain and chain.endswith("zscale=t=bt709:m=bt709:r=tv,format=yuv420p")
    assert video_io.sdr_filter("arib-std-b67")                 # HLG too
    assert video_io.color_args("smpte2084")[-2:] == ["-color_range", "tv"]


def test_bars_graph_tonemaps_once_at_foreground_size():
    settings = shorts.Settings.load()
    info = _info("smpte2084")
    assert info.hdr
    layout = shorts.plan(info, settings)
    graph, out = shorts.filtergraph(layout, settings, "2:v", "v2", tag="2")
    first = graph.split(";")[0]
    assert first.startswith(f"[2:v]scale=-2:{layout.scale_h},") and first.endswith("[sdr2]")
    assert "[sdr2]split=2[bg2][fg2]" in graph and graph.count("tonemap=") == 1


def test_webcam_graph_scales_hdr_only_as_far_as_the_crops_allow():
    settings = shorts.Settings.load()
    sdr_graph, _ = shorts.webcam_filtergraph(3840, 2160, settings)
    hdr_graph, _ = shorts.webcam_filtergraph(3840, 2160, settings, transfer="smpte2084")
    assert "tonemap" not in sdr_graph and hdr_graph.count("tonemap=") == 1
    assert "[sdr]split=3[bg][c][g]" in hdr_graph
    # a centred square game crop is 2160 wide at 4K: halving still leaves it >= 1080
    wide = shorts.Settings.load(cam_rect=(0.0, 0.0, 1.0, 0.5))
    graph, _ = shorts.webcam_filtergraph(3840, 2160, wide, transfer="smpte2084")
    assert graph.startswith("[0:v]scale=1920:1080,") and "crop=1080:1080:420:0" in graph


def test_transfer_reads_ffmpegs_stream_line(tmp_path):
    sdr = tmp_path / "sdr.mp4"
    subprocess.run([video_io.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=red:size=64x64:rate=10:duration=0.3", "-c:v", "libx264", str(sdr)], check=True)
    hdr = tmp_path / "hdr.mp4"
    subprocess.run([video_io.ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(sdr), "-c:v", "libx264",
                    "-vf", "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc",
                    str(hdr)], check=True)
    assert video_io.transfer(sdr) == ""
    assert video_io.transfer(hdr) == "smpte2084"
    assert video_io.probe(hdr).hdr
    assert video_io.transfer(tmp_path / "missing.mp4") == ""


@pytest.mark.skipif(not HDR_SAMPLE.exists(), reason="HDR recording missing")
def test_hdr_render_comes_out_tagged_sdr(tmp_path):
    settings = shorts.Settings.load()
    info = video_io.probe(HDR_SAMPLE)
    graph, label = shorts.filtergraph(shorts.plan(info, settings), settings)
    dest = tmp_path / "s.mp4"
    video_io.render(HDR_SAMPLE, dest, graph, out_label=label, start=2715, duration=1)
    _c, _o, err = video_io._capture([video_io.ffmpeg_exe(), "-hide_banner", "-i", str(dest)])
    line = next(l for l in err.splitlines() if "Video:" in l)
    assert "bt709" in line and "smpte2084" not in line and "bt2020" not in line
    assert video_io.transfer(dest) == ""
