# Reading job mail for /responses

Read-only, always: nothing here sends, moves, labels, deletes or marks mail. `<since>`, the
company batches, `known_messages`, `known_threads` and `last_mail_url` come from
`python tools/responses.py plan`.

## Which mailbox, which route

The mailbox is the address the applications were sent from: `- Email:` under `## Contact` in
`sources/profile.md` (run `.claude/skills/pull-sources.md` first if the file is missing). It is
often not the user's main address, nor the first account signed in to the browser.

1. **Gmail connector**, when the session has one (tools ending in `Gmail__search_threads` and
   `Gmail__get_thread`) and it is on that mailbox: no browser, and every message comes with its
   id and its full text.
2. **Gmail in Chrome** otherwise, when the user passes `--chrome`, and for mail the connector
   reports in Spam.
3. **Another provider with no connector**: stop and say so. Do not improvise a scan in a web mail
   that marks what it opens as read.

## Queries

Both routes run the same three queries, to the last page. Each starts with

`after:<since> in:anywhere -in:sent -in:drafts -in:chats -subject:("security code" OR "verification code" OR "verify your email" OR "confirm your identity" OR "one-time")`

(`<since>` as `YYYY-MM-DD`; `in:anywhere` adds Trash and, in Chrome, Spam, where invitations
sometimes land). `<systems>` and `<words>` stand for these two lists:

- `<systems>`: `greenhouse.io OR greenhouse-mail.io OR ashbyhq.com OR lever.co OR myworkday.com OR myworkdayjobs.com OR workday.com OR smartrecruiters.com OR icims.com OR jobvite.com OR workablemail.com OR successfactors.com OR taleo.net OR eightfold.ai OR gem.com OR hackerrank.com OR codesignal.com OR codility.com OR karat.io OR coderpad.io OR hirevue.com OR testgorilla.com OR byteboard.dev OR goodtime.io OR modernloop.io OR calendly.com`
- `<words>`: `"your application" OR "application for" OR applying OR candidacy OR candidature OR interview OR entrevue OR assessment OR "coding challenge" OR "take-home" OR "next steps" OR unfortunately OR malheureusement OR "move forward" OR "moving forward" OR "other candidates" OR recruiter OR recruiting`

1. Applicant systems, assessment and scheduling senders: `from:(<systems>)`
2. Words, any other sender: `-from:(<systems>) (<words>)`
3. One per `sweep` batch, for mail from a person at a company that uses none of those words:
   `-from:(<systems>) from:(<company> OR <company> OR …) (role OR position OR opportunity OR application OR hiring OR talent OR schedule OR availability OR poste) -(<words>)`
   Lower-case each name; quote one with a space (`"acme labs"`).

Each query leaves out what the one before it returns, so a mail is listed once. The subject
filter keeps most security codes out of the results; a code that still shows in a snippet is
never written anywhere.

## Gmail connector

Use two of its tools and no other (the rest send, draft, label or trash): `search_threads` and
`get_thread`. In Claude Code they are `mcp__claude_ai_Gmail__search_threads` and
`mcp__claude_ai_Gmail__get_thread`; when they are deferred, load both in one ToolSearch
`select:` call.

1. **Check the mailbox.** `search_threads` with `query: "to:me"`, `pageSize: 10`,
   `view: "THREAD_VIEW_METADATA_ONLY"`. The application address must be among the
   `toRecipients` of the messages returned. It is not, or nothing comes back: the connector is
   on another mailbox. Say so and use Chrome.
2. **Search.** One call per query: `query`, `pageSize: 50`, `view: "THREAD_VIEW_SUMMARY"`; while
   the result has `nextPageToken`, call again with it as `pageToken`. `{}` means no mail. A
   thread gives its `id`, `messageCount` and its newest message: `id`, `date`, `sender` (its
   display name, when the mail has one, is in `addressDisplayNames`), `subject`, `snippet`,
   `labelIds` (`UNREAD`, `TRASH`).
   - The newest message's `id` is in `known_messages`: the thread is recorded, skip it.
   - Otherwise triage it (`SKILL.md` step 2).
