"""End-to-end tests against Org files written the way Org mode users write them.

The fixture is a GTD-style setup: per-file #+TODO keywords with fast-access keys, #+FILETAGS,
#+CATEGORY and CATEGORY properties, priorities, inherited tags, weekly, daily and monthly repeaters,
a deadline warning cookie, a scheduling delay, date ranges, appointments in headings, a COMMENT
subtree and an ARCHIVE-tagged one, and the look-alikes Org's own agenda tests (test-org-agenda.el)
check are ignored: timestamps in source and example blocks, fixed-width and comment lines,
inactive [timestamps], and text before the first heading. A second file uses CRLF line ends and
accented text, and Emacs's lock and auto-save files sit next to them. Set ``ORG_FILES_REAL`` to
real Org files or folders (separated like PATH) to also run against them.
"""
import hashlib
import importlib
import json
import os
import socket
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

GTD = """\
#+TITLE: Getting things done
#+TODO: TODO(t) NEXT(n) WAITING(w@/!) | DONE(d!) CANCELLED(c@)
#+FILETAGS: :personal:
#+CATEGORY: home
<2024-03-12 Tue> before the first heading is not an agenda entry

* Projects                                                          :project:
** NEXT [#A] Renew passport                                          :errand:
DEADLINE: <2024-03-20 Wed -5d>
The photo booth is at the post office.
** TODO Weekly review
SCHEDULED: <2024-03-11 Mon +1w>
Inbox to zero, then the calendar.
** WAITING Reply from the landlord
SCHEDULED: <2024-03-01 Fri>
- State "WAITING"    from "TODO"       [2024-03-01 Fri 09:12] \\\\
  Asked about the deposit.
** DONE File taxes
CLOSED: [2024-03-05 Tue 10:12] SCHEDULED: <2024-03-04 Mon>
** CANCELLED Old plan
** TODO Repaint the hallway
SCHEDULED: <2024-03-05 Tue -14d>
* Calendar
** Dentist <2024-03-14 Thu 15:30>
** Conference in Lisbon
<2024-03-18 Mon 09:00>--<2024-03-20 Wed 17:00>
** Standup
<2024-03-12 Tue 09:00-09:15 +1d>
** Rent
<2024-01-31 Wed +1m>
** TODO Water the plants
DEADLINE: <2024-03-13 Wed .+3d>
** Void repeat
<2024-03-14 Thu +0d>
** DONE Return the library books
CLOSED: [2024-03-09 Sat 11:00] DEADLINE: <2024-03-10 Sun +1w>
* COMMENT Ideas
** TODO Hidden from the agenda
SCHEDULED: <2024-03-12 Tue>
* Old stuff                                                         :ARCHIVE:
** TODO Archived task
DEADLINE: <2024-03-13 Wed>
* Notes
:PROPERTIES:
:CREATED:  <2024-03-13 Wed>
:ID:       5f1c2a9e-notes
:END:
*Bold* words at the start of a line do not make a heading.
Nothing in this block is an entry:
#+begin_src emacs-lisp
;; SCHEDULED: <2024-03-12 Tue>
(message "<2024-03-12 Tue>")
#+end_src
#+BEGIN_EXAMPLE
DEADLINE: <2024-03-12 Tue>
#+END_EXAMPLE
: <2024-03-12 Tue> in a fixed-width line
# <2024-03-12 Tue> in a comment
An inactive [2024-03-12 Tue] timestamp, and a misplaced
SCHEDULED: <2024-03-15 Fri> line, which Org reads as a plain timestamp.
"""

WORK = (
    "#+TITLE: Travail\n"
    "* Réunions :work:\n"
    ":PROPERTIES:\n"
    ":CATEGORY: bureau\n"
    ":END:\n"
    "** TODO Préparer la présentation pour Zoë\n"
    "SCHEDULED: <2024-03-12 Tue 14:00>\n"
    "Les diapositives sont dans le dossier partagé.\n"
    "*** Sous-tâche : relire les chiffres :finance:\n"
    "** DONE Écrire le compte rendu\n"
    "CLOSED: [2024-03-08 Fri 17:00]\n"
    "* TODO [#B] Call Ana about the café\n"
).replace("\n", "\r\n")

