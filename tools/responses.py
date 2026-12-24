"""Helper for the responses skill: what came back by email for each submitted application.

Usage: python tools/responses.py <command> ...

The ledger (responses.json at the repo root, gitignored) holds one entry per submitted row of
applications.md, plus the mail events the skill recorded for it. An application's stage and its
open to-dos are never stored: they are computed from its events each time, so correcting an event
corrects everything derived from it. This file never reads mail and never talks to the network:
the skill reads the mailbox and hands the events over as JSON. One mail is one event, known by
its message id when the skill has one (a mail connector gives it) and by thread and minute
otherwise, so the same mail read by either route stays one event. Output is JSON on stdout (`list`
prints Markdown). Errors print {"ok": false, "error": "..."} and exit 1.

Commands (see .claude/skills/responses/SKILL.md):
  plan     sync with applications.md; print the mail window and the applications to look for
  ingest   add mail events from a JSON file; report stage changes and open to-dos
  mark     record something the user said (assessment done, rejected by phone, withdrew, ...)
  assign   move an event recorded without an application to the application it belongs to
  list     Markdown: to-dos first, then applications by stage
  export   the tracker page's data/applications.json

Event kinds. Five set the stage: oa -> oa, interview -> interview, offer -> offer,
rejection -> rejected, withdrawn -> withdrawn (the latest one wins; no such event -> pending).
receipt, update, action and other never change the stage. A stage-setting event and `done` close
the to-dos opened before them (unless the event says keep_open); `done` with `closes` closes one.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KINDS = ("receipt", "update", "oa", "interview", "action", "offer", "rejection", "withdrawn",
         "done", "other")  # fmt: skip
STAGE_OF = {"oa": "oa", "interview": "interview", "offer": "offer", "rejection": "rejected",
            "withdrawn": "withdrawn"}  # fmt: skip
STAGES = ("offer", "interview", "oa", "pending", "rejected", "withdrawn")  # display order
ENDED = {"rejected", "withdrawn"}
LABEL = {"pending": "waiting", "oa": "assessment", "interview": "interview", "offer": "offer",
         "rejected": "rejected", "withdrawn": "withdrawn"}  # fmt: skip
SUBMITTED = {"applied", "outreach-ready", "outreach-sent"}
# These three are also reached by rows that were only messaged, never applied to.
SUBMITTED_IF_NOTED = {"in-conversation", "no-response", "closed"}
STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?$")
ZONED = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:\d{2})$")
POSTING_URL = re.compile(
    r"^(?:- URL:|apply_url:|posting_url:|\*\*Apply URL:\*\*)\s*(https?://\S+)", re.M | re.I
)
SUMMARY_MAX = 300
SWEEP_BATCH = 10
OVERLAP_DAYS = 3
UNTRACKED = "mail:"


class Fail(Exception):
    pass


def norm(text):
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def local_minute(value, zone=None):
    """A time with a zone (2026-03-05T15:12:44Z, as a mail connector gives it) as the wall-clock
    minute in `zone` (this computer's when None); None when `value` is not such a time."""
    found = ZONED.match(value) if isinstance(value, str) else None
    if not found:
        return None
    try:
        moment = datetime.fromisoformat(found[1] + ":00" + ("+00:00" if found[2] == "Z" else found[2]))
    except ValueError:
        return None
    return moment.astimezone(zone).strftime("%Y-%m-%dT%H:%M")


def stamp(value, field, zoned=False):
    """A date (YYYY-MM-DD) or a date and time (YYYY-MM-DDTHH:MM), checked. With `zoned`, a time
    that carries a zone is accepted too and stored as this computer's wall-clock minute."""
    value = (local_minute(value) if zoned else None) or value
    if not isinstance(value, str) or not STAMP.match(value):
        raise Fail(f"{field} must be YYYY-MM-DD or YYYY-MM-DDTHH:MM, got {value!r}")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M" if "T" in value else "%Y-%m-%d")
    except ValueError:
        raise Fail(f"{field} is not a real date: {value!r}") from None
    return value


def end_of(value):
    """Comparable form of a stamp, a bare date counting as the end of that day."""
    return value if "T" in value else value + "T23:59"


# ---- applications.md ----

def split_row(line):
    body = line.strip()
    if not body.startswith("|"):
        return None
    body = body[1:-1] if body.endswith("|") else body[1:]
    cells = [c.strip() for c in re.split(r"(?<!\\)\|", body)]
    if len(cells) < 7 or not re.match(r"^\d{4}-\d{2}-\d{2}$", cells[0]):
        return None
    return cells[:6] + [" | ".join(cells[6:])]


def read_rows(path):
    """applications.md rows by posting dir."""
    rows = {}
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = split_row(line)
        if cells:
            day, company, role, location, pdir, status, notes = cells
            rows[pdir.rstrip("/")] = {"date": day, "company": company, "role": role,
                                      "location": location, "status": status, "notes": notes}  # fmt: skip
    return rows


def is_submitted(row):
    return row["status"] in SUBMITTED or (
        row["status"] in SUBMITTED_IF_NOTED and re.search(r"\bapplied\b", row["notes"])
    )


def row_app(key, row, root):
    applied = re.search(r"\bapplied (\d{4}-\d{2}-\d{2})", row["notes"])
    url = re.search(r"https?://[^\s;,|)]+", row["notes"])
    url = url.group(0) if url else ""
    posting = root / key / "posting.md"
    if not url and posting.exists():
        found = POSTING_URL.search(posting.read_text(encoding="utf-8", errors="replace"))
        url = found.group(1) if found else ""
    return {"company": row["company"], "role": row["role"], "location": row["location"],
            "applied": applied.group(1) if applied else row["date"], "url": url,
            "status": row["status"]}  # fmt: skip


def add_notes(path, changes):
    """Append `response <date>: <stage>` to the Notes cell of each changed row. Status is left alone."""
    if not changes or not path.exists():
        return 0
    lines = path.read_text(encoding="utf-8").split("\n")
    written = 0
    for change in changes:
        if change["to"] == "pending":
            continue
        note = f"response {change['date'][:10]}: {LABEL[change['to']]}"
        for i, line in enumerate(lines):
            cells = split_row(line)
            if not cells or cells[4].rstrip("/") != change["key"] or note in line:
                continue
            body = line.rstrip()
            body = body[:-1].rstrip() if body.endswith("|") else body
            eol = "\r" if line.endswith("\r") else ""
            lines[i] = f"{body}{'; ' if cells[6] else ' '}{note} |{eol}"
            written += 1
            break
    if written:
        path.write_text("\n".join(lines), encoding="utf-8")
    return written


# ---- ledger ----

def load_ledger(path):
    if not path.exists():
        return {"schema_version": 1, "last_scan": None, "mail_since": None, "applications": {}}
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise Fail(f"{path.name} is not valid JSON ({e}); fix or restore it before running") from None
    ledger.setdefault("applications", {})
    ledger.setdefault("last_scan", None)
    ledger.setdefault("mail_since", None)
    return ledger


def save_ledger(path, ledger):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def sync(ledger, rows, root):
    """Add every submitted row; refresh the fields rows are updated in place for."""
    added = []
    apps = ledger["applications"]
    for key, row in rows.items():
        if key in apps:
            apps[key].update(row_app(key, row, root))
        elif is_submitted(row):
            apps[key] = {**row_app(key, row, root), "tracked": True, "events": []}
            added.append(key)
    return added


def order(event):
    return (event["date"][:10], event["date"][11:])


def derive(app, now):
    """Stage and open to-dos, from the events alone. `now` is YYYY-MM-DDTHH:MM."""
    stage, since, receipt, todos, last = "pending", app.get("applied") or "", False, [], None
    for e in sorted(app["events"], key=order):
        kind = e["kind"]
        last = e
        receipt = receipt or kind == "receipt"
        if kind == "done" and e.get("closes"):
            todos = [t for t in todos if t["id"] != e["closes"]]
        elif (kind in STAGE_OF or kind == "done") and not e.get("keep_open"):
            todos = []
        if kind in STAGE_OF:
            stage, since = STAGE_OF[kind], e["date"][:10]
        if e.get("todo"):
            todos.append({"id": e["id"], "text": e["todo"], "kind": kind, "due": e.get("due", ""),
                          "when": e.get("when", ""), "mail": e.get("mail_url", "")})  # fmt: skip
    open_todos = []
    for t in todos:
        if t["when"]:
            if end_of(t["when"]) < now:
                continue  # the meeting has taken place
            t["state"] = "scheduled"
        else:
            t["state"] = "overdue" if t["due"] and end_of(t["due"]) < now else "open"
        open_todos.append(t)
    return {"stage": stage, "since": since, "receipt": receipt, "todos": open_todos, "last": last}


def unclear(app):
    """Mail that could belong to several applications: it waits for the user's word."""
    return not app.get("tracked") and bool(app.get("candidates"))


def all_todos(ledger, now):
    """Open to-dos, soonest first. One with no date ranks as if due in a day: it waits on the user."""
    undated = (datetime.strptime(now, "%Y-%m-%dT%H:%M") + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    out = []
    for key, app in ledger["applications"].items():
        for t in derive(app, now)["todos"]:
            out.append({**t, "key": key, "company": app["company"], "role": app["role"]})
    return sorted(out, key=lambda t: (end_of(t["when"] or t["due"]) if (t["when"] or t["due"]) else undated,
                                      t["company"]))  # fmt: skip


def resolve(ledger, target, company=None, title=None):
    apps = ledger["applications"]
    if target:
        key = target.rstrip("/")
        for k in (key, "postings/" + key):
            if k in apps:
                return k
        company = company or target
    words = norm(company).split()
    if not words:
        raise Fail("name the application: a posting dir, or --company (and --title)")
    hits = []
    for key, app in apps.items():
        have = norm(app["company"]).split()
        if all(w in have for w in words) and all(w in norm(app["role"]).split() for w in norm(title).split()):
            hits.append(key)
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise Fail(f"no application matches {company!r}" + (f" / {title!r}" if title else ""))
    listing = "; ".join(f"{k} ({apps[k]['role']})" for k in hits)
    raise Fail(f"{len(hits)} applications match, name one posting dir: {listing}")


# ---- events ----

def clean_event(raw, ledger, rows, root):
    """Validate one event. Returns (application keys, event, records for applications to create)."""
    if not isinstance(raw, dict):
        raise Fail("an event must be an object")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise Fail(f"kind must be one of {', '.join(KINDS)}; got {kind!r}")
    event = {"date": stamp(raw.get("date"), "date", zoned=True), "kind": kind}
    summary = str(raw.get("summary") or "").strip()
    if not summary:
        raise Fail("summary is required (one line, facts from the mail only)")
    if len(summary) > SUMMARY_MAX:
        raise Fail(f"summary is {len(summary)} characters; keep it to {SUMMARY_MAX} (one line, not the mail's text)")
    event["summary"] = summary
    thread = str(raw.get("thread") or "").strip()
    if not thread:
        raise Fail("thread is required (the mail thread's id, or its link)")
    event["thread"] = thread
    for field in ("message", "from", "subject", "mail_url", "todo", "closes"):
        value = str(raw.get(field) or "").strip()
        if value:
            event[field] = value
    for field in ("due", "when"):
        if raw.get(field):
            event[field] = stamp(raw[field], field)
    if raw.get("keep_open"):
        event["keep_open"] = True
    if ("due" in event or "when" in event) and "todo" not in event:
        raise Fail("due / when need a todo saying what the user has to do")
    if "todo" in event and kind in ("rejection", "withdrawn", "done"):
        raise Fail(f"a {kind} event cannot open a to-do")
    if "closes" in event and kind != "done":
        raise Fail("closes is only for a done event")
    event["source"] = "mail"
    identity = event.get("message") or event["date"]
    event["id"] = hashlib.sha1(f"{thread}|{identity}".encode()).hexdigest()[:12]

    apps, create = ledger["applications"], {}
    dirs = raw.get("dir")
    dirs = [dirs] if isinstance(dirs, str) else (dirs or [])
    keys = []
    for d in dirs:
        key = str(d).strip().rstrip("/")
        key = key if key.startswith("postings/") or key in apps or key in rows else "postings/" + key
        if key not in apps:
            if key not in rows:
                raise Fail(f"unknown application {d!r}: not in applications.md")
            create[key] = {**row_app(key, rows[key], root), "tracked": True, "events": []}
        keys.append(key)
    if not keys:
        company = str(raw.get("company") or "").strip()
        if not company:
            raise Fail("give dir (a posting dir, or several), or company for mail with no application")
        role = str(raw.get("role") or "").strip()
        key = f"{UNTRACKED}{norm(company)}|{norm(role)}"
        if key not in apps:
            create[key] = {"company": company, "role": role, "location": "", "applied": "",
                           "url": "", "tracked": False, "events": []}  # fmt: skip
        candidates = [str(c).strip() for c in raw.get("candidates") or []]
        if candidates:
            create.setdefault(key, {})["candidates"] = candidates
        keys.append(key)
    return keys, event, create


def same_mail(old, new):
    """One mail read twice. Both readings carry its message id, or one of them (the browser's)
    has only the thread and the minute."""
    if old["id"] == new["id"]:
        return True
    if old.get("source") != "mail" or old["thread"] != new["thread"]:
        return False
    if old.get("message") and new.get("message"):
        return old["message"] == new["message"]
    return old["date"] == new["date"]


def upsert(app, event):
    for i, old in enumerate(app["events"]):
        if same_mail(old, event):
            # The first id stays: a `done` event may name it in `closes`.
            event = {**event, "id": old["id"]}
            if old.get("message"):
                event["message"] = old["message"]
            if old == event:
                return "unchanged"
            app["events"][i] = event
            return "updated"
    app["events"].append(event)
    return "added"


def stages(ledger, now):
    return {k: derive(a, now)["stage"] for k, a in ledger["applications"].items()}


def changes_since(before, ledger, now):
    out = []
    for key, app in ledger["applications"].items():
        state = derive(app, now)
        if state["stage"] != before.get(key, "pending"):
            out.append({"key": key, "company": app["company"], "role": app["role"],
                        "from": before.get(key, "pending"), "to": state["stage"],
                        "date": state["since"]})  # fmt: skip
    return out


def report(ledger, before, now, a, **extra):
    changes = changes_since(before, ledger, now)
    notes = 0 if a.no_notes else add_notes(Path(a.applications), changes)
    look = [{"key": k, "company": v["company"], "role": v["role"], "candidates": v["candidates"],
             "events": [e["id"] for e in v["events"]]}
            for k, v in ledger["applications"].items() if unclear(v)]  # fmt: skip
    outside = [{"key": k, "company": v["company"], "role": v["role"]}
               for k, v in ledger["applications"].items() if not v.get("tracked") and not unclear(v)]  # fmt: skip
    return {"ok": True, **extra, "stage_changes": changes, "notes_written": notes,
            "todos": all_todos(ledger, now), "needs_look": look, "outside_tracker": outside}  # fmt: skip


# ---- commands ----

def setup(a):
    apps_path = Path(a.applications)
    rows = read_rows(apps_path)
    ledger = load_ledger(Path(a.ledger))
    added = sync(ledger, rows, apps_path.resolve().parent)
    now = a.now or datetime.now().strftime("%Y-%m-%dT%H:%M")
    stamp(now, "--now")
    return ledger, rows, added, end_of(now)


def cmd_plan(a):
    ledger, _rows, added, now = setup(a)
    save_ledger(Path(a.ledger), ledger)
    apps = ledger["applications"]
    tracked = {k: v for k, v in apps.items() if v.get("tracked")}
    if a.since:
        since = stamp(a.since, "--since")[:10]
    elif ledger["last_scan"]:
        since = (date.fromisoformat(ledger["last_scan"]) - timedelta(days=OVERLAP_DAYS)).isoformat()
    elif tracked:
        first = min(v["applied"] for v in tracked.values() if v["applied"])
        since = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
    else:
        since = None
    listing, companies = [], []
    for key, app in tracked.items():
        state = derive(app, now)
        listing.append({"key": key, "company": app["company"], "role": app["role"],
                        "applied": app["applied"], "stage": state["stage"],
                        "events": len(app["events"])})  # fmt: skip
        if state["stage"] not in ENDED and app["company"] not in companies:
            companies.append(app["company"])
    sweep = [companies[i:i + SWEEP_BATCH] for i in range(0, len(companies), SWEEP_BATCH)]
    known, messages, linked = {}, set(), None
    for app in apps.values():
        for e in app["events"]:
            if e.get("source") != "mail":
                continue
            if e.get("mail_url") and (linked is None or e["date"] > linked["date"]):
                linked = e
            if not since or e["date"][:10] >= since:
                known[e["thread"]] = max(known.get(e["thread"], ""), e["date"])
                if e.get("message"):
                    messages.add(e["message"])
    return {"ok": True, "today": now[:10], "since": since, "last_scan": ledger["last_scan"],
            "new_applications": added, "applications": listing, "sweep": sweep,
            "known_threads": known, "known_messages": sorted(messages),
            "last_mail_url": linked["mail_url"] if linked else ""}  # fmt: skip


def cmd_ingest(a):
    ledger, rows, _added, now = setup(a)
    try:
        data = json.loads(Path(a.events).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise Fail(f"cannot read the events file: {e}") from None
    events = data.get("events") if isinstance(data, dict) else data
    if not isinstance(events, list):
        raise Fail("the events file must hold a JSON list of events")
    root = Path(a.applications).resolve().parent
    staged, problems = [], []
    for i, raw in enumerate(events, 1):
        try:
            staged.append(clean_event(raw, ledger, rows, root))
        except Fail as e:
            problems.append(f"event {i}: {e}")
    window = None
    if a.window:
        window = [stamp(x, "--window")[:10] for x in a.window.split("..")]
        if len(window) != 2 or window[0] > window[1]:
            problems.append("--window must be <from>..<through>")
    if problems:
        raise Fail("nothing was written. " + " | ".join(problems))
    before = stages(ledger, now)
    apps = ledger["applications"]
    counts = {"added": 0, "updated": 0, "unchanged": 0}
    unsubmitted = []
    for keys, event, create in staged:
        for key, record in create.items():
            if key not in apps and key in rows and not is_submitted(rows[key]):
                unsubmitted.append({"key": key, "status": rows[key]["status"]})
            apps.setdefault(key, record).update({k: v for k, v in record.items() if k == "candidates"})  # fmt: skip
        for key in keys:
            counts[upsert(apps[key], dict(event))] += 1
    if window:
        ledger["last_scan"] = window[1]
        ledger["mail_since"] = min(filter(None, [ledger["mail_since"], window[0]]))
    save_ledger(Path(a.ledger), ledger)
    return report(ledger, before, now, a, **counts, unsubmitted_with_mail=unsubmitted,
                  last_scan=ledger["last_scan"])  # fmt: skip


def cmd_mark(a):
    ledger, _rows, _added, now = setup(a)
    key = resolve(ledger, a.target, a.company, a.title)
    if a.kind not in KINDS:
        raise Fail(f"--kind must be one of {', '.join(KINDS)}")
    when = stamp(a.date, "--date") if a.date else now
    summary = (a.summary or "").strip() or {"done": "Done, as told by the user"}.get(a.kind, "")
    if not summary:
        raise Fail("--summary is required for this kind")
    event = {"date": when, "kind": a.kind, "summary": summary[:SUMMARY_MAX], "thread": "user",
             "source": "user"}  # fmt: skip
    if a.todo:
        if a.kind in ("rejection", "withdrawn", "done"):
            raise Fail(f"a {a.kind} event cannot open a to-do")
        event["todo"] = a.todo.strip()
    for field in ("due", "when"):
        if getattr(a, field):
            if not a.todo:
                raise Fail("--due / --when need --todo")
            event[field] = stamp(getattr(a, field), "--" + field)
    if a.closes:
        if a.kind != "done":
            raise Fail("--closes is only for --kind done")
        event["closes"] = a.closes
    event["id"] = hashlib.sha1(f"user|{key}|{when}|{a.kind}|{summary}".encode()).hexdigest()[:12]
    before = stages(ledger, now)
    result = upsert(ledger["applications"][key], event)
    save_ledger(Path(a.ledger), ledger)
    return report(ledger, before, now, a, key=key, event=result)


def cmd_assign(a):
    ledger, rows, _added, now = setup(a)
    apps = ledger["applications"]
    to = a.to.rstrip("/")
    to = to if to in apps or to in rows else "postings/" + to
    if to not in apps:
        if to not in rows:
            raise Fail(f"unknown application {a.to!r}: not in applications.md")
        root = Path(a.applications).resolve().parent
        apps[to] = {**row_app(to, rows[to], root), "tracked": True, "events": []}
    before = stages(ledger, now)
    for key in [k for k, v in apps.items() if not v.get("tracked")]:
        for event in list(apps[key]["events"]):
            if event["id"] == a.event:
                apps[key]["events"].remove(event)
                upsert(apps[to], event)
                if not apps[key]["events"]:
                    del apps[key]
                    before.pop(key, None)
                save_ledger(Path(a.ledger), ledger)
                return report(ledger, before, now, a, moved=a.event, to=to)
    raise Fail(f"no unassigned event has id {a.event!r} (ids are in `list` under Needs a look)")


def cell(text):
    return str(text or "").replace("|", "\\|").replace("\n", " ")


def when_text(t):
    if t["when"]:
        return t["when"].replace("T", " ")
    if t["due"]:
        return ("OVERDUE " if t["state"] == "overdue" else "due ") + t["due"].replace("T", " ")
    return "no deadline"


def cmd_list(a):
    ledger, _rows, _added, now = setup(a)
    apps = ledger["applications"]
    today = date.fromisoformat(now[:10])
    states = {k: derive(v, now) for k, v in apps.items()}
    # Listed: every application with a known role, in applications.md or only seen in mail.
    tracked = [k for k in apps if not unclear(apps[k])]
    count = {s: sum(1 for k in tracked if states[k]["stage"] == s) for s in STAGES}

    def name(k):
        return apps[k]["company"] + ("" if apps[k].get("tracked") else " (not in applications.md)")

    todos = all_todos(ledger, now)
    confirmed = sum(1 for k in tracked if states[k]["stage"] == "pending" and states[k]["receipt"])
    out = [f"Inbox read through {ledger['last_scan'] or 'never'} · {len(tracked)} applications: "
           f"{len(todos)} to do, {count['offer']} offer, {count['interview']} interview, "
           f"{count['oa']} assessment, {count['pending']} waiting ({confirmed} with a receipt), "
           f"{count['rejected']} rejected, {count['withdrawn']} withdrawn", ""]  # fmt: skip

    def table(title, header, rows_):
        if rows_:
            out.extend([f"## {title}", "", "| " + " | ".join(header) + " |",
                        "|" + "---|" * len(header)])  # fmt: skip
            out.extend("| " + " | ".join(cell(c) for c in r) + " |" for r in rows_)
            out.append("")

    if not a.stage:
        table("To do", ["When", "Company", "Role", "What", "Email"],
              [[when_text(t), t["company"], t["role"], t["text"], t["mail"]] for t in todos])  # fmt: skip
        if not todos:
            out.extend(["## To do", "", "Nothing to do right now.", ""])
    if a.todo:
        return "\n".join(out)

    def last_of(k):
        e = states[k]["last"]
        return f"{e['date'][:10]}: {e['summary']}" if e else ""

    wanted = [a.stage] if a.stage else STAGES
    if any(s in wanted for s in ("offer", "interview", "oa")):
        keys = [k for s in ("offer", "interview", "oa") if s in wanted for k in tracked if states[k]["stage"] == s]
        table("In progress", ["Stage", "Since", "Company", "Role", "Latest"],
              [[LABEL[states[k]["stage"]], states[k]["since"], name(k), apps[k]["role"],
                last_of(k)] for k in keys])  # fmt: skip
    if not a.stage:
        rows_ = []
        for k, v in apps.items():
            if unclear(v):
                for e in sorted(v["events"], key=order):
                    rows_.append([e["id"], e["date"][:10], v["company"], v["role"], e["kind"],
                                  e["summary"], ", ".join(v.get("candidates", []))])  # fmt: skip
        table("Needs a look (mail that could belong to several applications)",
              ["Event id", "Date", "Company", "Role", "Kind", "What", "Could be"], rows_)  # fmt: skip
    for s, title in (("rejected", "Rejected"), ("withdrawn", "Withdrawn")):
        if s in wanted:
            keys = sorted((k for k in tracked if states[k]["stage"] == s),
                          key=lambda k: states[k]["since"], reverse=True)  # fmt: skip
            table(title, ["Date", "Company", "Role", "Applied"],
                  [[states[k]["since"], name(k), apps[k]["role"], apps[k]["applied"]] for k in keys])  # fmt: skip
    if "pending" in wanted:
        keys = sorted((k for k in tracked if states[k]["stage"] == "pending"), key=lambda k: apps[k]["applied"])
        table("Waiting", ["Applied", "Days", "Company", "Role", "Receipt"],
              [[apps[k]["applied"], (today - date.fromisoformat(apps[k]["applied"])).days if apps[k]["applied"] else "",
                name(k), apps[k]["role"], "yes" if states[k]["receipt"] else "no"] for k in keys])  # fmt: skip
    return "\n".join(out)


def sender_name(value):
    """The display name only: addresses stay in the local ledger, off the published page."""
    name = re.sub(r"<[^>]*>", "", value or "").strip().strip('"')
    return "" if "@" in name else name


def cmd_export(a):
    ledger, _rows, _added, now = setup(a)
    apps = []
    for key, app in ledger["applications"].items():
        state = derive(app, now)
        if not app.get("tracked") and not app["events"]:
            continue
        apps.append({
            "key": key, "company": app["company"], "role": app["role"],
            "location": app.get("location", ""), "applied": app.get("applied", ""),
            "url": app.get("url", ""), "tracked": bool(app.get("tracked")),
            "needs_look": unclear(app),
            "stage": state["stage"], "since": state["since"], "receipt": state["receipt"],
            "todos": [{k: t[k] for k in ("text", "kind", "due", "when", "mail")} for t in state["todos"]],
            "events": [{"date": e["date"], "kind": e["kind"], "summary": e["summary"],
                        "from": sender_name(e.get("from")), "mail": e.get("mail_url", "")}
                       for e in sorted(app["events"], key=order, reverse=True)],
        })  # fmt: skip
    data = {"schema_version": 1, "generated_at": now, "last_scan": ledger["last_scan"],
            "mail_since": ledger["mail_since"], "applications": apps}  # fmt: skip
    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return {"ok": True, "out": str(out), "applications": len(apps),
                "todos": sum(len(x["todos"]) for x in apps)}  # fmt: skip
    return data


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--ledger", default=str(ROOT / "responses.json"))
    common.add_argument("--applications", default=str(ROOT / "applications.md"))
    common.add_argument("--now", help="YYYY-MM-DD[THH:MM], instead of the clock (tests)")
    common.add_argument("--no-notes", action="store_true", help="leave applications.md untouched")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("plan", parents=[common])
    s.add_argument("--since", help="read mail from this date instead of the computed window")
    s = sub.add_parser("ingest", parents=[common])
    s.add_argument("events", help="JSON file: a list of events")
    s.add_argument("--window", help="<from>..<through>: the dates the scan covered in full")
    s = sub.add_parser("mark", parents=[common])
    s.add_argument("target", nargs="?", help="posting dir, or a company name")
    s.add_argument("--company")
    s.add_argument("--title")
    s.add_argument("--kind", required=True)
    s.add_argument("--summary")
    s.add_argument("--todo")
    s.add_argument("--due")
    s.add_argument("--when")
    s.add_argument("--date")
    s.add_argument("--closes")
    s = sub.add_parser("assign", parents=[common])
    s.add_argument("event")
    s.add_argument("to")
    s = sub.add_parser("list", parents=[common])
    s.add_argument("--stage", choices=STAGES)
    s.add_argument("--todo", action="store_true", help="only the to-dos")
    s = sub.add_parser("export", parents=[common])
    s.add_argument("--out")
    a = p.parse_args(argv)
    try:
        result = {"plan": cmd_plan, "ingest": cmd_ingest, "mark": cmd_mark, "assign": cmd_assign,
                  "list": cmd_list, "export": cmd_export}[a.cmd](a)  # fmt: skip
    except Fail as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1
    print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
