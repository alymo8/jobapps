import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import responses  # noqa: E402

LEGEND = "Status: `resume` → `ready` → `applied`."
APPLICATIONS = f"""# Applications

{LEGEND}

| Date | Company | Role | Location | Posting dir | Status | Notes |
|---|---|---|---|---|---|---|
| 2026-03-02 | Acme | Backend Engineer | Toronto, ON | postings/Acme-1 | applied | https://jobs.example.com/acme/1; applied 2026-03-03 |
| 2026-03-02 | Acme | Frontend Engineer | Remote | postings/Acme-2 | applied | https://jobs.example.com/acme/2; applied 2026-03-03 |
| 2026-03-04 | Borealis Labs | ML Engineer | Vancouver, BC | postings/Borealis-9 | outreach-sent | |
| 2026-03-05 | Cedar | Platform Engineer | Remote | postings/Cedar-4 | ready | form filled 2026-03-05, awaiting OK |
| 2026-03-05 | Dune | Data Engineer | Remote | postings/Dune-7 | in-conversation | messaged only |
| 2026-03-05 | Elm | SRE | Remote | postings/Elm-3 | closed | applied 2026-03-06 |
"""


def event(dir_=None, kind="receipt", date="2026-03-04T09:00", thread="t1", **kw):
    e = {"kind": kind, "date": date, "thread": thread, "summary": kw.pop("summary", f"{kind} mail")}
    if dir_ is not None:
        e["dir"] = dir_
    e.update(kw)
    return e


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.apps = self.dir / "applications.md"
        self.apps.write_text(APPLICATIONS, encoding="utf-8")
        self.ledger = self.dir / "responses.json"
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def run_cmd(self, *args, now="2026-03-10T12:00", code=0):
        out = io.StringIO()
        argv = [args[0], "--ledger", str(self.ledger), "--applications", str(self.apps),
                "--now", now, *args[1:]]  # fmt: skip
        with contextlib.redirect_stdout(out):
            got = responses.main(argv)
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def js(self, *args, **kw):
        return json.loads(self.run_cmd(*args, **kw))

    def ingest(self, events, *extra, **kw):
        self.n += 1
        path = self.dir / f"events-{self.n}.json"
        path.write_text(json.dumps(events), encoding="utf-8")
        return self.js("ingest", str(path), *extra, **kw)

    def stage(self, key):
        data = self.js("export")
        return next(a for a in data["applications"] if a["key"] == key)


class PlanTest(Base):
    def test_only_submitted_rows_are_tracked(self):
        plan = self.js("plan")
        keys = [a["key"] for a in plan["applications"]]
        self.assertEqual(keys, ["postings/Acme-1", "postings/Acme-2", "postings/Borealis-9",
                                "postings/Elm-3"])  # fmt: skip
        self.assertEqual(plan["new_applications"], keys)

    def test_first_window_starts_the_day_before_the_first_application(self):
        plan = self.js("plan")
        self.assertEqual(plan["since"], "2026-03-02")  # applied 2026-03-03, from the Notes cell
        self.assertIsNone(plan["last_scan"])

    def test_later_window_overlaps_the_last_scan(self):
        self.ingest([], "--window", "2026-03-02..2026-03-10")
        plan = self.js("plan")
        self.assertEqual(plan["since"], "2026-03-07")
        self.assertEqual(self.js("plan", "--since", "2026-01-01")["since"], "2026-01-01")

    def test_sweep_skips_companies_whose_applications_all_ended(self):
        self.ingest([event("postings/Elm-3", "rejection")])
        self.assertEqual(self.js("plan")["sweep"], [["Acme", "Borealis Labs"]])

    def test_url_and_applied_date_come_from_the_row(self):
        app = self.stage("postings/Acme-1")
        self.assertEqual(app["url"], "https://jobs.example.com/acme/1")
        self.assertEqual(app["applied"], "2026-03-03")
        self.assertEqual(self.stage("postings/Borealis-9")["applied"], "2026-03-04")

    def test_url_falls_back_to_posting_md(self):
        posting = self.dir / "postings" / "Borealis-9"
        posting.mkdir(parents=True)
        (posting / "posting.md").write_text("# x\n\n- URL: https://jobs.example.com/b/9\n", encoding="utf-8")
        self.assertEqual(self.stage("postings/Borealis-9")["url"], "https://jobs.example.com/b/9")