MONTHLY = "* Bills\n** Rent\n<2024-01-31 Wed +1m>\n** Insurance\n<2024-02-29 Thu +1y>\n"


@pytest.fixture(scope="module")
def org_dir(tmp_path_factory):
    root = tmp_path_factory.mktemp("org")
    (root / "gtd.org").write_text(GTD)
    (root / "work").mkdir()
    (root / "work" / "travail.org").write_bytes(WORK.encode())
    (root / "#gtd.org#").write_text("* TODO auto-save copy\n")  # Emacs auto-save file
    (root / ".#travail.org").write_text("user@host.1234:1700000000")  # a lock file where symlinks are not possible
    (root / ".hidden.org").write_text("* TODO a hidden file\n")
    (root / ".#gtd.org").symlink_to("user@host.1234:1700000000")  # Emacs lock file (dangling symlink)
    (root / ".git").mkdir()
    (root / ".git" / "hidden.org").write_text("* TODO in a hidden folder\n")
    (root / "notes.txt").write_text("* TODO not an org file\n")
    (root / "gtd.org_archive").write_text("* DONE archived file\n")
    (root / "outside").mkdir()
    (root / "outside" / "secret.org").write_text("* TODO secret\n")
    (root / "work" / "linked").symlink_to(root / "outside", target_is_directory=True)
    return root


@pytest.fixture(scope="module")
def plugin():
    sys.path.insert(0, str(ROOT.parent))
    try:
        return importlib.import_module(ROOT.name)
    finally:
        sys.path.remove(str(ROOT.parent))


@pytest.fixture(scope="module")
def orgfiles(plugin):
    return importlib.import_module(f"{ROOT.name}.orgfiles")


@pytest.fixture
def on(orgfiles, monkeypatch):
    """Set the day the agenda calls today."""
    def set_today(day):
        monkeypatch.setattr(orgfiles, "today", lambda: date.fromisoformat(day))
    set_today("2024-03-12")
    return set_today


class _Ctx:
    """The slice of Hermes's PluginContext this plugin uses."""

    def __init__(self, settings):
        self.settings, self.tools = settings, {}

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def register_tool(self, **kw):
        self.tools[kw["name"]] = kw


def _tools(plugin, settings):
    ctx = _Ctx(settings)
    plugin.register(ctx)
    return ctx.tools


def _run(tool, args):
    return json.loads(tool["handler"](args))


@pytest.fixture
def tools(plugin, org_dir):
    return _tools(plugin, {"paths": [str(org_dir)]})


def _agenda(tools, **args):
    result = _run(tools["org_agenda"], args)
    assert "error" not in result, result
    return [(e["date"], e["kind"], e["heading"], e.get("note")) for e in result["entries"]]


def test_registers_exactly_the_declared_tools(plugin):
    manifest = (ROOT / "plugin.yaml").read_text()
    registered = _tools(plugin, {})
    assert sorted(registered) == ["org_agenda", "org_files", "org_read", "org_search"]
    for name in registered:
        assert f"  - {name}" in manifest
        assert registered[name]["toolset"] == "org_files"


def test_tools_are_offered_only_while_paths_are_configured(plugin, org_dir):
    assert not _tools(plugin, {})["org_agenda"]["check_fn"]()
    assert _tools(plugin, {"paths": [str(org_dir)]})["org_agenda"]["check_fn"]()
    assert "no Org file paths" in _run(_tools(plugin, {})["org_files"], {})["error"]


