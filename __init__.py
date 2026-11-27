"""Org files for Hermes: search, read and see the agenda of the user's Org mode files.

Configure ``plugins.entries.org-files.settings.paths`` with ``.org`` files or folders holding them
(see README.md). The plugin registers four fixed tools, ``org_files``, ``org_search``,
``org_agenda`` and ``org_read``. They are offered to the model only while at least one path is
configured. Files are read in place with the standard library; nothing is written and nothing goes
over the network.
"""
from __future__ import annotations

import json
import logging

from . import orgfiles, schemas

logger = logging.getLogger(__name__)

TOOLSET = "org_files"


def _json(payload) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _error(message: str) -> str:
    return _json({"error": message})


def _optional_text(args: dict, key: str, hint: str):
    value = args.get(key)
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, _error(f"{key} must be {hint}")
    return value.strip(), None


def _int(args: dict, key: str, default: int, low: int, high: int):
    value = args.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        return None, _error(f"{key} must be an integer from {low} to {high}")
    return value, None


def register(ctx):
    def settings():
        paths = orgfiles.configured_paths(ctx.get_config("paths", default=[]))
        if not paths:
            raise orgfiles.SettingsError("no Org file paths are configured (plugins.entries.org-files.settings.paths)")
        keywords = orgfiles.todo_keywords(ctx.get_config("todo_keywords", default=None))
        return paths, keywords, orgfiles.max_chars(ctx.get_config("max_chars", default=None))

    def files():
        paths, keywords, limit_chars = settings()
        found, problems = orgfiles.discover(paths)
        return found, problems, keywords, limit_chars

    def run(name, work):
        try:
            return _json(work())
        except (orgfiles.SettingsError, orgfiles.LookupFailed) as exc:
            return _error(str(exc))
        except Exception as exc:
            logger.warning("%s failed: %s", name, exc)
            return _error(f"{name} failed: {exc}")

    def list_files(args: dict, **kwargs) -> str:
        def work():
            found, problems, keywords, _ = files()
            return orgfiles.list_files(found, problems, keywords)
        return run("org_files", work)

    def search(args: dict, **kwargs) -> str:
        values = {}
        for key, hint in (("query", "words to look for"), ("todo", "a TODO keyword or open, done, any"),
                          ("priority", "a priority letter such as A"), ("file", "a file id from org_files")):
            values[key], problem = _optional_text(args, key, hint)
            if problem:
                return problem
        if values["priority"] is not None and len(values["priority"]) != 1:
            return _error("priority must be a single letter or digit, such as A")
        tags = args.get("tags")
        if tags is not None and (not isinstance(tags, list) or not all(isinstance(t, str) and t.strip() for t in tags)):
            return _error("tags must be a list of tag names")
        tags = [t.strip().strip(":") for t in tags or []]
        headings_only = args.get("headings_only", False)
        if not isinstance(headings_only, bool):
            return _error("headings_only must be true or false")
        if not any(values.values()) and not tags:
            return _error("give query or at least one filter (todo, tags, priority, file)")
        limit, problem = _int(args, "limit", 20, 1, 100)
        if problem:
            return problem

        def work():
            found, problems, keywords, _ = files()
            return orgfiles.search(found, problems, keywords, tags=tags, headings_only=headings_only,
                                   limit=limit, **values)
        return run("org_search", work)

    def agenda(args: dict, **kwargs) -> str:
        start, problem = _optional_text(args, "start", "a date written YYYY-MM-DD")
        if problem:
            return problem
        file, problem = _optional_text(args, "file", "a file id from org_files")
        if problem:
            return problem
        days, problem = _int(args, "days", 7, 1, orgfiles.MAX_AGENDA_DAYS)
        if problem:
            return problem

        def work():
            found, problems, keywords, _ = files()
            return orgfiles.agenda(found, problems, keywords, start=start, days=days, file=file)
        return run("org_agenda", work)

    def read(args: dict, **kwargs) -> str:
        file, problem = _optional_text(args, "file", "a file id from org_files")
        if problem or file is None:
            return problem or _error("file is required (a file id from org_files)")
        heading, problem = _optional_text(args, "id", "a heading id from org_search or org_agenda")
        if problem:
            return problem
        offset = args.get("offset")
        if offset is not None and (not isinstance(offset, int) or isinstance(offset, bool) or offset < 0):
            return _error("offset must be a non-negative integer")

        def work():
            found, _problems, keywords, limit_chars = files()
            return orgfiles.read(found, keywords, file, heading, offset, limit_chars)
        return run("org_read", work)

    def available() -> bool:
        try:
            return bool(settings()[0])
        except orgfiles.SettingsError:
            return False

    for name, schema, handler, description in (
        ("org_files", schemas.ORG_FILES, list_files, "List Org files"),
        ("org_search", schemas.ORG_SEARCH, search, "Search Org headings"),
        ("org_agenda", schemas.ORG_AGENDA, agenda, "Org agenda for a span of days"),
        ("org_read", schemas.ORG_READ, read, "Read an Org entry or file"),
    ):
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handler,
                          check_fn=available, description=description)
