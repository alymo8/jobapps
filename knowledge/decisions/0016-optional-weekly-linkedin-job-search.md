# ADR 0016: Optional LinkedIn Jobs search, asked each week

- **Status:** accepted
- **Date:** 2026-12-15

## Context
Job search read only the open web (`/scan-jobs`, the weekly search). The user wants LinkedIn
Jobs postings too, but optional. LinkedIn's terms forbid automated scraping, and an account
restriction would also cost the outreach flows, so it must stay small and be the user's choice.
The weekly search runs unattended (a cloud routine or a scheduled task) and cannot ask or use
the user's Chrome.

## Decision
- `/scan-jobs` asks each run whether to search LinkedIn Jobs (`--linkedin`, `--no-linkedin`,
  `--linkedin-only` skip the question) and logs the answer in `discovered/linkedin-log.md`.
  `/job-shortlist` asks once a week, after showing the list, when that log has no line for the
  current week; yes runs `/scan-jobs --linkedin-only`.
- The search follows `.claude/skills/scan-jobs/linkedin.md`: the user's signed-in Chrome, one
  tab per [ADR 0007](0007-light-linkedin-runs.md), past-week results, at most 16 page opens, stop
  on any CAPTCHA or warning. It reads only; no Easy Apply, no saving, no messages.
- `normalize_url` in `tools/read_postings.py` folds every LinkedIn job URL form to `linkedin.com/jobs/view/<id>`;
  `tools/discover.py` drops a LinkedIn row when the same company and title is tracked or found
  with another URL. `/batch`'s pre-screen swaps a LinkedIn URL for the company's own posting when
  it finds one; a posting with only Easy Apply is dead-lettered `BLOCKED` `EASY-APPLY` for the
  user to apply by hand with the built resume.

## Consequences
More postings each week at a small account risk the user takes on knowingly. Easy Apply-only
postings get a resume but no automated application. Company-and-title matching can fold two
different LinkedIn jobs with the same title at one company; the company's own posting is kept.
