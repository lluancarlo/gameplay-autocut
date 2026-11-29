from dataclasses import dataclass

import numpy as np
import pytest

from src.moments.timeline import Timeline, inside, subtract
from src.moments.vision import Embeddings


@dataclass
class W:
    text: str
    start: float
    end: float


def menu(n: int, *spans: tuple[int, int]) -> np.ndarray:
    out = np.zeros(n, dtype=bool)
    for a, b in spans:
        out[a:b] = True
    return out


def test_identity_changes_nothing():
    tl = Timeline.build(10, None, 60)
    assert not tl.cut and tl.m == 10
    values = np.arange(10.0)
    assert tl.condense(values) is values and tl.expand(values) is values
    assert tl.to_real(3.5) == 3.5 and tl.to_gameplay(3.5) == 3.5
    assert tl.pieces(2, 8) == [(2, 8)]
    assert Timeline.build(10, np.zeros(10, bool), 60).cut is False


def test_condense_and_expand_round_trip():
    tl = Timeline.build(10, menu(10, (3, 6)), 60)
    assert tl.m == 7 and tl.menus == [(3, 6)] and tl.walls == []
    values = np.arange(10.0)
    assert tl.condense(values).tolist() == [0, 1, 2, 6, 7, 8, 9]
    assert tl.expand(tl.condense(values)).tolist() == [0, 1, 2, 0, 0, 0, 6, 7, 8, 9]
    two_d = np.arange(20.0).reshape(10, 2)
    assert tl.condense(two_d).shape == (7, 2)
    assert tl.condense(list("abcdefghij")) == list("abcghij")
    assert tl.condense(np.arange(8.0)).tolist() == [0, 1, 2, 6, 7, 7, 7]   # short input: padded


def test_times_map_both_ways_and_a_join_has_two_sides():
    tl = Timeline.build(10, menu(10, (3, 6)), 60)
    assert tl.to_gameplay(1.5) == 1.5
    assert tl.to_gameplay(4.2) == 3.0            # inside the menu: where it was taken out
    assert tl.to_gameplay(6.5) == 3.5
    assert tl.to_real(3.5) == 6.5
    assert tl.to_real(3.0) == 6.0                # a start at the join is after the menu
    assert tl.to_real(3.0, end=True) == 3.0      # an end at the join is before it
    assert tl.to_real(99) == 10.0 and tl.to_real(-1) == 0.0
    assert tl.pieces(1, 9) == [(1, 3), (6, 9)]


def test_a_long_menu_is_a_wall():
    tl = Timeline.build(200, menu(200, (10, 15), (50, 130)), 60)
    assert tl.long_menus == [(50, 130)] and tl.walls == [45] and tl.joins == [10, 45]
    assert tl.clamp(30, 60, 40) == (30, 45)
    assert tl.clamp(30, 60, 47) == (45, 60)
    assert tl.crosses_wall(40, 50) and not tl.crosses_wall(5, 20)
    assert tl.clamp_real(20, 140, 40) == (20, 50)
    assert tl.clamp_real(40, 160, 135) == (130, 160)


def test_menu_at_the_edges_and_all_menu():
    tl = Timeline.build(10, menu(10, (0, 2), (8, 10)), 60)
    assert tl.keep.tolist() == [2, 3, 4, 5, 6, 7]
    assert tl.to_gameplay(0.5) == 0.0 and tl.to_gameplay(9.0) == 6.0
    assert tl.to_real(0) == 2.0 and tl.to_real(6, end=True) == 8.0
    empty = Timeline.build(5, np.ones(5, bool), 60)
    assert empty.m == 0 and empty.to_real(0) == 0.0
    assert empty.expand(np.zeros(0)).tolist() == [0, 0, 0, 0, 0]


def test_words_and_events_inside_menus_are_dropped_and_the_rest_move():
    tl = Timeline.build(20, menu(20, (5, 10)), 60)
    words = [W("a", 2.0, 2.4), W("b", 6.0, 6.5), W("c", 12.2, 12.6)]
    moved = tl.words(words)
    assert [w.text for w in moved] == ["a", "c"]
    assert moved[1].start == pytest.approx(7.2) and moved[1].end == pytest.approx(7.6)
    assert words[2].start == 12.2                     # the originals are untouched
    events = tl.events([{"t": 3.0, "kind": "x"}, {"t": 7.0, "kind": "y"}, {"t": 15.0, "kind": "z"}])
    assert [(e["kind"], e["t"]) for e in events] == [("x", 3.0), ("z", 10.0)]


def test_embeddings_keep_gameplay_frames_retimed():
    times = (np.arange(100) / 10.0).astype(np.float32)             # 10 s at 10 frames/s
    emb = Embeddings(np.arange(100, dtype=np.float16)[:, None], times, 10.0, "CPU", 0.0)
    tl = Timeline.build(10, menu(10, (2, 5)), 60)
    out = tl.embeddings(emb)
    assert out.frames == 70
    assert out.times[20] == pytest.approx(2.0) and float(out.vectors[20, 0]) == 50.0   # real 5.0 s
    assert out.per_second(tl.m).shape == (7, 1)


def test_subtract_and_inside():
    assert subtract(0, 10, [(2, 3), (5, 7)]) == [(0, 2), (3, 5), (7, 10)]
    assert subtract(0, 10, [(9.9, 12)]) == [(0, 9.9)]
    assert subtract(0, 10, [(0, 10)]) == []
    assert subtract(3, 6, [(0, 1), (8, 9)]) == [(3, 6)]
    assert subtract(0, 10, [(5, 7), (2, 3)]) == [(0, 2), (3, 5), (7, 10)]   # order does not matter
    assert inside(5, [(5, 7)]) and not inside(7, [(5, 7)])
