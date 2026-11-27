"""Read Org mode files: headings, TODO keywords, tags, planning dates and an agenda.

Org files are plain text. A heading is a line starting with one or more ``*`` and a space; it may
carry a TODO keyword, a ``[#A]`` priority, a title and ``:tags:``. The line right after it may hold
``SCHEDULED:``, ``DEADLINE:`` and ``CLOSED:`` timestamps, and a ``:PROPERTIES:`` drawer may follow.
Active timestamps (``<2024-01-17 Wed 10:00 +1w>``) put an entry in the agenda; inactive ones
(``[...]``) do not. The agenda follows Org's own rules (``org-agenda-list`` with its default
settings), read from org-agenda.el: see ``agenda`` below.

Everything is read in place: files are opened read-only, nothing is written and nothing goes over
the network. Nothing is cached, so one profile's ``paths`` never serve another's.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_MAX_CHARS = 12_000
MAX_CHARS_LIMIT = 100_000
MAX_DEPTH = 8
MAX_FILES = 2_000
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_AGENDA_DAYS = 366
DEADLINE_WARNING_DAYS = 14  # org-deadline-warning-days
SNIPPET_CHARS = 200

_HEADING = re.compile(r"^(\*+)[ \t]+(.*?)[ \t]*$")
_PRIORITY = re.compile(r"^\[#([A-Za-z0-9])\][ \t]*")
_TAGS = re.compile(r"[ \t]+(:(?:[\w@#%]+:)+)$")
_PLANNING = re.compile(r"\b(SCHEDULED|DEADLINE|CLOSED):[ \t]*(<[^>\n]*>|\[[^\]\n]*\])")
_ACTIVE = re.compile(r"<(\d{4})-(\d{2})-(\d{2})((?:[ \t]+[^<>\n]*?)?)>(?:--<(\d{4})-(\d{2})-(\d{2})((?:[ \t]+[^<>\n]*?)?)>)?")
_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?:-(\d{1,2}):(\d{2}))?$")
_REPEAT = re.compile(r"^(\.\+|\+\+|\+)(\d+)([hdwmy])(?:/\d+[hdwmy])?$")
_WARN = re.compile(r"^(--?)(\d+)([hdwmy])$")
_KEYWORD = re.compile(r"^[ \t]*#\+(\w+):[ \t]*(.*?)[ \t]*$")
_BEGIN = re.compile(r"^[ \t]*#\+begin_(\S+)", re.IGNORECASE)
_END = re.compile(r"^[ \t]*#\+end_(\S+)", re.IGNORECASE)
_FIXED = re.compile(r"^[ \t]*:([ \t]|$)")
_COMMENT = re.compile(r"^[ \t]*#([ \t]|$)")
_PROPERTY = re.compile(r"^[ \t]*:([^:\s]+):[ \t]*(.*?)[ \t]*$")
_WORD = re.compile(r'"([^"]+)"|(\S+)')
_DATE_ARG = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WDAYS = {"d": 1, "w": 7, "m": 30.4, "y": 365.25, "h": 0.041667}  # org-get-wdays

DEFAULT_TODO = (["TODO"], ["DONE"])


class SettingsError(ValueError):
    """This plugin's settings cannot be used as written."""


class LookupFailed(ValueError):
    """A file or heading the model asked for does not exist or cannot be read."""


def configured_paths(value: Any) -> list[Path]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(p, str) and p.strip() for p in value):
        raise SettingsError("settings.paths must be a list of .org files or folders holding them")
    return [Path(p.strip()).expanduser() for p in value]


def max_chars(value: Any) -> int:
    if value in (None, ""):
        return DEFAULT_MAX_CHARS
    if not isinstance(value, int) or isinstance(value, bool) or not 1_000 <= value <= MAX_CHARS_LIMIT:
        raise SettingsError(f"settings.max_chars must be an integer from 1000 to {MAX_CHARS_LIMIT}")
    return value