def test_files_are_found_without_lock_autosave_hidden_or_linked_ones(tools, org_dir):
    listed = _run(tools["org_files"], {})
    assert "problems" not in listed
    rows = {f["id"]: f for f in listed["files"]}
    name = org_dir.name
    assert sorted(rows) == [f"{name}/gtd.org", f"{name}/outside/secret.org", f"{name}/work/travail.org"]
    assert rows[f"{name}/gtd.org"] == {
        "id": f"{name}/gtd.org", "title": "Getting things done", "headings": 20, "open_todos": 7,
        "todo_keywords": ["TODO", "NEXT", "WAITING", "|", "DONE", "CANCELLED"]}
    assert rows[f"{name}/work/travail.org"]["todo_keywords"] == ["TODO", "|", "DONE"]


def test_missing_and_unusable_paths_are_reported(plugin, org_dir, tmp_path):
    (tmp_path / "empty").mkdir()
    tools = _tools(plugin, {"paths": [str(tmp_path / "nope"), str(org_dir / "notes.txt"), str(tmp_path / "empty"),
                                      str(org_dir / "gtd.org")]})
    listed = _run(tools["org_files"], {})
    assert [f["id"] for f in listed["files"]] == ["gtd.org"]
    problems = " | ".join(listed["problems"])
    assert "nope: no such file or folder" in problems
    assert "notes.txt: not an .org file" in problems
    assert "empty: no .org files in this folder" in problems


def test_headings_carry_keywords_priority_inherited_tags_and_dates(tools, org_dir):
    hit = _run(tools["org_search"], {"query": "passport"})["results"]
    assert hit == [{
        "file": f"{org_dir.name}/gtd.org", "id": hit[0]["id"], "heading": "Renew passport", "outline": "Projects",
        "todo": "NEXT", "priority": "A", "tags": ["personal", "project", "errand"],
        "deadline": "<2024-03-20 Wed -5d>", "snippet": "The photo booth is at the post office."}]
    taxes = _run(tools["org_search"], {"query": "taxes"})["results"][0]
    assert taxes["todo"] == "DONE" and taxes["closed"] == "[2024-03-05 Tue 10:12]"
    assert taxes["scheduled"] == "<2024-03-04 Mon>"


def test_search_filters_by_todo_state_tags_priority_and_file(tools, org_dir):
    def headings(**args):
        return [r["heading"] for r in _run(tools["org_search"], args)["results"]]
    assert headings(todo="WAITING") == ["Reply from the landlord"]
    assert headings(todo="open", file=f"{org_dir.name}/gtd.org") == [
        "Renew passport", "Weekly review", "Reply from the landlord", "Repaint the hallway",
        "Water the plants", "Hidden from the agenda", "Archived task"]
    assert headings(todo="done") == ["File taxes", "Old plan", "Return the library books", "Écrire le compte rendu"]
    assert headings(tags=["errand"]) == ["Renew passport"]
    assert headings(tags=["work", "finance"]) == ["Sous-tâche : relire les chiffres"]
    assert headings(priority="b") == ["Call Ana about the café"]
    assert headings(file=f"{org_dir.name}/work", todo="any") == [
        "Préparer la présentation pour Zoë", "Écrire le compte rendu", "Call Ana about the café"]


def test_search_ignores_case_and_accents_and_matches_text_and_outline(tools):
    def headings(**args):
        return [r["heading"] for r in _run(tools["org_search"], args)["results"]]
    assert headings(query="PREPARER zoe") == ["Préparer la présentation pour Zoë"]
    assert headings(query="cafe") == ["Call Ana about the café"]
    assert headings(query="diapositives") == ["Préparer la présentation pour Zoë"]
    assert headings(query="diapositives", headings_only=True) == []
    assert headings(query="réunions chiffres") == []  # words of a parent heading do not count
    assert headings(query="photo deadline") == []  # nor the planning line
    assert headings(query="5f1c2a9e") == []  # nor the property drawer
    assert headings(query='"to zero"') == ["Weekly review"]
    assert headings(query='"zero to"') == []
    assert headings(query="deposit") == ["Reply from the landlord"]


