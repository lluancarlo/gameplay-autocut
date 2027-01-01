"""YouTube: post finished shorts to the user's own channel, scheduled one a day.

Three parts, none of them touching Qt (the tab in upload_tab.py runs them on a worker thread):

* The video list, one per user, in cache/channel/uploads.json: the shorts Create rendered that are
  still to post, and every video of the channel (read from YouTube). Upload writes the YouTube id of
  each short it posts, so nothing goes up twice. Files may be renamed after the render; the tab
  re-links them (`Short.file` then holds the new name). The `_shorts.json` files older builds wrote
  beside the reels are read once, to start the list.

* Sign-in. OAuth for an installed app: the user's own Google Cloud project, whose
  client_secret.json is copied into cache/account/ with the token beside it. While
  that project is in "Testing", Google ends the sign-in after 7 days; `credentials()` then raises
  NotConnected and the tab offers to reconnect.

* Upload. YouTube's resumable protocol straight over google-auth's AuthorizedSession: 8 MB pieces,
  so a cancel lands within one piece and a dropped connection resumes where the server says it
  stopped. No googleapiclient: it would add a discovery document and a few MB for one endpoint.

What the API cannot do: the game title inside the Gaming category (Studio only; checked against
developers.google.com/youtube/v3/docs/videos, December 2026). Since 2 November 2026 uploads from an
unverified API project are no longer forced to private (API revision history), so the publishAt
schedule works without YouTube's audit. Each upload costs one call of the project's own
"videos.insert" quota bucket (100 a day by default); the channel's daily upload limit is separate.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time as _time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import config, library

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/yt-analytics.readonly"]      # Report, the channel's numbers
FOLDER = config.DATA_DIR / "account"
CLIENT_FILE = FOLDER / "client_secret.json"
TOKEN_FILE = FOLDER / "token.json"

MANIFEST_SUFFIX = "_shorts.json"     # written by older builds, beside the reels
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
API_URL = "https://www.googleapis.com/youtube/v3"
CHUNK = 4 * 1024 * 1024          # a multiple of 256 KiB, as the resumable protocol requires; small
                                 # enough that a cancel or a closing window waits seconds, not minutes
RETRIES = 6

TITLE_MAX, DESCRIPTION_MAX, TAGS_MAX = 100, 5000, 500   # characters, UTF-8 bytes, characters
MIN_LEAD = timedelta(minutes=15)   # a publish time closer than this may have passed by the time the upload ends

DEFAULT_PATTERN = "$PREFIX $TITLE $TAGS"      # how a title is posted (Settings, per game)
_VARIABLE = re.compile(r"\$(PREFIX|TITLE|TAGS)\b")


def studio_url(video_id: str) -> str:
    return f"https://studio.youtube.com/video/{video_id}/edit"


# --------------------------------------------------------------------------- defaults


@dataclass
class Defaults:
    tags: list[str]
    category_id: str = "20"
    game_title: str = ""
    made_for_kids: bool = False
    altered_content: bool = False
    publish_time: time = time(18, 0)
    title_prefix: str = ""            # put before every title, e.g. "[GTAVI]"
    title_uppercase: bool = False     # the short's own title in capitals (hashtags stay as they are)
    title_pattern: str = "$PREFIX $TITLE $TAGS"

    @classmethod
    def load(cls) -> "Defaults":
        try:
            raw = config.load("youtube")
        except (OSError, ValueError):
            raw = {}
        return cls(tags=list(raw.get("tags", [])), category_id=str(raw.get("category_id", "20")),
                   game_title=raw.get("game_title", ""), made_for_kids=bool(raw.get("made_for_kids", False)),
                   altered_content=bool(raw.get("altered_content", False)),
                   publish_time=parse_time(raw.get("publish_time", "18:00")) or time(18, 0),
                   title_prefix=re.sub(r"[<>]", "", str(raw.get("title_prefix") or "")).strip(),
                   title_uppercase=bool(raw.get("title_uppercase", False)),
                   title_pattern=str(raw.get("title_pattern") or DEFAULT_PATTERN))


def template_defaults(game_id: str) -> dict:
    """The starting "Youtube posts" settings of a game: gta6 from the top of config/youtube.json, another game
    from its entry under "games", else empty. The pattern and the capitals start the same for every game."""
    try:
        raw = config.load("youtube")
    except (OSError, ValueError):
        raw = {}
    own = raw if game_id == "gta6" else raw.get("games", {}).get(game_id, {})
    return {"pattern": str(raw.get("title_pattern") or DEFAULT_PATTERN), "prefix": str(own.get("title_prefix") or ""),
            "tags": ",".join(own.get("tags", [])), "description": str(own.get("description") or ""),
            "upper": bool(raw.get("title_uppercase", False))}


def parse_time(text: str) -> time | None:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text))
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        return None
    return time(int(match[1]), int(match[2]))


def split_tags(text: str) -> list[str]:
    return [t.strip() for t in text.split(",") if t.strip()]


def tags_length(tags: list[str]) -> int:
    """How YouTube counts the 500: commas between tags, and quotes around any tag with a space."""
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(len(tags) - 1, 0)


# --------------------------------------------------------------------------- the video list


@dataclass
class Short:
    """One video: rendered and waiting to be posted, or on the channel."""

    file: str = ""                    # relative to the list's folder, or absolute; "" = only on YouTube
    title: str = ""
    description: str = ""
    start: float | None = None        # the cut in the recording, seconds
    end: float | None = None
    publish_at: str | None = None     # local time it goes (or went) public, "YYYY-MM-DDTHH:MM"
    video_id: str | None = None       # set once uploaded
    uploaded_at: str | None = None
    published_at: str | None = None   # the UTC time YouTube was told to publish it, if scheduled
    rendered_as: str | None = None    # `file` as Create wrote it; stays when the file is renamed
    game: str = ""
    channel: str = ""                 # the id of the channel it is on, once known
    privacy: str = ""                 # as YouTube last said
    removed: bool = False             # deleted from the channel
    skip: bool = False                # unticked in Upload: kept, not sent
    thumbnail: str = ""               # the address of its picture, as YouTube last said
    vertical: bool = False            # short enough to be a Short, going by YouTube's duration
    event: str = ""                   # what the AI review saw in the cut ("chase", "crash"...)
    ai_score: int | None = None       # and the 0-10 it gave it
    moment: dict = field(default_factory=dict)   # what was in the clip (learning.fingerprint), set at render

    @property
    def key(self) -> str:
        """What identifies it in the list, whatever its file is called now."""
        return self.rendered_as or self.file or self.video_id or ""

    @property
    def uploaded(self) -> bool:
        return bool(self.video_id)

    def when(self) -> datetime | None:
        try:
            return datetime.fromisoformat(self.publish_at) if self.publish_at else None
        except ValueError:
            return None

    def take_upload(self, other: "Short") -> None:
        """The upload `other` recorded of this same short."""
        self.video_id, self.uploaded_at = other.video_id, other.uploaded_at
        self.published_at, self.channel, self.privacy = other.published_at, other.channel, other.privacy

    def status(self, now: datetime | None = None) -> str:
        """"" for a short not uploaded yet, else Scheduled, Public, Unlisted, Private or Removed."""
        if not self.uploaded:
            return ""
        if self.removed:
            return "Removed"
        now_utc = utc(now or datetime.now())
        if self.published_at and self.published_at > now_utc and self.privacy in ("", "private"):
            return "Scheduled"
        if self.privacy == "private" and not self.published_at:
            return "Private"
        return "Unlisted" if self.privacy == "unlisted" else "Public"

    @classmethod
    def from_json(cls, raw: dict) -> "Short":
        known = {k: raw.get(k) for k in cls.__dataclass_fields__ if raw.get(k) is not None}
        if not isinstance(known.get("moment", {}), dict):
            known.pop("moment")                  # a hand edit gone wrong: the short is kept without it
        return cls(**known)


def list_path() -> Path:
    return config.DATA_DIR / "channel" / "uploads.json"


@dataclass
class VideoList:
    path: Path
    shorts: list[Short] = field(default_factory=list)
    channel: str = ""                 # the id of the channel read last

    @property
    def folder(self) -> Path:
        return self.path.parent

    def file(self, short: Short) -> Path | None:
        if not short.file:
            return None
        return Path(os.path.normpath(self.folder / short.file))

    def stored(self, file: Path) -> str:
        """A file as the list writes it: relative inside cache/, so the app's folder can move."""
        file = Path(file).resolve()
        if config.DATA_DIR.resolve() in file.parents:
            return Path(os.path.relpath(file, self.folder.resolve())).as_posix()
        return str(file)

    def relink(self, short: Short, path: Path) -> None:
        """The short's video is now `path` (renamed or moved after the render)."""
        if short.rendered_as is None:
            short.rendered_as = short.file
        short.file = self.stored(path)

    def visible(self) -> list[Short]:
        """Those of the channel read last, and the ones whose channel is not known yet."""
        return [s for s in self.shorts if not self.channel or s.channel in ("", self.channel)]

    @classmethod
    def read(cls, path: Path) -> "VideoList":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        videos = cls(Path(path), channel=raw.get("channel", ""))
        videos.shorts = [s for s in map(Short.from_json, raw.get("videos", [])) if not videos._forgotten(s)]
        return videos

    def _forgotten(self, short: Short) -> bool:
        """Still to upload, but its recording was removed from the app, reels and all."""
        if short.uploaded or not short.file.startswith("../videos/"):
            return False
        return not self.file(short).parent.is_dir()

    def keep_uploads(self, other: "VideoList") -> None:
        """Carry over uploads `other` knows of and this copy does not (one that could not be saved)."""
        mine = {s.key: s for s in self.shorts}
        for theirs in other.shorts:
            ours = mine.get(theirs.key)
            if ours is not None and theirs.uploaded and not ours.uploaded:
                ours.take_upload(theirs)

    @classmethod
    def load(cls) -> "VideoList":
        """The user's list; the first time, started from the `_shorts.json` of older builds."""
        path = list_path()
        found = _read_existing(path)
        if found is not None:
            return found
        videos = cls(path)
        videos._import(library.reel_folders())
        if videos.shorts:
            videos.save()
        return videos

    def _import(self, folders: list[Path]) -> None:
        seen: set[str] = set()
        for folder in folders:
            for old in sorted(Path(folder).glob(f"*{MANIFEST_SUFFIX}")):
                try:
                    raw = json.loads(old.read_text(encoding="utf-8"))
                    shorts = [Short.from_json(s) for s in raw.get("shorts", [])]
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
                for short in shorts:
                    file = old.parent / short.file if short.file else None
                    if short.video_id in seen or (not short.uploaded and not (file and file.is_file())):
                        continue
                    seen |= {short.video_id} if short.video_id else set()
                    short.rendered_as = self.stored(old.parent / (short.rendered_as or short.file))
                    short.file = self.stored(file) if file else ""
                    short.game = str(raw.get("game", ""))
                    self.shorts.append(short)

    def save(self, drop: frozenset[str] = frozenset(), keep_cuts: bool = False) -> list[Short]:
        """Write the list, keeping what another writer (Create) put in the file since it was read.

        A short both here and on disk: this copy wins, but an upload recorded only on disk is kept.
        Shorts only on disk are added at the end of this list (so row numbers held by a caller stay
        right) and returned, for the caller to show. `drop`: keys being removed. `keep_cuts`: the
        caller does not cut reels, so the start and end on disk are the right ones.
        """
        added: list[Short] = []
        self.shorts = [s for s in self.shorts if s.key not in drop]
        on_disk = _read_existing(self.path)
        if on_disk is not None:
            mine = {s.key: s for s in self.shorts}
            ids = {s.video_id for s in self.shorts if s.video_id}
            for theirs in on_disk.shorts:
                ours = mine.get(theirs.key)
                if theirs.key in drop or (ours is None and theirs.video_id in ids):
                    continue
                if keep_cuts and ours is not None and theirs.start is not None:
                    ours.start, ours.end = theirs.start, theirs.end     # Create rendered it again
                    ours.event, ours.ai_score = theirs.event, theirs.ai_score
                    ours.moment = theirs.moment or ours.moment
                if ours is None:
                    self.shorts.append(theirs)
                    mine[theirs.key] = theirs
                    added.append(theirs)
                elif theirs.uploaded and not ours.uploaded:
                    ours.take_upload(theirs)
                if ours is not None and not ours.moment and theirs.moment:
                    ours.moment = theirs.moment          # written by Create after this copy was read
            self.channel = self.channel or on_disk.channel
        data = {"_note": "Written by Gameplay AutoCut: the shorts to upload and the videos on your channel.",
                "channel": self.channel,
                "videos": [{k: v for k, v in asdict(s).items() if v not in (None, "", False, {})} for s in self.shorts]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(self.path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return added

    def merge_channel(self, channel_id: str, items: list[dict]) -> None:
        """Bring the list up to date with `items` (videos.list resources of channel `channel_id`).

        A video not listed here is added; a listed one takes YouTube's title, description, date and
        privacy. An uploaded one of this channel that is not among `items` was removed from it; one whose
        channel is unknown, when another channel was read before, is taken to be that one's.
        """
        previous, self.channel = self.channel, channel_id
        listed = {s.video_id: s for s in self.shorts if s.video_id}
        found = set()
        for item in items:
            video_id, snippet, status = item["id"], item.get("snippet", {}), item.get("status", {})
            short = listed.get(video_id)
            if short is None:
                short = listed[video_id] = Short(video_id=video_id)
                self.shorts.append(short)
            found.add(video_id)
            short.channel, short.removed = channel_id, False
            short.title = snippet.get("title") or short.title
            short.description = snippet.get("description", short.description)
            short.privacy = status.get("privacyStatus", "")
            short.published_at = status.get("publishAt") or None
            when = _local(status.get("publishAt") or snippet.get("publishedAt"))
            short.publish_at = when or short.publish_at
            sizes = snippet.get("thumbnails", {})
            short.thumbnail = next((sizes[s]["url"] for s in ("maxres", "standard", "high", "medium")
                                    if s in sizes), short.thumbnail)
            length = duration_seconds(item.get("contentDetails", {}).get("duration", ""))
            if length:
                short.vertical = length <= 180           # YouTube's longest Short
        for short in self.shorts:
            if not short.uploaded or short.video_id in found:
                continue
            if not short.channel and previous not in ("", channel_id):
                short.channel = previous                    # the account read before: hidden on this one
            elif short.channel in ("", channel_id):
                short.removed, short.channel = True, channel_id


def _local(stamp: str | None) -> str | None:
    """YouTube's UTC time as the list's local "YYYY-MM-DDTHH:MM"."""
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.astimezone().strftime("%Y-%m-%dT%H:%M")


def _read_existing(path: Path) -> VideoList | None:
    """The list on disk; None when there is none. One that does not parse (a hand edit gone wrong)
    is kept as <name>.bad rather than written over, since it may hold the ids of shorts already posted."""
    if not path.is_file():
        return None
    try:
        return VideoList.read(path)
    except (ValueError, TypeError, AttributeError):
        bad = path.with_name(path.name + ".bad")
        bad.unlink(missing_ok=True)
        path.replace(bad)
        return None


def _write_atomic(path: Path, text: str) -> None:
    """Whole or not at all, even on a power cut; retried while another program (antivirus, an editor)
    holds the file, which makes the rename fail on Windows."""
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    for attempt in range(10):
        try:
            temp.replace(path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            _time.sleep(0.2)


def record_render(game: str, made: list[tuple[Path, float, float, str, str]],
                  retitled: set[str] = frozenset(), reviews: dict[Path, dict] | None = None,
                  moments: dict[Path, dict] | None = None) -> None:
    """Create rendered these (file, start, end, title, description): add them to the video list.

    A file already listed keeps its edited title, description, date and upload; only its cut is
    refreshed -- except the title of a file in `retitled` (its path or name: its Title text was typed in Edit, the
    newer word). Shorts listed before and not rendered now stay. `reviews`: the AI review by file;
    `moments`: the fingerprint by file (learning.fingerprint), which stays on the short once uploaded.
    """
    videos = VideoList.load()
    listed = {s.key: s for s in videos.shorts}
    for file, start, end, title, description in made:
        file = Path(file)
        key = videos.stored(file)
        short = listed.get(key)
        if short is None:
            short = listed[key] = Short(file=key, title=title, description=description, rendered_as=key)
            videos.shorts.append(short)
        short.start, short.end, short.game = round(start, 2), round(end, 2), game
        review = (reviews or {}).get(file) or {}
        short.event, short.ai_score = str(review.get("event") or ""), review.get("score")
        if (moments or {}).get(file) and not short.uploaded:
            short.moment = dict(moments[file])       # an uploaded short keeps the cut it was posted with
        if (str(file) in retitled or file.name in retitled) and not short.uploaded:
            short.title = title
    videos.save()


# --------------------------------------------------------------------------- schedule and checks


def schedule(count: int, first: date, at: time) -> list[datetime]:
    """One a day from `first`, at `at` local time."""
    return [datetime.combine(first + timedelta(days=i), at) for i in range(count)]


def utc(local: datetime) -> str:
    """A local wall-clock time as the RFC 3339 UTC string YouTube takes for publishAt."""
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def title_length(text: str) -> int:
    """Characters as YouTube's 100 are safest counted: an emoji takes two (UTF-16)."""
    return len(text.encode("utf-16-le")) // 2


def pattern_problem(pattern: str) -> str:
    """What is wrong with a title pattern, or "" when nothing is."""
    if "TITLE" not in _VARIABLE.findall(pattern):
        return f"There is no $TITLE in the pattern, so {DEFAULT_PATTERN} is used."
    unknown = [word for word in re.findall(r"\$\w+", pattern) if not _VARIABLE.fullmatch(word)]
    return f"Unknown variable {', '.join(unknown)}: it is posted as typed." if unknown else ""


def full_title(title: str, prefix: str = "", hashtags: list[str] = (), upper: bool = False,
               pattern: str = DEFAULT_PATTERN) -> str:
    """The title as posted: `pattern` with $PREFIX, $TITLE (the short's title, in capitals if asked) and
    $TAGS filled in. $TAGS becomes as many hashtags from `hashtags`, in order, as fit in the 100
    characters the rest leaves; one that does not fit is skipped and the shorter ones after it are still
    tried. Hashtags already in the title are not repeated, nor is a prefix the title already starts with.

    "[GTAVI] I GOT A SURPRISE OUTSIDE THE STORE #gta6 #gtavi #gta #grandtheftauto #ps5 #gameplay"
    """
    words = title.replace("\0", "").split()
    if upper:                         # hashtags typed into the title keep their case
        words = [w if w.startswith("#") else w.upper() for w in words]
    text = " ".join(words)
    prefix = prefix.replace("\0", "").strip()
    if prefix and text.upper().startswith(prefix.upper()):
        prefix = ""
    if "TITLE" not in _VARIABLE.findall(pattern):
        pattern = DEFAULT_PATTERN
    values = {"PREFIX": prefix, "TITLE": text, "TAGS": "\0"}       # \0 marks where the hashtags go
    filled = _VARIABLE.sub(lambda m: values[m[1]], pattern.replace("\0", ""))

    def with_tags(marks: list[str]) -> str:
        first = filled.replace("\0", " ".join(marks), 1)
        return " ".join(first.replace("\0", "").split())

    marks: list[str] = []
    used = {word.lower() for word in with_tags([]).split() if word.startswith("#")}
    for tag in hashtags if "\0" in filled else ():
        mark = "#" + "".join(tag.split()).lstrip("#")
        if mark == "#" or mark.lower() in used:
            continue
        if title_length(with_tags(marks + [mark])) <= TITLE_MAX:
            marks.append(mark)
            used.add(mark.lower())
    return with_tags(marks)


def problems(short: Short, file: Path | None, tags: list[str], now: datetime | None = None,
             prefix: str = "", upper: bool = False, pattern: str = DEFAULT_PATTERN) -> list[str]:
    """Why this short cannot go up as it is; empty when it can. The title is measured with the
    pattern around it (`prefix`, `upper`, `pattern` as in Defaults); the hashtags only fill what is left,
    so never block."""
    found = []
    if file is None or not file.is_file():
        found.append("video file not found")
    title = short.title.strip()
    if not title:
        found.append("no title")
    elif title_length(full_title(title, prefix, [], upper, pattern)) > TITLE_MAX:
        used = prefix.strip() if "$PREFIX" in pattern else ""
        found.append(f"title longer than {TITLE_MAX} characters" + (f" with {used}" if used else ""))
    if _bytes(short.description) > DESCRIPTION_MAX:
        found.append(f"description longer than {DESCRIPTION_MAX} bytes")
    if any(c in short.title + short.description for c in "<>"):
        found.append("YouTube does not allow < or > in titles and descriptions")
    if tags_length(tags) > TAGS_MAX:
        found.append(f"tags longer than {TAGS_MAX} characters")
    when = short.when()
    if when is None:
        found.append("no publish date")
    elif when - (now or datetime.now()) < MIN_LEAD:
        found.append("publish time already passed")
    return found


def _bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def body(short: Short, defaults: Defaults, tags: list[str]) -> dict:
    """The video resource for videos.insert: scheduled private, then public at publish_at."""
    return {
        "snippet": {"title": full_title(short.title, defaults.title_prefix, tags, defaults.title_uppercase,
                                        defaults.title_pattern),
                    "description": short.description.strip(),
                    "tags": tags, "categoryId": defaults.category_id},
        "status": {"privacyStatus": "private", "publishAt": utc(short.when()),
                   "selfDeclaredMadeForKids": defaults.made_for_kids,
                   "containsSyntheticMedia": defaults.altered_content},
    }


# --------------------------------------------------------------------------- sign-in


class NotConnected(RuntimeError):
    """No usable sign-in: never connected, or Google ended it (7 days in Testing mode, or revoked)."""


class QuotaExceeded(RuntimeError):
    """The project's daily API quota or the channel's upload limit is used up; resets at midnight Pacific."""


class UploadError(RuntimeError):
    pass


def has_client() -> bool:
    return CLIENT_FILE.is_file()


def install_client(path: Path) -> None:
    """Copy the client_secret.json the user downloaded from Google Cloud (a Desktop app client)."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"Not a JSON file Google Cloud downloads: {error}") from error
    if "installed" not in raw:
        kind = next(iter(raw), "unknown")
        raise ValueError(f'This client is a "{kind}" client. Create one of type "Desktop app" '
                         "in Google Cloud (Google Auth Platform → Clients) and download its JSON.")
    FOLDER.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, CLIENT_FILE)
    TOKEN_FILE.unlink(missing_ok=True)       # a token belongs to the client that issued it


def credentials():
    """The saved sign-in, refreshed if needed. Raises NotConnected when there is none that works."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not TOKEN_FILE.is_file():
        raise NotConnected("Not connected to YouTube.")
    try:
        # With the scopes it was given, not SCOPES: asking a refresh for more than that fails, and a
        # sign-in from before the reports must keep uploading.
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
    except (OSError, ValueError) as error:
        raise NotConnected(f"The saved sign-in could not be read: {error}") from error
    if not creds.valid:
        if not creds.refresh_token:
            raise NotConnected("The sign-in has expired.")
        try:
            creds.refresh(Request())
        except RefreshError as error:
            raise NotConnected("Google ended the sign-in (in Testing mode it lasts 7 days). "
                               "Connect again.") from error
        _save_token(creds)
    return creds


def can_read_reports(creds) -> bool:
    return SCOPES[-1] in (creds.scopes or [])


def connect(cancelled: Callable[[], bool] = lambda: False):
    """Sign in in the browser (until done, 5 minutes pass or `cancelled` turns true) and keep the token.

    The library's local server cannot be interrupted, so it waits on a daemon thread: a cancel (or
    closing the window) returns at once, and the abandoned server ends with its timeout or the app.
    """
    from google_auth_oauthlib.flow import InstalledAppFlow

    from .video_io import Cancelled

    if not has_client():
        raise NotConnected("Choose the client_secret.json from Google Cloud first.")
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), SCOPES)
    outcome: dict = {}

    def sign_in() -> None:
        try:
            outcome["creds"] = flow.run_local_server(
                port=0, timeout_seconds=300, prompt="consent", access_type="offline",
                authorization_prompt_message="",
                success_message="Gameplay AutoCut is connected to YouTube. You can close this tab.")
        except Exception as error:  # noqa: BLE001 -- a closed tab, a timeout or a denied consent all end here
            outcome["error"] = error

    waiter = threading.Thread(target=sign_in, name="youtube-sign-in", daemon=True)
    waiter.start()
    while waiter.is_alive():
        if cancelled():
            raise Cancelled("Sign-in cancelled")
        waiter.join(0.2)
    if "error" in outcome:
        error = outcome["error"]
        raise NotConnected(f"Sign-in was not finished: {error or error.__class__.__name__}") from error
    creds = outcome.get("creds")
    if creds is None or not creds.token:
        raise NotConnected("Sign-in was not finished in the browser.")
    _save_token(creds)
    return creds


def disconnect() -> None:
    TOKEN_FILE.unlink(missing_ok=True)


def _save_token(creds) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")


def channel_name(creds) -> str:
    from google.auth.transport.requests import AuthorizedSession

    response = AuthorizedSession(creds).get(f"{API_URL}/channels", params={"part": "snippet", "mine": "true"},
                                            timeout=30)
    if response.status_code != 200:
        _raise(response)
    items = response.json().get("items") or []
    return items[0]["snippet"]["title"] if items else "(no channel on this account)"


# --------------------------------------------------------------------------- reading the channel


def api_get(creds, cancelled: Callable[[], bool] = lambda: False) -> Callable[[str, dict], dict]:
    """get(url, params) -> the JSON answer of one of YouTube's read calls, on one connection."""
    import requests
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import AuthorizedSession

    from .video_io import Cancelled

    session = AuthorizedSession(creds)

    def get(url: str, params: dict) -> dict:
        if cancelled():
            raise Cancelled("Cancelled")
        try:
            response = session.get(url, params=params, timeout=30)
        except RefreshError as error:
            raise NotConnected("Google ended the sign-in. Connect again.") from error
        except (requests.RequestException, TransportError) as error:
            raise UploadError(f"Could not reach YouTube: {error}") from error
        if response.status_code != 200:
            _raise(response)
        return response.json()

    return get


def videos_by_id(get, ids: list[str]) -> list[dict]:
    """videos.list for any number of ids (it takes 50 a call); unknown and deleted ones are left out."""
    found: list[dict] = []
    for first in range(0, len(ids), 50):
        found += get(f"{API_URL}/videos", {"part": "snippet,status,contentDetails,statistics",
                                           "id": ",".join(ids[first:first + 50])}).get("items", [])
    return found


def channel_videos(get) -> tuple[str, list[dict]]:
    """(channel id, a videos.list resource for every video of the signed-in channel, newest first)."""
    found = get(f"{API_URL}/channels", {"part": "contentDetails", "mine": "true"}).get("items") or []
    if not found:
        return "", []
    playlist = found[0].get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    ids: list[str] = []
    page = {"part": "contentDetails", "playlistId": playlist, "maxResults": 50}
    while playlist:
        answer = get(f"{API_URL}/playlistItems", page)
        ids += [item["contentDetails"]["videoId"] for item in answer.get("items", [])]
        if not answer.get("nextPageToken"):
            break
        page = {**page, "pageToken": answer["nextPageToken"]}
    return found[0]["id"], videos_by_id(get, ids)


def read_channel(creds, known: list[str], cancelled: Callable[[], bool] = lambda: False) -> tuple[str, list[dict]]:
    """For VideoList.merge_channel: every video of the channel, plus any of the `known` ids that the
    uploads list does not (yet) show but YouTube still has."""
    get = api_get(creds, cancelled)
    channel_id, items = channel_videos(get)
    missing = sorted(set(known) - {item["id"] for item in items})
    items += [i for i in videos_by_id(get, missing) if i.get("snippet", {}).get("channelId") == channel_id]
    return channel_id, items


def duration_seconds(text: str) -> float:
    """contentDetails.duration ("PT1H2M3S") in seconds; 0 when it says nothing."""
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", str(text))
    if not match:
        return 0.0
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return float(days * 86400 + hours * 3600 + minutes * 60 + seconds)


# --------------------------------------------------------------------------- upload


RETRY_STATUS = (500, 502, 503, 504)      # the resumable-upload guide's "retry with backoff" codes


def upload(creds, path: Path, resource: dict, progress: Callable[[int, int], None],
           cancelled: Callable[[], bool], log: Callable[[str], None] = lambda _m: None) -> dict:
    """Upload one video, resumably. Returns YouTube's video resource; its "id" is the video id.

    `cancelled` is polled between pieces; when it turns true the upload stops (YouTube drops a
    session that is never finished) and video_io.Cancelled is raised.
    """
    import requests
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import AuthorizedSession

    from .video_io import Cancelled

    session = AuthorizedSession(creds)
    size = Path(path).stat().st_size

    def send(method: str, url: str, **kwargs):
        """The response, or None when the connection failed (retried); a lost sign-in raises."""
        try:
            return getattr(session, method)(url, **kwargs)
        except RefreshError as error:
            raise NotConnected("Google ended the sign-in during the upload. Connect again.") from error
        except (requests.RequestException, TransportError) as error:
            log(f"Connection problem: {error}")
            return None

    for attempt in range(3):            # nothing is posted until this answers, so a retry is safe
        start = send("post", UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"},
                     json=resource, timeout=60,
                     headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
        if start is not None and start.status_code not in RETRY_STATUS:
            break
        if attempt == 2:
            break
        if cancelled():
            raise Cancelled("Upload cancelled")
        _time.sleep(2 * (attempt + 1))
    if start is None:
        raise UploadError("Could not reach YouTube.")
    if start.status_code != 200 or "Location" not in start.headers:
        _raise(start)
    location = start.headers["Location"]

    def ask():
        """Where the session is: (next byte, None), (None, the finished resource), or None if unknown."""
        response = send("put", location, data=b"", timeout=60, headers={"Content-Range": f"bytes */{size}"})
        if response is None or response.status_code in RETRY_STATUS:
            return None
        if response.status_code == 308:
            return _resume_offset(response), None
        if response.status_code in (200, 201):
            return None, response.json()
        _raise(response)                 # 404: the session expired

    def finished_anyway():
        """Every byte was sent but the answer was lost: YouTube may have made the video already.
        Asked once before giving up, so a posted short is never left unrecorded."""
        try:
            where = ask()
        except (UploadError, NotConnected, QuotaExceeded):
            return None
        return where[1] if where is not None else None

    offset, failures, sent_all = 0, 0, False
    with open(path, "rb") as fh:
        while True:
            if cancelled():
                raise Cancelled("Upload cancelled")
            fh.seek(offset)
            piece = fh.read(CHUNK)
            sent_all = sent_all or offset + len(piece) >= size
            response = send("put", location, data=piece, timeout=(30, 120),
                            headers={"Content-Range": f"bytes {offset}-{offset + len(piece) - 1}/{size}"})
            if response is not None and response.status_code in (200, 201):
                progress(size, size)
                return response.json()
            if response is not None and response.status_code == 308:
                offset, failures = _resume_offset(response), 0
                progress(offset, size)
                continue
            if response is not None and response.status_code not in RETRY_STATUS:
                _raise(response)         # refused for good (404 = the session expired)
            while True:                  # dropped connection or 5xx: wait, then ask where it stopped
                failures += 1
                if failures > RETRIES:
                    done = finished_anyway() if sent_all else None
                    if done is not None:
                        progress(size, size)
                        return done
                    code = f" (HTTP {response.status_code})" if response is not None else ""
                    raise UploadError(f"YouTube stopped answering{code}.")
                wait = min(2 ** failures, 60)
                log(f"Connection problem, retrying in {wait} s…")
                for _ in range(wait * 10):
                    if cancelled():
                        done = finished_anyway() if sent_all else None
                        if done is not None:
                            progress(size, size)
                            return done
                        raise Cancelled("Upload cancelled")
                    _time.sleep(0.1)
                where = ask()
                if where is not None:
                    break
            offset, finished = where
            if finished is not None:     # the server already had all of it
                progress(size, size)
                return finished
            progress(offset, size)


def _resume_offset(response) -> int:
    """After a 308, the next byte to send: one past the end of the Range the server has (0 without one)."""
    received = response.headers.get("Range")
    return int(received.rsplit("-", 1)[1]) + 1 if received else 0


def _raise(response) -> None:
    """YouTube's error, as an exception a person can read."""
    try:
        error = response.json().get("error", {})
    except (ValueError, AttributeError):
        error = {}
    if not isinstance(error, dict):          # OAuth endpoints answer {"error": "invalid_grant"}
        error = {"errors": [{"reason": str(error)}]}
    reasons = {e.get("reason") for e in error.get("errors", []) if isinstance(e, dict)}
    message = error.get("message") or response.text[:300] or f"HTTP {response.status_code}"
    message = re.sub(r"<[^>]+>", "", message)
    if "uploadLimitExceeded" in reasons:
        raise QuotaExceeded("The channel reached YouTube's daily upload limit (separate from the API "
                            "quota). The rest can be uploaded tomorrow.")
    if reasons & {"quotaExceeded", "dailyLimitExceeded"}:
        raise QuotaExceeded("The Google Cloud project's daily YouTube quota is used up (it resets at "
                            "midnight Pacific time). The rest can be uploaded tomorrow.")
    if reasons & {"rateLimitExceeded", "userRateLimitExceeded"}:
        raise UploadError("YouTube asks to slow down: try again in a few minutes.")
    if "youtubeSignupRequired" in reasons:   # also a 401, so before the sign-in check
        raise UploadError("This Google account has no YouTube channel yet.")
    if response.status_code == 401 or reasons & {"authError", "invalid_grant", "insufficientPermissions",
                                                 "authorizationRequired"}:
        raise NotConnected("YouTube refused the sign-in. Connect again.")
    raise UploadError(f"YouTube said: {message}")
