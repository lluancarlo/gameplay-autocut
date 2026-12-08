"""Burned-in captions for a short, as an ASS subtitle file rendered by libass.

Two kinds, both where and how the reel's Subtitles element says:

  voice   the player's words, a few at a time, the word being said in yellow
          (karaoke, from Whisper's word timings).
  game    the game's dialogue as GTA 6 subtitles it on screen (read by OCR),
          shown while the player is not talking, so the two never overlap.

Times are relative to the short's own timeline: `offset` shifts them when a
teaser plays first.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .reel_elements import TextStyle

FONTS_DIR = "C:/Windows/Fonts"   # libass looks here for the font family; Arial Black ships with Windows
HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{styles}
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
YELLOW = "FFFF00"   # #rrggbb of the word being said


def bgr(color: str) -> str:
    """'#rrggbb' as ASS's BBGGRR."""
    c = color.lstrip("#")
    return f"{c[4:6]}{c[2:4]}{c[0:2]}".upper()


def text_style(name: str, style: TextStyle) -> str:
    """One ASS style line from a TextStyle, centred on the text (an5): each event's pos() gives the centre."""
    return (f"Style: {name},{style.font},{style.size},&H00{bgr(style.color)},&H0000FFFF,&H00{bgr(style.border_color)},"
            f"&H64000000,1,0,0,0,100,100,0,0,1,{style.border},2,5,60,60,0,1")


def pos(style: TextStyle) -> str:
    return "{\\pos(%d,%d)}" % (style.x, style.y)


@dataclass
class Line:
    start: float
    end: float
    text: str


def _time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _clean(text: str) -> str:
    return text.replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def chunks(words: list, most: int = 4, gap: float = 0.8) -> list[list]:
    """A few words per caption: at most `most`, and a pause longer than `gap` starts a new one."""
    out: list[list] = []
    for word in words:
        if out and len(out[-1]) < most and word.start - out[-1][-1].end <= gap:
            out[-1].append(word)
        else:
            out.append([word])
    return out


def _place(a: float, b: float, pieces: list[tuple[float, float]], offset: float) -> list[tuple[float, float]]:
    """Where the recording's [a, b] lands on the short's timeline: one span per kept piece it overlaps."""
    out, at = [], offset
    for pa, pb in pieces:
        lo, hi = max(a, pa), min(b, pb)
        if hi - lo > 0.05:
            out.append((at + lo - pa, at + hi - pa))
        at += pb - pa
    return out


def voice_events(words: list, pieces: list[tuple[float, float]], offset: float, style: TextStyle) -> list[str]:
    """One event per word: its chunk shown, the word itself in yellow, upper case, centred at the style's x, y."""
    base = "{\\c&H%s&}" % bgr(style.color)
    now = "{\\c&H%s&}" % bgr(YELLOW)
    start, end = pieces[0][0], pieces[-1][1]
    inside = [w for w in words if start <= w.start < end]
    events = []
    for group in chunks(inside):
        texts = [_clean(w.text).upper() for w in group]
        for i, word in enumerate(group):
            show_from = word.start
            show_to = group[i + 1].start if i + 1 < len(group) else max(word.end, word.start + 0.4)
            text = " ".join((now + t + base) if j == i else t for j, t in enumerate(texts))
            for a, b in _place(show_from, show_to, pieces, offset):
                events.append(f"Dialogue: 0,{_time(a)},{_time(b)},Voice,,0,0,0,,{pos(style)}{text}")
    return events


def game_lines(subtitles: list[dict], hold: float = 2.0) -> list[Line]:
    """OCR subtitle samples (one every couple of seconds) merged into timed lines."""
    lines: list[Line] = []
    for sample in sorted(subtitles, key=lambda s: s["t"]):
        text = _clean(sample["text"])
        if lines and lines[-1].text == text and sample["t"] - lines[-1].end <= hold + 0.5:
            lines[-1].end = sample["t"] + hold / 2
        elif lines and sample["t"] - lines[-1].end <= 0.1 and len(lines[-1].text) + len(text) < 120 \
                and lines[-1].end - lines[-1].start < 0.5:
            lines[-1].text += " " + text
        else:
            lines.append(Line(sample["t"] - hold / 2, sample["t"] + hold / 2, text))
    for line, following in zip(lines, lines[1:]):
        line.end = min(line.end, following.start)     # one at a time: they share the same spot
    return lines


