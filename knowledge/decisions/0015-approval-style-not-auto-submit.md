# ADR 0015: Approval style (each or quick), never auto-submit

- **Status:** accepted
- **Date:** 2026-12-15

Amends [ADR 0013](0013-minimal-onboarding-and-claude-job-scan.md): the onboarding interview has
one more topic (8, not 7).

## Context
The user asked for applications to be submitted autonomously. Two things stand in the way. The
agent that runs these skills submits a form only on the user's explicit OK for that application,
given at the time: a saved setting is a standing instruction, not an OK, so an "auto-submit"
flag would still stop and ask, and the feature would promise what it cannot do. And approval
is not the main cost: past runs show most manual work was CAPTCHAs, accounts and resume uploads.
What the user can get is a faster OK.

## Decision
- No auto-submit mode. The rule "never submit without the user's explicit OK" stays.
- `config.local.json` `approval_style` sets how the OK is asked: `each` (today's full answer
  table per application) or `quick` (one line per application; one reply such as `ok all` or
  `ok 1-8, skip 3` approves the listed applications). `/onboard` asks it; `/apply` and `/batch`
  ask once when it is missing and save it.
- In `quick`, `ASK` answers and messages to existing LinkedIn connections still need the user's
  words; drafted answers and cover letters are listed by path, and `show <n>` prints them. The
  batch `Answer:` line starts empty: a blank is never an OK.

## Consequences
A batch of approved applications costs the user one reply. In `quick` the user approves drafts
they may not have read; the full texts stay in `review.md` and the posting folders, and `each`
is one config change away. CAPTCHAs and email codes still stop a submit.
