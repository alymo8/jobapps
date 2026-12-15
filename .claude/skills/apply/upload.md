# Upload a file to an application form

A shared procedure file, not a skill: `/apply` (Phase 1, batch subagent, batch execute) and
`workday.md` follow it for the resume and for a cover letter PDF. Past runs left the upload to the
user when the page's upload area had no file input the tool could reach (a SmartRecruiters
dropzone, 2026-10-04) and when an execute run refilled the form in a new tab without uploading.

## Order

**Upload the resume first, before typing any other field.** Lever, Greenhouse, Workday and
SmartRecruiters parse an uploaded resume and fill name, email, phone and history from it,
overwriting what was typed. Fill the rest of the form after the upload, then re-read every field.

## Steps

1. **The file.** Use the PDF's absolute path (`<repo-root>/postings/<dir>/<file>.pdf`), not a
   relative one. Check it exists and is under 10 MB.
2. **Never click** an "Upload", "Attach", "Choose file", "Browse" or dropzone control, nor a file
   input: that opens the system file picker, which the browser tools can neither see nor close.
3. **Find the file input.** `find` with "file input" or "resume upload", or `read_page` with filter
   `interactive`, and look for an `<input type="file">` near the Resume/CV label. Pick the one for
   the resume: not a profile photo or avatar input (its `accept` lists images), not the cover
   letter's.
4. **Hidden input (dropzones).** If no file input shows up, list them with `javascript_tool`
   (inspection only):

   ```js
   [...document.querySelectorAll('input[type=file]')].map((e, i) => ({i, name: e.name, id: e.id,
     accept: e.accept, hidden: e.offsetParent === null,
     label: (e.closest('label,section,fieldset,div')?.innerText || '').slice(0, 80)}))
   ```

   For the resume input whose `hidden` is true, make it reachable with
   `javascript_tool`: `Object.assign(document.querySelectorAll('input[type=file]')[<i>].style,
   {display: 'block', visibility: 'visible', opacity: 1, width: '200px', height: '30px'})`, then
   `find` "file input" again to get its ref. If the page has no resume file input at all (only an
   image one, or none), go to step 7.
5. **Upload:** `file_upload` with that `ref`, your `tabId` and `paths: [<absolute path>]`.
6. **Verify.** Wait 2–3 seconds, then `get_page_text` and check that the PDF's file name (or the
   page's "uploaded" or parsed-resume state for that field) shows next to the Resume/CV field.
   Then re-read the other fields: a resume parser may have changed some. A rejected path
   (permissions) or a size error: say which, go to step 7.
7. **Failed:** one more try from step 3, after reloading the form page if nothing else is filled
   yet (the resume goes first, so usually nothing is). Still failing: leave the field empty, and write the row as
   `Resume/CV | UPLOAD-FAILED: <what happened> | <pdf path>` in `application.md`. Never report the
   form as ready without saying so: the approval summary, the batch report line and the review
   sheet each show `resume upload: manual (<reason>)` for it.

Record the result in `application.md`'s Resume/CV row: `<file name> (uploaded, shown on form)` or
the `UPLOAD-FAILED` text.
