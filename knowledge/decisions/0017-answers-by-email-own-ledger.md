# ADR 0017: Answers by email: own ledger, read-only mailbox, tracker page

- **Status:** accepted
- **Date:** 2026-12-23

## Context
The trackers stopped at `applied`. Rejections, online assessments and interview invitations
arrive by email and nothing recorded them, so an assessment deadline could pass unseen.
`applications.md` statuses and the legend line are written by four skills and read by
`tools/read_postings.py` (`--new` and `--for outreach` decide from them), and its last three
statuses describe LinkedIn conversations, not an employer's answer. The mailbox is the user's
private one and often not the browser's first account. Opening a mail in a web client marks it
read, and a link in such mail acts when opened (an assessment link starts its timer). The Gmail
connector reads without a browser, but it never returns mail in Spam, and the links it gives
carry the mailbox address.

## Decision
- A new `/responses` skill records answers in its own ledger, `responses.json` (gitignored),
  through `tools/responses.py`. The ledger stores mail events, one per message (kind, date, a
  one-line summary, a to-do with its deadline or meeting time). A mail is known by its message
  id when the route gives one and by thread and minute otherwise, so one mail read by both
  routes stays one event. An application's stage
  (`pending`, `oa`, `interview`, `offer`, `rejected`, `withdrawn`) and its open to-dos are
  computed from the events each time, never stored, so correcting an event corrects everything
  derived from it.
- `applications.md` keeps its Status column and legend. A stage change only appends
  `response <date>: <stage>` to the row's Notes.
- Mail is read-only, searched with fixed queries. The Gmail connector is the first route, with
  its two read tools only; reading through it leaves unread mail unread. Without it, Gmail in the
  user's Chrome is searched and threads are read through Gmail's print view, which returns the
  text without marking the thread read. The connector reports how many Spam mails match a
  query without returning them: when that count is not zero, those mails are read in Chrome, or
  the user is told to look. No link from a mail is opened or stored. Any other provider stops
  the run.
- A mail is matched to an application by company, then role title or requisition id, never
  guessed: a decision that fits several applications waits under "Needs a look" until the user
  assigns it. A receipt that names no role is attached only when that day's unnamed receipts
  cover that day's applications at the company.
- The ledger is exported to a tracker page, a claude.ai artifact of the user's own
  (`templates/tracker/`, config `tracker`), with the to-dos on top. The export holds no mail
  text, no sender address and no link taken from a mail. Its mail links are built from the
  thread id and the mailbox's account number in the browser, never from the connector's link,
  which holds the address. The page is read-only: a to-do is closed by a later mail or by
  `/responses done`.

## Consequences
The user sees what needs doing and by when, and which applications ended, while the four
status-writing skills stay as they are. The cost is two places to look: a rejected row still
reads `applied` in `applications.md`, so `/followup` and `/outreach` do not know about it (a
`CLAUDE.md` gotcha has Claude check the ledger first). Runs are on demand; with the connector a
run needs no browser, so it could be scheduled on the user's computer, where the ledger is, but
none is set up. On the Chrome route, the Gmail selectors and the print-view URL are not a public
API and can change; the scripts stop rather than fall back to opening threads. Mail links carry
the browser's account number, so they open the right mailbox only in that browser profile, and a
connector-only setup knows that number only after one Chrome run.