3. **Read** with `get_thread`. `messageFormat: "MINIMAL"` gives every message of the thread with
   its `id`, `date`, `sender`, `subject` and `snippet` (about 200 characters: enough to tell
   receipts for several roles apart). `"PLAIN_TEXT"` adds the whole `plaintextBody`, with every
   link address written out, so ask for it only when the snippet does not settle the mail (a
   decision, a request, a date). Neither marks the thread read (checked on an unread thread).
   Record only the messages whose `id` is not in `known_messages`.
4. **Spam.** The connector never returns mail that is in Spam, but it counts it. Three more
   calls, with `pageSize: 1` and `view: "THREAD_VIEW_IDS_ONLY"`:
   `in:spam after:<since> from:(<systems>)`, `in:spam after:<since> (<words>)` and
   `in:spam after:<since> from:(<every sweep company>) (role OR position OR …)` (the words of
   query 3). A result with `omittedContent.omittedReasonCounts` of reason `SPAM` holds that many
   matching mails. None in the three: Spam holds no job mail. Otherwise read those mails with the
   Chrome route (the same three searches, the list script, then triage); with no Chrome, tell
   the user how many mails in Spam look like job mail, and to look there.

For each event (`SKILL.md` step 4):

- `thread`: the thread's `id`; `message`: the message's `id`.
- `date`: the message's `date` as given (`2026-03-05T15:12:44Z`); the tool stores it as local
  time.
- `from`: `<display name> <address>` when `addressDisplayNames` has the sender, else the address.
- `mail_url`: built as in "The mail's link". Never the connector's `viewUrl`: it carries the
  mailbox address, and the link is copied to the tracker page.

## Gmail in Chrome

Load the `claude-in-chrome` skill, then its tools in one ToolSearch call
(`tabs_context_mcp`, `tabs_create_mcp`, `navigate`, `javascript_tool`, `browser_batch`,
`tabs_close_mcp`). Work in one tab of your own and close it at the end.

1. **Find the account.** Open `https://mail.google.com/mail/u/0/#inbox` and read
   `document.title` (`Inbox (n) - <address> - Gmail`); try `u/1`, `u/2`, … until the address is
   the application address. `<N>` is that number. A redirect to `accounts.google.com` means there
   are no more accounts: stop and ask the user to sign in to that mailbox in Chrome. Never type a
   password, and never put the address in a URL.
2. **Search.** Navigate to `https://mail.google.com/mail/u/<N>/#search/<query, URL-encoded>`
   (spaces as `+`), then run the list script. A new search in the same tab is only a hash change,
   so the script's memory of rows already listed carries over and each query returns only new
   threads. 50 rows a page: while `total` shows more than the page holds (`1–50 of 59`,
   `1–50 of many`), open the same URL with `/p2`, `/p3`, … appended.
3. **Read** threads with the read script, up to 8 ids a call.

`javascript_tool` cuts a returned string at about 1,000 characters but returns an array or
object whole: both scripts return arrays.

### List script