def test_the_agenda_week_follows_org_agendas_rules(tools, on):
    assert _agenda(tools, start="2024-03-11", days=7) == [
        # Mon 11: the weekly review's own day.
        ("2024-03-11", "scheduled", "Weekly review", None),
        # Tue 12 (today): overdue scheduled items, the daily standup, the deadline within its 14 days.
        ("2024-03-12", "timestamp", "Standup", None),
        ("2024-03-12", "scheduled", "Préparer la présentation pour Zoë", None),
        ("2024-03-12", "scheduled", "Weekly review", "scheduled 1 days ago"),
        ("2024-03-12", "scheduled", "Reply from the landlord", "scheduled 11 days ago"),
        ("2024-03-12", "deadline", "Water the plants", "deadline in 1 days"),
        # Wed 13: the deadline's own day, a timestamp from a property drawer.
        ("2024-03-13", "timestamp", "Standup", None),
        ("2024-03-13", "deadline", "Water the plants", None),
        ("2024-03-13", "timestamp", "Notes", None),
        ("2024-03-14", "timestamp", "Standup", None),
        ("2024-03-14", "timestamp", "Dentist <2024-03-14 Thu 15:30>", None),  # Org keeps the stamp in the title
        ("2024-03-14", "timestamp", "Void repeat", None),  # a +0d repeater is void: just its own day
        ("2024-03-15", "timestamp", "Standup", None),
        ("2024-03-15", "timestamp", "Notes", None),  # the misplaced SCHEDULED line
        ("2024-03-16", "timestamp", "Standup", None),
        ("2024-03-16", "deadline", "Water the plants", "repeat"),
        ("2024-03-17", "timestamp", "Standup", None),
    ]


def test_agenda_entries_carry_times_categories_and_ids(tools, on, org_dir):
    entries = _run(tools["org_agenda"], {"start": "2024-03-12", "days": 1})["entries"]
    standup = entries[0]
    assert standup["time"] == "09:00" and standup["end_time"] == "09:15"
    assert standup["category"] == "home" and standup["file"] == f"{org_dir.name}/gtd.org"
    presentation = entries[1]
    assert presentation["time"] == "14:00" and presentation["category"] == "bureau"  # CATEGORY property, inherited
    assert presentation["tags"] == ["work"]
    overdue = next(e for e in entries if e["heading"] == "Reply from the landlord")
    assert "time" not in overdue and overdue["todo"] == "WAITING"
    text = _run(tools["org_read"], {"file": overdue["file"], "id": overdue["id"]})["text"]
    assert text.startswith("** WAITING Reply from the landlord")


def test_deadline_warning_cookie_and_overdue_deadlines(tools, on):
    on("2024-03-14")
    assert ("2024-03-14", "deadline", "Renew passport", "deadline in 6 days") not in _agenda(tools, days=1)
    on("2024-03-15")
    assert ("2024-03-15", "deadline", "Renew passport", "deadline in 5 days") in _agenda(tools, days=1)
    on("2024-03-25")
    today = _agenda(tools, days=1)
    assert ("2024-03-25", "deadline", "Renew passport", "deadline was 5 days ago") in today


def test_a_scheduling_delay_hides_the_entry_until_it_has_passed(tools, on):
    on("2024-03-18")  # 13 days after its date: still hidden by -14d
    assert not [e for e in _agenda(tools, days=1) if e[2] == "Repaint the hallway"]
    on("2024-03-19")
    assert ("2024-03-19", "scheduled", "Repaint the hallway", "scheduled 14 days ago") in _agenda(tools, days=1)
    assert not [e for e in _agenda(tools, start="2024-03-05", days=1) if e[2] == "Repaint the hallway"]


def test_done_entries_show_only_on_their_own_day(tools, on):
    on("2024-03-12")
    assert ("2024-03-04", "scheduled", "File taxes", None) in _agenda(tools, start="2024-03-04", days=1)
    assert not [e for e in _agenda(tools, days=1) if e[2] == "File taxes"]


def test_past_days_show_own_dates_but_not_repeats(tools, on):
    past = _agenda(tools, start="2024-03-01", days=7)
    assert ("2024-03-01", "scheduled", "Reply from the landlord", None) in past
    assert not [e for e in past if e[1] == "scheduled" and e[3] == "repeat"]
    assert not [e for e in past if "ago" in (e[3] or "")]  # today is not in this span