def todo_keywords(value: Any) -> tuple[list[str], list[str]] | None:
    """``settings.todo_keywords``: the keywords set in Emacs (``org-todo-keywords``), done ones after ``|``."""
    if value in (None, "", []):
        return None
    if isinstance(value, str):
        value = value.split()
    if not isinstance(value, list) or not all(isinstance(k, str) and k.strip() for k in value):
        raise SettingsError('settings.todo_keywords must be a list such as ["TODO", "NEXT", "|", "DONE"]')
    parsed = _parse_keywords(" ".join(value))
    if parsed is None:
        raise SettingsError('settings.todo_keywords must be a list such as ["TODO", "NEXT", "|", "DONE"]')
    return parsed


def _parse_keywords(text: str) -> tuple[list[str], list[str]] | None:
    """``TODO NEXT(n) | DONE(d!) CANCELED`` -> (open, done). Without ``|`` the last keyword is done."""
    words = [re.sub(r"\(.*\)$", "", w) for w in text.split()]
    words = [w for w in words if w]
    if not words or words == ["|"]:
        return None
    if "|" in words:
        cut = words.index("|")
        open_, done = words[:cut], [w for w in words[cut + 1:] if w != "|"]
    else:
        open_, done = words[:-1], words[-1:]
    return open_, done


# --- finding files ---------------------------------------------------------------------------


def _is_org(path: Path) -> bool:
    name = path.name
    return name.endswith(".org") and not name.startswith((".", "#")) and path.is_file() and not path.is_symlink()


def discover(paths: list[Path]) -> tuple[dict[str, Path], list[str]]:
    """Map file id to path. A configured folder is scanned (MAX_DEPTH levels, no symlinks, no
    hidden folders) for ``*.org`` files, named ``<folder>/<path inside it>``."""
    files: dict[str, Path] = {}
    problems: list[str] = []

    def add(file_id: str, path: Path) -> None:
        if len(files) >= MAX_FILES:
            return
        if file_id in files:
            n = 2
            while f"{file_id} ({n})" in files:
                n += 1
            file_id = f"{file_id} ({n})"
        files[file_id] = path

    for root in paths:
        if root.is_file():
            if root.name.endswith(".org"):
                add(root.name, root)
            else:
                problems.append(f"{root}: not an .org file")
            continue
        if not root.is_dir():
            problems.append(f"{root}: no such file or folder")
            continue
        before = len(files)
        label = root.name or str(root)
        for current, dirnames, filenames in os.walk(root, followlinks=False):
            here = Path(current)
            rel = here.relative_to(root).parts
            if len(rel) >= MAX_DEPTH:
                dirnames[:] = []
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))  # symlinks are not walked
            for name in sorted(filenames):
                if _is_org(here / name):
                    add("/".join((label, *rel, name)), here / name)
        if len(files) == before:
            problems.append(f"{root}: no .org files in this folder")
    if len(files) >= MAX_FILES:
        problems.append(f"only the first {MAX_FILES} files are offered")
    return files, problems


# --- parsing ---------------------------------------------------------------------------------


@dataclass
class Stamp:
    day: date
    start: str | None = None  # "09:30"
    end: str | None = None  # "10:00"
    repeat: tuple[str, int, str] | None = None  # ("+", 1, "w")
    warn: int | None = None  # days, from a -3d cookie
    end_day: date | None = None  # for <a>--<b> ranges
    raw: str = ""

    def as_dict(self) -> dict:
        return {"raw": self.raw, "date": self.day.isoformat()} | ({"time": self.start} if self.start else {})


@dataclass
class Heading:
    file: str
    line: int  # 1-based line of the heading
    level: int
    todo: str | None
    done: bool
    priority: str | None
    title: str
    own_tags: list[str]
    tags: list[str]  # with inherited and file tags
    path: list[str]  # titles of the parent headings
    commented: bool  # this heading or a parent is COMMENT
    category: str
    raw: str = ""  # the heading line as written
    scheduled: Stamp | None = None
    deadline: Stamp | None = None
    closed: str | None = None
    stamps: list[Stamp] = field(default_factory=list)  # other active timestamps
    end: int = 0  # line after the subtree (1-based, exclusive)
    body: list[str] = field(default_factory=list)  # its own text, up to the next heading, without planning and properties
    properties: dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.line}-{_token(self.raw)}"

    @property
    def archived(self) -> bool:
        return "ARCHIVE" in self.tags