class StageTest(Base):
    def test_receipt_and_update_leave_the_stage_pending(self):
        self.ingest([event("postings/Acme-1", "receipt"),
                     event("postings/Acme-1", "update", thread="t2")])  # fmt: skip
        app = self.stage("postings/Acme-1")
        self.assertEqual(app["stage"], "pending")
        self.assertTrue(app["receipt"])

    def test_latest_stage_event_wins(self):
        self.ingest([event("postings/Acme-1", "oa", "2026-03-05T10:00", "t2", todo="Take the test",
                           due="2026-03-12"),
                     event("postings/Acme-1", "interview", "2026-03-08T10:00", "t3"),
                     event("postings/Acme-1", "rejection", "2026-03-09T10:00", "t4")])  # fmt: skip
        app = self.stage("postings/Acme-1")
        self.assertEqual((app["stage"], app["since"]), ("rejected", "2026-03-09"))
        self.assertEqual(app["todos"], [])

    def test_ingest_order_does_not_matter(self):
        self.ingest([event("postings/Acme-1", "rejection", "2026-03-09T10:00", "t4")])
        self.ingest([event("postings/Acme-1", "oa", "2026-03-05T10:00", "t2")])
        self.assertEqual(self.stage("postings/Acme-1")["stage"], "rejected")

    def test_stage_changes_are_reported(self):
        got = self.ingest([event("postings/Acme-2", "interview", "2026-03-08T10:00", "t3")])
        self.assertEqual(got["stage_changes"], [
            {"key": "postings/Acme-2", "company": "Acme", "role": "Frontend Engineer",
             "from": "pending", "to": "interview", "date": "2026-03-08"}])  # fmt: skip

    def test_one_event_for_several_applications(self):
        self.ingest([event(["postings/Acme-1", "Acme-2"], "rejection")])
        self.assertEqual(self.stage("postings/Acme-1")["stage"], "rejected")
        self.assertEqual(self.stage("postings/Acme-2")["stage"], "rejected")


class TodoTest(Base):
    def oa(self, **kw):
        return event("postings/Acme-1", "oa", "2026-03-05T10:00", "t2", todo="Take the coding test",
                     due="2026-03-12", mail_url="https://mail.example.com/t2", **kw)  # fmt: skip

    def test_open_todo_with_deadline(self):
        got = self.ingest([self.oa()])
        self.assertEqual(len(got["todos"]), 1)
        todo = got["todos"][0]
        self.assertEqual((todo["state"], todo["due"], todo["company"]), ("open", "2026-03-12", "Acme"))

    def test_deadline_day_itself_is_not_overdue(self):
        self.ingest([self.oa()])
        self.assertIn("due 2026-03-12", self.run_cmd("list", "--todo", now="2026-03-12T22:00"))
        self.assertIn("OVERDUE 2026-03-12", self.run_cmd("list", "--todo", now="2026-03-13T00:05"))

    def test_done_mail_closes_it(self):
        self.ingest([self.oa(), event("postings/Acme-1", "done", "2026-03-06T08:00", "t5")])
        app = self.stage("postings/Acme-1")
        self.assertEqual(app["todos"], [])
        self.assertEqual(app["stage"], "oa")  # done closes the to-do, the stage stays

    def test_action_mail_does_not_close_it(self):
        got = self.ingest([self.oa(), event("postings/Acme-1", "action", "2026-03-06T08:00", "t5",
                                            todo="Send the work permit form")])  # fmt: skip
        self.assertEqual(sorted(t["text"] for t in got["todos"]),
                         ["Send the work permit form", "Take the coding test"])  # fmt: skip

    def test_next_stage_replaces_earlier_todos_unless_kept(self):
        nxt = event("postings/Acme-1", "interview", "2026-03-08T10:00", "t3",
                    todo="Send availability")  # fmt: skip
        self.assertEqual([t["text"] for t in self.ingest([self.oa(), nxt])["todos"]],
                         ["Send availability"])  # fmt: skip
        nxt["keep_open"] = True
        self.assertEqual(len(self.ingest([nxt])["todos"]), 2)

    def test_done_can_close_one_todo(self):
        first = self.ingest([self.oa(), event("postings/Acme-1", "action", "2026-03-06T08:00", "t5",
                                              todo="Send the form")])  # fmt: skip
        form = next(t["id"] for t in first["todos"] if t["text"] == "Send the form")
        got = self.js("mark", "postings/Acme-1", "--kind", "done", "--closes", form)
        self.assertEqual([t["text"] for t in got["todos"]], ["Take the coding test"])

    def test_scheduled_meeting_leaves_the_list_once_past(self):
        self.ingest([event("postings/Acme-1", "interview", "2026-03-08T10:00", "t3",
                           todo="Phone screen", when="2026-03-11T14:00")])  # fmt: skip
        self.assertEqual(self.stage("postings/Acme-1")["todos"][0]["when"], "2026-03-11T14:00")
        self.assertIn("2026-03-11 14:00", self.run_cmd("list", "--todo", now="2026-03-11T13:00"))
        self.assertIn("Nothing to do", self.run_cmd("list", "--todo", now="2026-03-11T15:00"))

    def test_todos_soonest_first_and_undated_ranked_as_due_in_a_day(self):
        got = self.ingest([
            event("postings/Borealis-9", "action", thread="a", todo="No deadline"),
            self.oa(),
            event("postings/Acme-2", "interview", thread="b", todo="Call", when="2026-03-11T09:00"),
        ])  # now is 2026-03-10T12:00
        self.assertEqual([t["text"] for t in got["todos"]], ["Call", "No deadline", "Take the coding test"])

    def test_mark_done_by_company_name(self):
        self.ingest([event("postings/Borealis-9", "oa", todo="Take the test")])
        got = self.js("mark", "borealis", "--kind", "done")
        self.assertEqual(got["todos"], [])
        self.assertEqual(got["key"], "postings/Borealis-9")

    def test_mark_needs_one_application(self):
        out = self.js("mark", "acme", "--kind", "done", code=1)
        self.assertIn("2 applications match", out["error"])
        got = self.js("mark", "--company", "acme", "--title", "frontend", "--kind", "withdrawn",
                      "--summary", "Withdrew, as told by the user")  # fmt: skip
        self.assertEqual(got["stage_changes"][0]["to"], "withdrawn")