```js
await new Promise(r=>setTimeout(r,3500));
const seen=(window.__jobmail=window.__jobmail||new Set()), pad=n=>String(n).padStart(2,'0');
const iso=t=>{const d=new Date(t);return isNaN(d)?t:`${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`};
const secret=/\bcode\b|verif|confirm your|sign.?in|password/i;
const rows=[...document.querySelectorAll('[role=main] tr.zA')].map(tr=>{
  const g=s=>tr.querySelector(s), t=g('[data-legacy-thread-id]'), s=g('.yW span[email]'), d=g('td.xW span[title]'), sub=(g('.bog')||{}).textContent||'';
  return {id:t?t.getAttribute('data-legacy-thread-id'):'', line:[
    tr.classList.contains('zE')?'UNREAD':'read',
    ((g('.yW .bx0')||{}).textContent||'1')+' msg',
    d?iso(d.getAttribute('title')):'',
    s?(s.getAttribute('name')||s.textContent)+' <'+s.getAttribute('email')+'>':'',
    sub,
    secret.test(sub)?'(snippet hidden)':((g('.y2')||{}).textContent||'').replace(/^\s*-\s*/,'').replace(/\s+/g,' ').slice(0,140),
    [...tr.querySelectorAll('.ar .av')].map(x=>x.textContent).join(',')].join(' | ')};
});
const fresh=rows.filter(r=>r.id&&!seen.has(r.id)); fresh.forEach(r=>seen.add(r.id));
({total:(document.querySelector('[role=main] .Dj')||{}).textContent||'', onPage:rows.length, alreadyListed:rows.length-fresh.length, rows:fresh.map(r=>r.id+' | '+r.line)})
```

Each row: `thread id | UNREAD or read | messages in the thread | date | sender | subject |
snippet | labels`. Notes:

- The date is the row's, and for a thread with several messages it is not always the newest
  one: take message dates from the read script.
- Gmail puts mails with the same subject into one thread, so one row can hold several receipts,
  each for another application. **Read every row with more than one message.**
- A thread in `known_threads` with one message is already recorded: skip it. With several
  messages, read it and record only the messages after its known date. (This route has no
  message ids: events carry no `message`.)
- `onPage` is 0 with a non-empty `total`, or every `id` is empty: Gmail's markup changed. Stop
  and tell the user; do not fall back to opening threads.
- A row labelled Spam or Trash is triaged like any other.

### Read script

Set `ids` to the thread ids. It fetches Gmail's print view of each thread, which returns the
text of every message **without marking the thread as read** (checked on an unread thread).
Links are reduced to `[link <host>]`: the host helps tell an assessment platform or a scheduling
page from a company page, and nothing can be followed.

```js
const ids=['<thread id>','<thread id>'];
const out=[];
for(const hex of ids){
  const r=await fetch(location.origin+location.pathname+'?ik='+(window.GLOBALS||[])[9]+'&view=pt&search=all&permthid=thread-f:'+BigInt('0x'+hex),{credentials:'include'});
  const text=(await r.text()).replace(/<(style|script|head)[\s\S]*?<\/\1>/gi,' ')
    .replace(/<a\s[^>]*href="https?:\/\/([^\/"?#]+)[^"]*"[^>]*>/gi,' [link $1] ')
    .replace(/<(br|\/p|\/div|\/tr|\/h\d|\/li|hr)[^>]*>/gi,'\n').replace(/<[^>]+>/g,' ')
    .replace(/&nbsp;/g,' ').replace(/&amp;/g,'&').replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&quot;/g,'"').replace(/&#(\d+);/g,(m,c)=>String.fromCharCode(c))
    .replace(/[ \t]+/g,' ').replace(/\s*\n\s*/g,'\n').trim();
  out.push({thread:hex, status:r.status, lines:text.split('\n').slice(1,60).map(l=>l.slice(0,320))});
}
out
```

`lines` starts with the subject and `N message(s)`; each message then opens with a
`<sender> <date> at <time>` line. In a later message of a thread, text repeated from an earlier
one is replaced by `[Quoted text hidden]`: what is left is what differs (for receipts, the line
naming the role; nothing left means the message says the same as the one before).
`status` other than 200, or no message line: stop and tell the user.

## The mail's link

`https://mail.google.com/mail/u/<N>/#all/<thread id>`, where `<N>` is the mailbox's account
number in the user's browser.

- Chrome route: the number found in step 1.
- Connector route: the number in `last_mail_url` when it has one (an earlier Chrome run
  recorded it). Otherwise leave `u/<N>/` out: `https://mail.google.com/mail/#all/<thread id>`
  opens the browser's first Google account. When the mailbox is another account, one run with
  `--chrome` records its number for the runs after it.

The link opens the thread only in a browser where the mailbox has that number.