@dataclass
class OrgFile:
    id: str
    path: Path
    title: str | None
    lines: list[str]
    headings: list[Heading]
    keywords: tuple[list[str], list[str]]


def _token(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:8]


def _parse_stamp(match: re.Match) -> Stamp | None:
    try:
        day = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
    stamp = Stamp(day=day, raw=match.group(0))
    for token in (match.group(4) or "").split():
        if (t := _TIME.match(token)):
            stamp.start = f"{int(t.group(1)):02d}:{t.group(2)}"
            if t.group(3):
                stamp.end = f"{int(t.group(3)):02d}:{t.group(4)}"
        elif (r := _REPEAT.match(token)):
            if int(r.group(2)) > 0:  # a repeater with a 0 value is void (org-closest-date)
                stamp.repeat = (r.group(1), int(r.group(2)), r.group(3))
        elif (w := _WARN.match(token)):
            stamp.warn = math.floor(int(w.group(2)) * _WDAYS[w.group(3)])
    if match.group(5):
        try:
            stamp.end_day = date(int(match.group(5)), int(match.group(6)), int(match.group(7)))
        except ValueError:
            return None
        if stamp.end_day < stamp.day:
            stamp.end_day = None
        if (times := [t for t in (match.group(8) or "").split() if _TIME.match(t)]) and stamp.end_day:
            stamp.end = times[0].split("-")[0].zfill(5)
    return stamp


def _split_heading(rest: str, keywords: tuple[list[str], list[str]]):
    todo = None
    words = rest.split(None, 1)
    if words and words[0] in keywords[0] + keywords[1]:
        todo = words[0]
        rest = words[1] if len(words) > 1 else ""
    commented = False
    if rest == "COMMENT" or rest.startswith("COMMENT "):
        commented, rest = True, rest[7:].lstrip()
    priority = None
    if (p := _PRIORITY.match(rest)):
        priority, rest = p.group(1).upper(), rest[p.end():]
    tags: list[str] = []
    if (t := _TAGS.search(rest)):
        tags = [x for x in t.group(1).split(":") if x]
        rest = rest[:t.start()]
    elif re.fullmatch(r":(?:[\w@#%]+:)+", rest.strip()):
        tags, rest = [x for x in rest.strip().split(":") if x], ""
    return todo, commented, priority, rest.strip(), tags


def _file_settings(lines: list[str], default_keywords) -> tuple[tuple[list[str], list[str]], list[str], str | None, str | None]:
    """In-buffer settings: #+TODO (and #+SEQ_TODO, #+TYP_TODO), #+FILETAGS, #+TITLE, #+CATEGORY."""
    open_: list[str] = []
    done: list[str] = []
    filetags: list[str] = []
    title = category = None
    for line in lines:
        m = _KEYWORD.match(line)
        if not m:
            continue
        key, value = m.group(1).upper(), m.group(2)
        if key in ("TODO", "SEQ_TODO", "TYP_TODO"):
            parsed = _parse_keywords(value)
            if parsed:
                open_ += [k for k in parsed[0] if k not in open_]
                done += [k for k in parsed[1] if k not in done]
        elif key == "FILETAGS":
            filetags += [t for t in value.split(":") if t.strip()]
        elif key == "TITLE" and title is None:
            title = value or None
        elif key == "CATEGORY" and category is None:
            category = value or None
    keywords = (open_, done) if open_ or done else default_keywords
    return keywords, filetags, title, category