def test_a_done_repeating_deadline_shows_neither_overdue_nor_repeats(tools, on):
    on("2024-03-12")
    assert not [e for e in _agenda(tools, start="2024-03-11", days=14) if e[2] == "Return the library books"]
    assert ("2024-03-10", "deadline", "Return the library books", None) in _agenda(tools, start="2024-03-10", days=1)


def test_repeats_are_not_shown_on_days_before_today(tools, on):
    on("2024-03-25")  # the weekly review (from Mar 11, +1w) would fall on Mar 18
    assert not [e for e in _agenda(tools, start="2024-03-18", days=7) if e[2] == "Weekly review"]
    on("2024-03-15")
    assert ("2024-03-18", "scheduled", "Weekly review", "repeat") in _agenda(tools, start="2024-03-18", days=1)


def test_ranges_show_on_every_day_with_start_and_end_times(tools, on):
    entries = _run(tools["org_agenda"], {"start": "2024-03-18", "days": 3})["entries"]
    lisbon = [e for e in entries if e["heading"] == "Conference in Lisbon"]
    assert [(e["date"], e.get("time"), e.get("end_time"), e["note"]) for e in lisbon] == [
        ("2024-03-18", "09:00", None, "day 1 of 3"),
        ("2024-03-19", None, None, "day 2 of 3"),
        ("2024-03-20", None, "17:00", "day 3 of 3")]


def test_monthly_and_yearly_repeats_overflow_like_org(plugin, orgfiles, on, tmp_path):
    (tmp_path / "bills.org").write_text(MONTHLY)
    tools = _tools(plugin, {"paths": [str(tmp_path / "bills.org")]})
    on("2024-01-01")
    rent = [e[0] for e in _agenda(tools, start="2024-01-01", days=160) if e[2] == "Rent"]
    # Jan 31 + 1m is "Feb 31", which Org's calendar arithmetic makes Mar 2 (2024 is a leap year).
    assert rent == ["2024-01-31", "2024-03-02", "2024-03-31", "2024-05-01", "2024-05-31"]
    insurance = [e[0] for start in ("2024-01-01", "2025-01-01", "2026-01-01", "2027-01-01")
                 for e in _agenda(tools, start=start, days=365) if e[2] == "Insurance"]
    assert insurance == ["2024-02-29", "2025-03-01", "2026-03-01", "2027-03-01"]


def test_commented_archived_blocks_fixed_width_inactive_and_preamble_are_not_entries(tools, on):
    today = _agenda(tools, days=1)
    names = {e[2] for e in today}
    assert "Hidden from the agenda" not in names and "Archived task" not in names
    assert not [e for e in today if e[2] == "Notes"]  # every 2024-03-12 look-alike under Notes is skipped


def test_read_returns_the_subtree_with_properties_and_children(tools, org_dir):
    projects = _run(tools["org_search"], {"query": "projects", "headings_only": True})["results"][0]
    entry = _run(tools["org_read"], {"file": projects["file"], "id": projects["id"]})
    assert entry["text"].startswith("* Projects") and entry["text"].endswith("SCHEDULED: <2024-03-05 Tue -14d>")
    assert [c["heading"] for c in entry["children"]] == [
        "Renew passport", "Weekly review", "Reply from the landlord", "File taxes", "Old plan", "Repaint the hallway"]
    child = entry["children"][0]
    assert child["todo"] == "NEXT"
    assert _run(tools["org_read"], {"file": projects["file"], "id": child["id"]})["heading"] == "Renew passport"
    notes = _run(tools["org_search"], {"query": "notes", "headings_only": True})["results"][0]
    assert _run(tools["org_read"], {"file": notes["file"], "id": notes["id"]})["properties"] == {
        "CREATED": "<2024-03-13 Wed>", "ID": "5f1c2a9e-notes"}


