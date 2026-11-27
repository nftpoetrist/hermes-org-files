"""Tool schemas the model reads."""

ORG_FILES = {
    "name": "org_files",
    "description": (
        "List the user's Org mode files (.org, as Emacs Org mode writes them) that this plugin can "
        "read: each file's id, #+TITLE, number of headings, number of open TODO items and the TODO "
        "keywords it uses (the ones after | count as done)."
    ),
    "parameters": {"type": "object", "properties": {}},
}

ORG_SEARCH = {
    "name": "org_search",
    "description": (
        'Search the headings of the user\'s Org files. Every word of query (or "quoted phrase") '
        "must appear in the heading or its own text (not its subheadings); case and accents are "
        "ignored. Filters: todo (a keyword such as TODO or NEXT, or open, done, any), tags (all "
        "must be present, inherited and #+FILETAGS included), priority, file. Returns each match's "
        "file, id, heading, outline path, TODO keyword, priority, tags and SCHEDULED/DEADLINE/CLOSED "
        "dates; pass file and id to org_read for the full entry."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": 'Words or "quoted phrases" to look for. Optional when a filter is given.',
            },
            "todo": {
                "type": "string",
                "description": (
                    "A TODO keyword (TODO, NEXT, WAITING, DONE, ...), or open (not done), done, or any (has a keyword)."
                ),
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": 'Tags that must all be present, e.g. ["work"].',
            },
            "priority": {"type": "string", "description": "Priority letter, e.g. A for [#A]."},
            "file": {
                "type": "string",
                "description": "Only this file id from org_files, or every file below a folder id.",
            },
            "headings_only": {
                "type": "boolean",
                "description": "Match the query against headings only, not their text (default false).",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of results (1-100, default 20).",
                "minimum": 1,
                "maximum": 100,
            },
        },
    },
}

ORG_AGENDA = {
    "name": "org_agenda",
    "description": (
        "The user's Org agenda for a span of days, computed the way Emacs's org-agenda-list does with "
        "its default settings: SCHEDULED items on their day (and, when not done and in the past, on "
        "today as overdue), DEADLINEs on their day (and on today when overdue or within their warning "
        "period, 14 days by default), other active timestamps such as appointments, repeaters "
        "(+1w, ++1m, .+1d) and <date>--<date> ranges. Each entry has its date, time, kind "
        "(scheduled, deadline, timestamp), a note (overdue, deadline in N days, repeat, day N of M), "
        "the heading, TODO keyword, tags, category and file and id for org_read."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "start": {"type": "string", "description": "First day, YYYY-MM-DD. Default: today."},
            "days": {
                "type": "integer",
                "description": "Number of days (1-366, default 7).",
                "minimum": 1,
                "maximum": 366,
            },
            "file": {
                "type": "string",
                "description": "Only this file id from org_files, or every file below a folder id.",
            },
        },
    },
}

ORG_READ = {
    "name": "org_read",
    "description": (
        "Read an Org entry (a heading with its text and subheadings) as Org text, or a whole file "
        "when id is omitted. Returns the text, the heading's properties, and its direct subheadings "
        "with their ids. Long text comes back in parts: pass the returned next_offset as offset."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "file": {"type": "string", "description": "File id from org_files, org_search or org_agenda."},
            "id": {
                "type": "string",
                "description": "Heading id from org_search, org_agenda or children. Omit to read the whole file.",
            },
            "offset": {"type": "integer", "description": "Character offset to read from (default 0).", "minimum": 0},
        },
        "required": ["file"],
    },
}