def parse(file_id: str, path: Path, default_keywords=None) -> OrgFile:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise LookupFailed(f"{file_id}: cannot be read: {exc.strerror or exc}") from None
    if size > MAX_FILE_BYTES:
        raise LookupFailed(f"{file_id}: larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    try:
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError as exc:
        raise LookupFailed(f"{file_id}: cannot be read: {exc.strerror or exc}") from None
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    keywords, filetags, title, file_category = _file_settings(lines, default_keywords or DEFAULT_TODO)
    category = file_category or path.stem
    headings: list[Heading] = []
    stack: list[Heading] = []
    current: Heading | None = None
    block: str | None = None
    drawer = False
    expect_planning = False
    for index, line in enumerate(lines):
        number = index + 1
        m = _HEADING.match(line)
        if m:
            level = len(m.group(1))
            todo, commented, priority, heading_title, own = _split_heading(m.group(2), keywords)
            while stack and stack[-1].level >= level:
                stack.pop().end = number
            parent_tags = stack[-1].tags if stack else filetags
            tags = list(dict.fromkeys([*parent_tags, *own]))
            current = Heading(
                file=file_id, line=number, level=level, todo=todo, done=todo in keywords[1],
                priority=priority, title=heading_title, own_tags=own, tags=tags,
                path=[h.title for h in stack], commented=commented or any(h.commented for h in stack),
                category=stack[-1].category if stack else category, raw=line,
            )
            # Active timestamps in the heading itself count (a meeting written in the title).
            for s in _ACTIVE.finditer(heading_title):
                if (stamp := _parse_stamp(s)):
                    current.stamps.append(stamp)
            headings.append(current)
            stack.append(current)
            block, drawer, expect_planning = None, False, True
            continue
        if current is None:
            continue  # text before the first heading is not part of the agenda
        if expect_planning:
            expect_planning = False
            if _PLANNING.search(line) and not _PLANNING.sub("", line).strip():
                for kind, raw in _PLANNING.findall(line):
                    if kind == "CLOSED":
                        current.closed = raw
                        continue
                    sm = _ACTIVE.fullmatch(raw)
                    stamp = _parse_stamp(sm) if sm else None
                    if kind == "SCHEDULED":
                        current.scheduled = stamp
                    else:
                        current.deadline = stamp
                continue
        stripped = line.strip()
        if not drawer and stripped.upper() != ":PROPERTIES:":
            current.body.append(line)  # its text: not the planning line or the property drawer
        if block:
            if (e := _END.match(line)) and e.group(1).lower() == block:
                block = None
            continue
        if (b := _BEGIN.match(line)):
            block = b.group(1).lower()
            continue
        if stripped.upper() == ":PROPERTIES:":
            drawer = True
            continue
        if drawer:
            if stripped.upper() == ":END:":
                drawer = False
                continue
            if (p := _PROPERTY.match(line)):
                key, value = p.group(1).upper(), p.group(2)
                current.properties[key] = value
                if key == "CATEGORY" and value:
                    current.category = value
            # Timestamps in property values are agenda entries too (test-org-agenda/property-timestamp).
        elif _FIXED.match(line) or _COMMENT.match(line) or _KEYWORD.match(line):
            continue
        for s in _ACTIVE.finditer(line):  # diary sexps (<%%(...)>) never match: they hold no date
            if (stamp := _parse_stamp(s)):
                current.stamps.append(stamp)
    for h in stack:
        h.end = len(lines) + 1
    return OrgFile(file_id, path, title, lines, headings, keywords)


def _load(files: dict[str, Path], keywords) -> tuple[list[OrgFile], list[str]]:
    parsed, problems = [], []
    for file_id, path in files.items():
        try:
            parsed.append(parse(file_id, path, keywords))
        except LookupFailed as exc:
            problems.append(str(exc))
    return parsed, problems


def _select(files: dict[str, Path], name: str | None) -> dict[str, Path]:
    if name is None:
        return files
    if name in files:
        return {name: files[name]}
    prefix = name.rstrip("/") + "/"
    chosen = {k: v for k, v in files.items() if k.startswith(prefix)}
    if not chosen:
        raise LookupFailed(f"no file {name!r}; org_files lists the file ids")
    return chosen


# --- dates -----------------------------------------------------------------------------------


def _shift_months(base: date, months: int) -> date:
    """Org's month arithmetic (org-closest-date): same day number, overflowing into the next month
    the way ``calendar-absolute-from-gregorian`` does, so Jan 31 + 1m is Mar 2 (or Mar 3)."""
    index = base.month - 1 + months
    return date(base.year + index // 12, index % 12 + 1, 1) + timedelta(days=base.day - 1)


def _occurrences(stamp: Stamp, lo: date, hi: date) -> list[date]:
    """Days in [lo, hi] on which a timestamp falls: its own day, plus its repeats after it."""
    if stamp.repeat is None:
        return [stamp.day] if lo <= stamp.day <= hi else []
    _, value, unit = stamp.repeat
    out: list[date] = []
    if unit in ("d", "w"):
        step = value * (7 if unit == "w" else 1)
        k = max(0, -(-(lo - stamp.day).days // step))
        day = stamp.day + timedelta(days=k * step)
        while day <= hi:
            out.append(day)
            day += timedelta(days=step)
    elif unit in ("m", "y"):
        step = value * (12 if unit == "y" else 1)
        k = max(0, ((lo.year - stamp.day.year) * 12 + lo.month - stamp.day.month) // step - 1)
        while True:
            day = _shift_months(stamp.day, k * step)
            if day > hi:
                break
            if day >= lo:
                out.append(day)
            k += 1
    else:  # hours
        start = datetime.combine(stamp.day, datetime.strptime(stamp.start or "00:00", "%H:%M").time())
        k = max(0, math.floor((datetime.combine(lo, datetime.min.time()) - start).total_seconds() / 3600 / value))
        moment = start + timedelta(hours=k * value)
        while moment.date() <= hi:
            if moment.date() >= lo and (not out or out[-1] != moment.date()):
                out.append(moment.date())
            moment += timedelta(hours=value)
    return out


def _day(value: str | None, name: str) -> date | None:
    if value is None:
        return None
    if not _DATE_ARG.match(value):
        raise LookupFailed(f"{name} must be a date written YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise LookupFailed(f"{name} must be a real date written YYYY-MM-DD") from None


def today() -> date:
    return date.today()


# --- tools -----------------------------------------------------------------------------------


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _terms(query: str) -> list[str]:
    return [_fold(a or b) for a, b in _WORD.findall(query) if (a or b).strip()]


def _summary(h: Heading) -> dict:
    row: dict[str, Any] = {"file": h.file, "id": h.id, "heading": h.title}
    if h.path:
        row["outline"] = " / ".join(h.path)
    for key in ("todo", "priority"):
        if getattr(h, key):
            row[key] = getattr(h, key)
    if h.tags:
        row["tags"] = h.tags
    if h.scheduled:
        row["scheduled"] = h.scheduled.raw
    if h.deadline:
        row["deadline"] = h.deadline.raw
    if h.closed:
        row["closed"] = h.closed
    return row


def _snippet(lines: list[str], terms: list[str]) -> str:
    flat = " ".join(line.strip() for line in lines if line.strip())
    folded = _fold(flat)
    at = min((i for i in (folded.find(t) for t in terms) if i != -1), default=-1)
    if at == -1 or len(folded) != len(flat):
        at = 0
    start = max(0, at - SNIPPET_CHARS // 3)
    piece = flat[start:start + SNIPPET_CHARS]
    return ("…" if start else "") + piece + ("…" if start + SNIPPET_CHARS < len(flat) else "")


def list_files(files: dict[str, Path], problems: list[str], keywords) -> dict:
    parsed, more = _load(files, keywords)
    rows = []
    for f in parsed:
        open_count = sum(1 for h in f.headings if h.todo and not h.done)
        row: dict[str, Any] = {"id": f.id, "headings": len(f.headings), "open_todos": open_count,
                               "todo_keywords": f.keywords[0] + ["|"] + f.keywords[1]}
        if f.title:
            row["title"] = f.title
        rows.append(row)
    result: dict[str, Any] = {"files": rows}
    if problems or more:
        result["problems"] = problems + more
    if not rows:
        result["hint"] = "configure plugins.entries.org-files.settings.paths with .org files or folders"
    return result


def search(files, problems, keywords, *, query, file, todo, tags, priority, headings_only, limit) -> dict:
    chosen = _select(files, file)
    terms = _terms(query) if query else []
    wanted_tags = [t.casefold() for t in tags or []]
    parsed, more = _load(chosen, keywords)
    results, matched = [], 0
    for f in parsed:
        for h in f.headings:
            if todo is not None:
                if todo == "open" and (not h.todo or h.done):
                    continue
                if todo == "done" and not h.done:
                    continue
                if todo not in ("open", "done", "any") and h.todo != todo:
                    continue
                if todo == "any" and not h.todo:
                    continue
            if wanted_tags and not all(t in [x.casefold() for x in h.tags] for t in wanted_tags):
                continue
            if priority and h.priority != priority.upper():
                continue
            if terms:
                head = _fold(h.title)
                missing = [t for t in terms if t not in head]
                if missing:
                    if headings_only:
                        continue
                    body = _fold("\n".join(h.body))
                    if any(t not in body for t in missing):
                        continue
            matched += 1
            if len(results) < limit:
                row = _summary(h)
                if terms:
                    snippet = _snippet(h.body, terms)
                    if snippet:
                        row["snippet"] = snippet
                results.append(row)
    out: dict[str, Any] = {"results": results, "matches": matched}
    if matched > len(results):
        out["note"] = f"showing the first {len(results)} of {matched} matches; narrow the search or raise limit"
    if problems or more:
        out["problems"] = problems + more
    return out


_ORDER = {"scheduled": 0, "deadline": 1, "timestamp": 2}  # within a day and time, as in test-org-agenda


def agenda(files, problems, keywords, *, start: str | None, days: int, file: str | None) -> dict:
    """Agenda entries for ``days`` days from ``start`` (default today), as ``org-agenda-list`` shows them
    with Org's default settings:

    - SCHEDULED: on its own day; if not done and in the past, on today as overdue (``Sched. Nx``);
      on later days where its repeater falls. A ``-2d`` delay hides it for that many days. A done
      entry shows only on its own day.
    - DEADLINE: on its own day and on later days where its repeater falls; if not done, also on
      today when it is past (``N d. ago``) or at most its warning days away (``-5d``, else 14).
    - Other active timestamps, in the text or in a property drawer: on each day they fall on,
      repeats included; a ``<a>--<b>`` range on every day it spans. Done entries are shown too.
    - Skipped: timestamps in blocks, fixed-width or comment lines, before the first heading, in
      COMMENT subtrees and in subtrees tagged ARCHIVE; inactive ``[...]`` timestamps; diary sexps.
    """
    if not 1 <= days <= MAX_AGENDA_DAYS:
        raise LookupFailed(f"days must be from 1 to {MAX_AGENDA_DAYS}")
    now = today()
    lo = _day(start, "start") or now
    hi = lo + timedelta(days=days - 1)
    shows_today = lo <= now <= hi
    parsed, more = _load(_select(files, file), keywords)
    entries: list[tuple] = []

    def add(day: date, kind: str, h: Heading, stamp: Stamp, note: str | None = None, timed: bool = True):
        row = _summary(h)
        row = {"date": day.isoformat(), "kind": kind} | ({"time": stamp.start} if timed and stamp.start else {}) | row
        if timed and stamp.end:
            row["end_time"] = stamp.end
        if note:
            row["note"] = note
        row["category"] = h.category
        entries.append((day, row.get("time") or "99:99", _ORDER[kind], len(entries), row))

    for f in parsed:
        for h in f.headings:
            if h.commented or h.archived:
                continue
            s = h.scheduled
            if s:
                delay = s.warn or 0
                if lo <= s.day <= hi and delay == 0:
                    add(s.day, "scheduled", h, s)
                if not h.done:
                    if shows_today and s.day < now and (now - s.day).days >= delay:
                        add(now, "scheduled", h, s, note=f"scheduled {(now - s.day).days} days ago", timed=False)
                    if s.repeat:
                        for day in _occurrences(s, max(lo, now + timedelta(days=1)), hi):
                            if day != s.day and (day - s.day).days >= delay:
                                add(day, "scheduled", h, s, note="repeat")
            d = h.deadline
            if d:
                if lo <= d.day <= hi:
                    add(d.day, "deadline", h, d)
                if not h.done:
                    if d.repeat:
                        for day in _occurrences(d, max(lo, now + timedelta(days=1)), hi):
                            if day != d.day:
                                add(day, "deadline", h, d, note="repeat")
                    if shows_today and d.day != now:
                        gap = (d.day - now).days
                        warn = DEADLINE_WARNING_DAYS if d.warn is None else d.warn
                        if gap < 0:
                            add(now, "deadline", h, d, note=f"deadline was {-gap} days ago", timed=False)
                        elif gap <= warn:
                            add(now, "deadline", h, d, note=f"deadline in {gap} days", timed=False)
            for stamp in h.stamps:
                if stamp.end_day:
                    span = (stamp.end_day - stamp.day).days + 1
                    day = max(lo, stamp.day)
                    while day <= min(hi, stamp.end_day):
                        n = (day - stamp.day).days + 1
                        first, last = n == 1, n == span
                        row_stamp = Stamp(day=day, start=stamp.start if first else None,
                                          end=stamp.end if last else None, raw=stamp.raw)
                        add(day, "timestamp", h, row_stamp, note=f"day {n} of {span}")
                        day += timedelta(days=1)
                    continue
                for day in _occurrences(stamp, lo, hi):
                    add(day, "timestamp", h, stamp)
    entries.sort(key=lambda e: e[:4])
    out: dict[str, Any] = {"start": lo.isoformat(), "end": hi.isoformat(), "today": now.isoformat(),
                           "entries": [e[4] for e in entries]}
    if problems or more:
        out["problems"] = problems + more
    return out


def read(files, keywords, file_id: str, heading_id: str | None, offset: int | None, limit_chars: int) -> dict:
    if file_id not in files:
        raise LookupFailed(f"no file {file_id!r}; org_files lists the file ids")
    f = parse(file_id, files[file_id], keywords)
    result: dict[str, Any] = {"file": file_id}
    if heading_id is None:
        text = "\n".join(f.lines).strip("\n")
        if f.title:
            result["title"] = f.title
        children = [h for h in f.headings if h.level == min((x.level for x in f.headings), default=1)]
    else:
        m = re.fullmatch(r"(\d+)-([0-9a-f]{8})", heading_id)
        if not m:
            raise LookupFailed(f"{heading_id!r} is not a heading id from org_search or org_agenda")
        line, token = int(m.group(1)), m.group(2)
        found = [h for h in f.headings if h.line == line and _token(h.raw) == token]
        if not found:  # the file was edited: find the same heading line elsewhere
            found = [h for h in f.headings if _token(h.raw) == token]
            if len(found) != 1:
                raise LookupFailed("this heading is no longer in the file (it was edited or moved); search again")
        h = found[0]
        result |= _summary(h)
        if h.properties:
            result["properties"] = h.properties
        text = "\n".join(f.lines[h.line - 1:h.end - 1]).strip("\n")
        children = [c for c in f.headings if h.line < c.line < h.end and c.level == min(
            (x.level for x in f.headings if h.line < x.line < h.end), default=0)]
    start = offset or 0
    if start > len(text):
        raise LookupFailed(f"offset {start} is past the end of the text ({len(text)} characters)")
    result["text"] = text[start:start + limit_chars]
    result["chars"] = len(text)
    result["offset"] = start
    if start + limit_chars < len(text):
        result["next_offset"] = start + limit_chars
    if start == 0 and children:
        result["children"] = [{"id": c.id, "heading": c.title} | ({"todo": c.todo} if c.todo else {})
                              for c in children[:100]]
    return result