def test_read_a_whole_file_in_parts(plugin, org_dir):
    tools = _tools(plugin, {"paths": [str(org_dir / "gtd.org")], "max_chars": 1000})
    parts, offset = [], 0
    while offset is not None:
        part = _run(tools["org_read"], {"file": "gtd.org", "offset": offset})
        assert len(part["text"]) <= 1000
        parts.append(part)
        offset = part.get("next_offset")
    assert "".join(p["text"] for p in parts) == GTD.strip("\n")
    assert parts[0]["title"] == "Getting things done"
    assert [c["heading"] for c in parts[0]["children"]] == ["Projects", "Calendar", "Ideas", "Old stuff", "Notes"]
    assert "children" not in parts[1]


def test_a_heading_id_follows_the_heading_when_lines_above_change(plugin, tmp_path):
    path = tmp_path / "todo.org"
    path.write_text("* TODO First\n* TODO Second\nbody\n")
    tools = _tools(plugin, {"paths": [str(path)]})
    hit = _run(tools["org_search"], {"query": "second"})["results"][0]
    path.write_text("#+TITLE: Added later\n\n* TODO First\n* TODO Second\nbody\n")
    assert _run(tools["org_read"], {"file": "todo.org", "id": hit["id"]})["text"] == "* TODO Second\nbody"
    path.write_text("* TODO First\n* DONE Second\nbody\n")  # the heading line itself changed
    assert "no longer in the file" in _run(tools["org_read"], {"file": "todo.org", "id": hit["id"]})["error"]
    path.write_text("* TODO Second\n* TODO Second\n")  # ambiguous: two identical headings, neither on its line
    hit = {"id": hit["id"].replace("2-", "9-", 1)}
    assert "no longer in the file" in _run(tools["org_read"], {"file": "todo.org", "id": hit["id"]})["error"]


def test_configured_todo_keywords_apply_to_files_without_their_own(plugin, org_dir):
    tools = _tools(plugin, {"paths": [str(org_dir / "work")], "todo_keywords": ["TODO", "NEXT", "|", "DONE", "Réunions"]})
    rows = {f["id"]: f for f in _run(tools["org_files"], {})["files"]}
    assert rows["work/travail.org"]["todo_keywords"] == ["TODO", "NEXT", "|", "DONE", "Réunions"]
    assert [r["heading"] for r in _run(tools["org_search"], {"todo": "done"})["results"]] == [
        "", "Écrire le compte rendu"]  # "Réunions" is now a done keyword with an empty title


@pytest.mark.parametrize("args, message", [
    ({}, "give query or at least one filter"),
    ({"query": " "}, "query must be"),
    ({"query": "x", "limit": 0}, "limit must be"),
    ({"query": "x", "tags": "work"}, "tags must be a list"),
    ({"query": "x", "priority": "AB"}, "priority must be a single"),
    ({"query": "x", "headings_only": "yes"}, "headings_only must be"),
    ({"query": "x", "file": "nope"}, "no file 'nope'"),
])
def test_search_errors_are_reported_not_raised(tools, args, message):
    assert message in _run(tools["org_search"], args)["error"]


@pytest.mark.parametrize("args, message", [
    ({"days": 0}, "days must be"),
    ({"days": 400}, "days must be"),
    ({"start": "2024-3-1"}, "YYYY-MM-DD"),
    ({"start": "2024-02-30"}, "real date"),
    ({"file": "nope"}, "no file 'nope'"),
])
def test_agenda_errors_are_reported_not_raised(tools, args, message):
    assert message in _run(tools["org_agenda"], args)["error"]


@pytest.mark.parametrize("args, message", [
    ({}, "file is required"),
    ({"file": "nope"}, "no file 'nope'"),
    ({"file": "FILE", "id": "abc"}, "not a heading id"),
    ({"file": "FILE", "id": "3-00000000"}, "no longer in the file"),
    ({"file": "FILE", "offset": -1}, "offset must be"),
    ({"file": "FILE", "offset": 10**7}, "past the end"),
])
def test_read_errors_are_reported_not_raised(tools, org_dir, args, message):
    if args.get("file") == "FILE":
        args = dict(args, file=f"{org_dir.name}/gtd.org")
    assert message in _run(tools["org_read"], args)["error"]