class IngestRulesTest(Base):
    def test_same_mail_twice_is_one_event(self):
        self.assertEqual(self.ingest([event("postings/Acme-1")])["added"], 1)
        again = self.ingest([event("postings/Acme-1")])
        self.assertEqual((again["added"], again["unchanged"]), (0, 1))

    def test_same_mail_reclassified_is_updated_in_place(self):
        self.ingest([event("postings/Acme-1", "update")])
        got = self.ingest([event("postings/Acme-1", "rejection")])
        self.assertEqual(got["updated"], 1)
        app = self.stage("postings/Acme-1")
        self.assertEqual((app["stage"], len(app["events"])), ("rejected", 1))

    def test_invalid_event_writes_nothing(self):
        bad = [event("postings/Acme-1", "rejection"), event("postings/Nope-1", thread="t2"),
               event("postings/Acme-2", "maybe", thread="t3"),
               event("postings/Acme-2", date="2026-02-30", thread="t4"),
               event("postings/Acme-2", due="2026-03-12", thread="t5"),
               event("postings/Acme-2", "rejection", todo="Reply", thread="t6"),
               event("postings/Acme-2", summary="x" * 301, thread="t7"),
               event(thread="t8")]  # fmt: skip
        out = self.ingest(bad, code=1)
        for part in ("event 2: unknown application", "event 3: kind must be", "event 4: date is not",
                     "event 5: due / when need a todo", "event 6: a rejection event cannot",
                     "event 7: summary is 301", "event 8: give dir"):  # fmt: skip
            self.assertIn(part, out["error"])
        self.assertNotIn("event 1", out["error"])
        self.assertFalse(self.ledger.exists())

    def test_mail_for_an_unsubmitted_row_is_kept_and_flagged(self):
        got = self.ingest([event("postings/Cedar-4", "interview")])
        self.assertEqual(got["unsubmitted_with_mail"], [{"key": "postings/Cedar-4", "status": "ready"}])
        self.assertEqual(self.stage("postings/Cedar-4")["stage"], "interview")

    def test_window_sets_scan_dates(self):
        self.ingest([], "--window", "2026-03-02..2026-03-10")
        self.ingest([], "--window", "2026-03-07..2026-03-12")
        data = self.js("export")
        self.assertEqual((data["mail_since"], data["last_scan"]), ("2026-03-02", "2026-03-12"))

    def test_without_window_the_last_scan_stays(self):
        self.ingest([], "--window", "2026-03-02..2026-03-10")
        self.assertEqual(self.ingest([event("postings/Acme-1")])["last_scan"], "2026-03-10")