def _spoken(group: list) -> tuple[float, float]:
    """When a chunk of voice words is on screen."""
    return group[0].start, max(group[-1].end, group[-1].start + 0.4)


def game_events(lines: list[Line], words: list, pieces: list[tuple[float, float]], offset: float,
                style: TextStyle) -> list[str]:
    """The game's lines in the silences between the voice chunks of `words`, upper case like them."""
    busy = [_spoken(group) for group in chunks([w for w in words if pieces[0][0] <= w.start < pieces[-1][1]])]
    events = []
    for line in lines:
        free = [(line.start, line.end)]
        for lo, hi in busy:
            free = [part for a, b in free for part in ((a, min(b, lo)), (max(a, hi), b)) if part[1] > part[0]]
        for from_, to in free:
            for a, b in _place(from_, to, pieces, offset):
                events.append(f"Dialogue: 0,{_time(a)},{_time(b)},Voice,,0,0,0,,{pos(style)}{line.text.upper()}")
    return events


def write(path: Path, start: float, end: float, *, caption: TextStyle | None = None,
          voice_words: list | None = None, subtitles: list[dict] | None = None,
          offset: float = 0.0, pieces: list[tuple[float, float]] | None = None) -> Path | None:
    """The .ass for one short, or None when there is nothing to show. `pieces` are the parts of
    [start, end] the short keeps (menus cut out); times follow them. `caption` (a style) turns on the
    voice words and the game's subtitles. The title is not here: libass draws emoji without their colours,
    so title_art renders it."""
    pieces = pieces or [(start, end)]
    styles, events = [], []
    if caption is not None:
        styles.append(text_style("Voice", caption))
        events += voice_events(voice_words or [], pieces, offset, caption)
        events += game_events(game_lines(subtitles or []), voice_words or [], pieces, offset, caption)
    if not events:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    body = HEADER.format(styles="\n".join(styles) + "\n") + "\n".join(events) + "\n"
    path.write_text(body, encoding="utf-8")
    return path


TITLE_EM_CHARS = 1280                         # chars per line x font px, tuned so a 64 px title wraps at 20 chars
MIN_TITLE_CHARS = 8
TITLE_LINES = 3                               # at most this many title lines


def title_width(size: int) -> int:
    """Characters per title line for a font of `size` px: about TITLE_EM_CHARS / size (20 at the default 64 px)."""
    return max(MIN_TITLE_CHARS, round(TITLE_EM_CHARS / max(1, size)))


def wrap_title(title: str, width: int = 20, lines: int = TITLE_LINES) -> list[str]:
    """The title in at most `lines` lines of about `width` characters; what does not fit ends in an ellipsis."""
    import textwrap

    rows = textwrap.wrap(" ".join(_clean(title).split()), width=width, break_long_words=True)
    if len(rows) > lines:
        rows = rows[:lines]
        rows[-1] = rows[-1][:max(1, width - 1)].rstrip() + "…"
    return rows


def caption_at(groups: list[list], lines: list[Line], t: float) -> list[tuple[str, bool]] | None:
    """What the render shows at recording second `t`, as (word, is the one being said) pairs: the voice
    chunk, else the game's line, else None. `groups` is chunks(words)."""
    from bisect import bisect_right

    i = bisect_right([g[0].start for g in groups], t) - 1
    if i >= 0 and t < _spoken(groups[i])[1]:
        now = max(j for j, w in enumerate(groups[i]) if w.start <= t)
        return [(_clean(w.text).upper(), j == now) for j, w in enumerate(groups[i])]
    game = next((line.text for line in lines if line.start <= t < line.end), None)
    return [(word, False) for word in game.upper().split()] if game else None


def filter_arg(path: Path) -> str:
    """The libass filter for `path`, escaped for a filter_complex on Windows."""
    def esc(p: str) -> str:
        return p.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return f"ass='{esc(str(path))}':fontsdir='{esc(FONTS_DIR)}'"