@pytest.mark.parametrize("settings, message", [
    ({"paths": [1]}, "settings.paths must be"),
    ({"paths": ["/x"], "max_chars": 5}, "settings.max_chars must be"),
    ({"paths": ["/x"], "todo_keywords": [1]}, "settings.todo_keywords must be"),
    ({"paths": ["/x"], "todo_keywords": ["|"]}, "settings.todo_keywords must be"),
])
def test_invalid_settings_are_reported(plugin, settings, message):
    assert message in _run(_tools(plugin, settings)["org_files"], {})["error"]


def test_a_file_too_large_is_reported_and_the_rest_still_work(plugin, orgfiles, org_dir, monkeypatch):
    monkeypatch.setattr(orgfiles, "MAX_FILE_BYTES", 1000)
    tools = _tools(plugin, {"paths": [str(org_dir / "gtd.org"), str(org_dir / "work")]})
    listed = _run(tools["org_files"], {})
    assert [f["id"] for f in listed["files"]] == ["work/travail.org"]
    assert "gtd.org: larger than" in listed["problems"][0]


def _snapshot(folder):
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(Path(folder).rglob("*")) if p.is_file() and not p.is_symlink()}


def test_nothing_is_written(tools, org_dir, on):
    before = _snapshot(org_dir)
    names = sorted(str(p) for p in org_dir.rglob("*"))
    _run(tools["org_files"], {})
    for hit in _run(tools["org_search"], {"todo": "any", "limit": 100})["results"]:
        assert "error" not in _run(tools["org_read"], {"file": hit["file"], "id": hit["id"]})
    _run(tools["org_agenda"], {"start": "2024-01-01", "days": 366})
    assert sorted(str(p) for p in org_dir.rglob("*")) == names
    assert _snapshot(org_dir) == before


def test_each_profile_sees_only_its_own_paths(plugin, org_dir):
    first = _tools(plugin, {"paths": [str(org_dir / "gtd.org")]})
    second = _tools(plugin, {"paths": [str(org_dir / "work")]})
    assert [f["id"] for f in _run(first["org_files"], {})["files"]] == ["gtd.org"]
    assert [f["id"] for f in _run(second["org_files"], {})["files"]] == ["work/travail.org"]
    assert [f["id"] for f in _run(first["org_files"], {})["files"]] == ["gtd.org"]