class ConnectorTest(Base):
    """Mail read through a connector: dates carry a zone and every message has an id."""

    def test_zoned_date_becomes_the_local_minute(self):
        east = timezone(timedelta(hours=-5))
        self.assertEqual(responses.local_minute("2026-03-05T15:12:44Z", east), "2026-03-05T10:12")
        self.assertEqual(responses.local_minute("2026-03-05T02:10+01:00", east), "2026-03-04T20:10")
        self.assertIsNone(responses.local_minute("2026-03-05T10:12", east))

    def test_ingest_stores_a_zoned_date_as_local_time(self):
        self.ingest([event("postings/Acme-1", date="2026-03-05T15:12:44Z", message="m1")])
        want = datetime(2026, 3, 5, 15, 12, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%dT%H:%M")
        self.assertEqual(self.stage("postings/Acme-1")["events"][0]["date"], want)

    def test_only_the_mail_date_takes_a_zone(self):
        out = self.ingest([event("postings/Acme-1", "oa", todo="Take it", due="2026-03-12T17:00:00Z")], code=1)
        self.assertIn("due must be", out["error"])

    def test_two_messages_of_one_thread_in_the_same_minute_are_two_events(self):
        got = self.ingest([event("postings/Acme-1", message="m1"), event("postings/Acme-1", message="m2")])
        self.assertEqual(got["added"], 2)
        self.assertEqual(len(self.stage("postings/Acme-1")["events"]), 2)

    def test_same_message_with_a_corrected_date_is_updated_in_place(self):
        self.ingest([event("postings/Acme-1", message="m1")])
        got = self.ingest([event("postings/Acme-1", message="m1", date="2026-03-04T09:05")])
        self.assertEqual((got["added"], got["updated"]), (0, 1))

    def test_mail_recorded_without_its_id_is_recognised_when_the_id_comes(self):
        first = self.ingest([event("postings/Acme-1", "oa", todo="Take the test")])
        todo_id = first["todos"][0]["id"]
        got = self.ingest([event("postings/Acme-1", "oa", todo="Take the test", message="m1")])
        self.assertEqual((got["added"], got["updated"]), (0, 1))
        self.assertEqual([t["id"] for t in got["todos"]], [todo_id])
        self.assertEqual(self.js("plan")["known_messages"], ["m1"])

    def test_mail_recorded_with_its_id_is_recognised_without_it(self):
        self.ingest([event("postings/Acme-1", message="m1")])
        got = self.ingest([event("postings/Acme-1")])
        self.assertEqual((got["added"], got["updated"], got["unchanged"]), (0, 0, 1))
        self.assertEqual(self.js("plan")["known_messages"], ["m1"])

    def test_plan_lists_known_messages_in_the_window_and_the_newest_mail_link(self):
        self.assertEqual(self.js("plan")["last_mail_url"], "")
        self.ingest([event("postings/Acme-1", message="m1", mail_url="https://mail.example.com/u/2/#all/t1"),
                     event("postings/Acme-2", date="2026-03-09T08:00", thread="t2", message="m2"),
                     event("postings/Acme-2", "update", "2026-03-08T08:00", "t3", message="m3",
                           mail_url="https://mail.example.com/u/2/#all/t3")],
                    "--window", "2026-03-02..2026-03-10")  # fmt: skip
        plan = self.js("plan")
        self.assertEqual(plan["known_messages"], ["m2", "m3"])  # m1 is before the window
        self.assertEqual(plan["last_mail_url"], "https://mail.example.com/u/2/#all/t3")


class UnmatchedTest(Base):
    def test_mail_without_application_needs_a_look_then_is_assigned(self):
        got = self.ingest([event(None, "rejection", company="Acme", summary="Not moving forward; no role named",
                                 candidates=["postings/Acme-1", "postings/Acme-2"])])  # fmt: skip
        self.assertEqual(got["stage_changes"][0]["key"], "mail:acme|")
        look = got["needs_look"]
        self.assertEqual(look[0]["candidates"], ["postings/Acme-1", "postings/Acme-2"])
        self.assertTrue(self.stage("mail:acme|")["needs_look"])
        self.assertIn("4 applications", self.run_cmd("list"))
        self.assertEqual(self.stage("postings/Acme-1")["stage"], "pending")
        listing = self.run_cmd("list")
        self.assertIn("Needs a look", listing)
        event_id = json.loads(self.ledger.read_text())["applications"]["mail:acme|"]["events"][0]["id"]
        self.assertIn(event_id, listing)
        moved = self.js("assign", event_id, "Acme-2")
        self.assertEqual(moved["needs_look"], [])
        self.assertEqual(moved["stage_changes"][0]["key"], "postings/Acme-2")
        self.assertEqual(self.stage("postings/Acme-2")["stage"], "rejected")

    def test_untracked_application_shows_on_the_page(self):
        self.ingest([event(None, "oa", company="Fjord", role="Engineer", todo="Take the test")])
        got = self.ingest([event(None, "rejection", "2026-03-09T10:00", "t9", company="Fjord", role="Engineer")])
        self.assertEqual(got["needs_look"], [])
        self.assertEqual(got["outside_tracker"], [{"key": "mail:fjord|engineer", "company": "Fjord", "role": "Engineer"}])
        app = self.stage("mail:fjord|engineer")
        self.assertEqual((app["tracked"], app["needs_look"], app["stage"]), (False, False, "rejected"))
        listing = self.run_cmd("list")
        self.assertIn("| 2026-03-09 | Fjord (not in applications.md) | Engineer |", listing)
        self.assertNotIn("Needs a look", listing)
        self.assertIn("5 applications", listing)

    def test_assign_unknown_event_fails(self):
        self.assertIn("no unassigned event", self.js("assign", "nope", "Acme-1", code=1)["error"])


class NotesTest(Base):
    def row(self, key):
        return next(line for line in self.apps.read_text().splitlines() if key in line)

    def test_stage_change_adds_a_note_and_keeps_the_status(self):
        got = self.ingest([event("postings/Acme-1", "rejection", "2026-03-09T10:00")])
        self.assertEqual(got["notes_written"], 1)
        row = self.row("postings/Acme-1")
        self.assertTrue(row.endswith("applied 2026-03-03; response 2026-03-09: rejected |"), row)
        self.assertIn("| applied |", row)
        self.assertIn(LEGEND, self.apps.read_text())

    def test_empty_notes_cell(self):
        self.ingest([event("postings/Borealis-9", "oa", "2026-03-09T10:00")])
        self.assertTrue(self.row("Borealis-9").endswith("| outreach-sent | response 2026-03-09: assessment |"))

    def test_note_written_once(self):
        self.ingest([event("postings/Acme-1", "rejection", "2026-03-09T10:00")])
        text = self.apps.read_text()
        self.ledger.unlink()
        self.assertEqual(self.ingest([event("postings/Acme-1", "rejection", "2026-03-09T10:00")])["notes_written"], 0)
        self.assertEqual(self.apps.read_text(), text)

    def test_no_notes_flag_and_other_rows_untouched(self):
        before = self.apps.read_text()
        self.ingest([event("postings/Acme-1", "rejection")], "--no-notes")
        self.assertEqual(self.apps.read_text(), before)
        self.ingest([event("postings/Acme-2", "receipt", thread="t2")])
        self.assertEqual(self.apps.read_text(), before)


class OutputTest(Base):
    def test_export_keeps_sender_addresses_off_the_page(self):
        self.ingest([event("postings/Acme-1", **{"from": "Jane Doe <jane@example.com>"}),
                     event("postings/Acme-2", thread="t2", **{"from": "jobs@example.com"})])  # fmt: skip
        text = self.run_cmd("export")
        self.assertNotIn("@", text)
        self.assertEqual(self.stage("postings/Acme-1")["events"][0]["from"], "Jane Doe")

    def test_export_to_file(self):
        out = self.dir / "page" / "data" / "applications.json"
        got = self.js("export", "--out", str(out))
        self.assertEqual(got["applications"], 4)
        self.assertEqual(json.loads(out.read_text())["schema_version"], 1)

    def test_list_sections(self):
        self.ingest([event("postings/Acme-1", "rejection", "2026-03-09T10:00"),
                     event("postings/Acme-2", "interview", "2026-03-08T10:00", "t2", todo="Reply | soon"),
                     event("postings/Borealis-9", "receipt", thread="t3")],
                    "--window", "2026-03-02..2026-03-10")  # fmt: skip
        text = self.run_cmd("list")
        self.assertIn("Inbox read through 2026-03-10 · 4 applications: 1 to do, 0 offer, 1 interview, "
                      "0 assessment, 2 waiting (1 with a receipt), 1 rejected, 0 withdrawn", text)  # fmt: skip
        for title in ("## To do", "## In progress", "## Rejected", "## Waiting"):
            self.assertIn(title, text)
        self.assertIn("Reply \\| soon", text)
        self.assertIn("| 2026-03-04 | 6 | Borealis Labs | ML Engineer | yes |", text)
        only = self.run_cmd("list", "--stage", "rejected")
        self.assertIn("## Rejected", only)
        self.assertNotIn("## Waiting", only)

    def test_broken_ledger_is_reported_not_overwritten(self):
        self.ledger.write_text("{not json", encoding="utf-8")
        self.assertIn("not valid JSON", self.js("plan", code=1)["error"])
        self.assertEqual(self.ledger.read_text(), "{not json")


if __name__ == "__main__":
    unittest.main()