def test_nothing_goes_over_the_network(tools, monkeypatch, on):
    def refuse(*args, **kwargs):
        raise AssertionError("the plugin opened a network socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    assert _run(tools["org_files"], {})["files"]
    hit = _run(tools["org_search"], {"query": "passport"})["results"][0]
    assert _run(tools["org_read"], {"file": hit["file"], "id": hit["id"]})["text"]
    assert _run(tools["org_agenda"], {"start": "2024-03-11"})["entries"]


@pytest.mark.skipif(not os.environ.get("ORG_FILES_REAL"), reason="set ORG_FILES_REAL to real Org files or folders")
def test_real_world_org_files(plugin, orgfiles):
    """Every heading of every real file reads by its id, searching for its own words finds it, a
    year of agenda builds, and no file changes."""
    paths = [p for p in os.environ["ORG_FILES_REAL"].split(os.pathsep) if p]
    tools = _tools(plugin, {"paths": paths})
    listed = _run(tools["org_files"], {})
    assert listed["files"], listed
    before = {p: _snapshot(p) if Path(p).is_dir() else _snapshot(Path(p).parent) for p in paths}
    found, _ = orgfiles.discover([Path(p) for p in paths])
    report = {"files": len(listed["files"]), "headings": 0, "read": 0, "searched": 0, "found": 0,
              "agenda_entries": 0, "problems": listed.get("problems", [])}
    for row in listed["files"]:
        parsed = orgfiles.parse(row["id"], found[row["id"]])
        for h in parsed.headings:
            report["headings"] += 1
            entry = _run(tools["org_read"], {"file": row["id"], "id": h.id})
            assert "error" not in entry, (row["id"], h.line, entry)
            assert entry["text"].splitlines()[0] == h.raw
            report["read"] += 1
            words = [w for w in h.title.replace('"', " ").split() if len(w) > 3][:3]
            if words and report["searched"] < 400:
                report["searched"] += 1
                hits = _run(tools["org_search"], {"query": " ".join(words), "file": row["id"],
                                                  "headings_only": True, "limit": 100})
                report["found"] += any(r["id"] == h.id for r in hits["results"]) or hits["matches"] > 100
    year = _run(tools["org_agenda"], {"start": "2000-01-01", "days": 366})
    assert "error" not in year
    for start in ("2017-01-01", "2022-01-01", "2024-01-01"):
        report["agenda_entries"] += len(_run(tools["org_agenda"], {"start": start, "days": 366})["entries"])
    print(json.dumps(report, indent=1))
    assert report["found"] == report["searched"], report
    assert {p: _snapshot(p) if Path(p).is_dir() else _snapshot(Path(p).parent) for p in paths} == before


@pytest.mark.skipif(not os.environ.get("ORG_MODE_CHECKOUT"), reason="set ORG_MODE_CHECKOUT to a clone of Org mode")
def test_matches_orgs_own_agenda_tests(plugin, on, tmp_path):
    """The cases of Org's testing/lisp/test-org-agenda.el that use its example files, with the
    entries Org's assertions expect (read in place: Org's files are GPL, so none is copied here)."""
    examples = Path(os.environ["ORG_MODE_CHECKOUT"]) / "testing" / "examples"
    on("2026-01-01")  # Org runs these with the real today, outside each day it looks at
    one = _tools(plugin, {"paths": [str(examples / "agenda-file.org")]})
    # test-org-agenda/scheduled-non-todo: one "Scheduled: test agenda" line.
    assert _agenda(one, start="2017-07-19", days=1) == [("2017-07-19", "scheduled", "test agenda", None)]
    # test-org-agenda/non-scheduled-re-matches: SCHEDULED in src/example blocks and ": " lines is not an entry.
    assert _agenda(one, start="2022-01-03", days=1) == []
    # test-org-agenda/property-timestamp: a timestamp in a property drawer is an entry. (Its second
    # case, a diary sexp in a property, is not supported here.)
    assert _agenda(one, start="2022-03-22", days=1) == [("2022-03-22", "timestamp", "test timestamp inside properties", None)]
    # test-org-agenda/time-grid: the four timed scheduled entries of agenda-file2.org.
    two = _tools(plugin, {"paths": [str(examples / "agenda-file2.org")]})
    on("2024-01-17")
    timed = [(e.get("time"), e.get("end_time"), e["heading"])
             for e in _run(two["org_agenda"], {"start": "2024-01-17", "days": 1})["entries"] if e["kind"] == "scheduled"]
    assert timed == [("09:30", "10:00", "one"), ("10:00", "12:30", "two"), ("13:00", "15:00", "three"), ("19:00", None, "four")]
    # test-org-agenda/skip-scheduled-repeats-after-deadline, default setting (repeats still shown).
    (tmp_path / "repeat.org").write_text(
        "\n* TODO Do me every day until Jan, 5th (inclusive)\nSCHEDULED: <2024-01-03 Wed +1d> DEADLINE: <2024-01-05 Fri>\n")
    three = _tools(plugin, {"paths": [str(tmp_path / "repeat.org")]})
    on("2024-01-01")
    week = [(d, kind) for d, kind, _h, _n in _agenda(three, start="2024-01-01", days=7)]
    assert week == [("2024-01-01", "deadline"), ("2024-01-03", "scheduled"), ("2024-01-04", "scheduled"),
                    ("2024-01-05", "scheduled"), ("2024-01-05", "deadline"), ("2024-01-06", "scheduled"),
                    ("2024-01-07", "scheduled")]
    assert _agenda(three, start="2024-01-01", days=1)[0][3] == "deadline in 4 days"  # Org: "In   4 d."
