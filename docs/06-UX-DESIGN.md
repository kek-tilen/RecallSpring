# 06 — UI/UX Specification: Sage Study

## Tone and experience

**English-only interface.** Calm, airy, legible, professional but warm. Learning is the center, not configuration. No overstimulating gamification, gradients, giant cards, or decorative visuals. Light mode first; user chose **Sage Study** over blue and warm-paper alternatives.

## Brand symbol

The RecallSpring symbol (owner's pack, 2026-11-22) lives in `assets/brand/` (favicon.ico/svg, PNGs 16-512,
apple-touch-icon, PWA 192/512, a 1024 master; see its README). The web app uses it for the favicon, the web
manifest and next to the name in the menu, sign-in and welcome pages (`BrandMark`, inline SVG). Light themes show
the brand teal `#087465`; dark themes a lighter teal `#5fc4b4` for contrast (`--brand-mark`). Future Claude and
Codex plugins/extensions take their icons from `assets/brand/`, not new artwork.

**The installed app's icon (2026-11-28, 2026-12-10):** the browser reads it from `/manifest.webmanifest` when
someone installs RecallSpring, before anyone signs in, so it belongs to the server. The API serves the manifest and
`/apple-touch-icon.png` from two settings: `RS_APP_ICON=teal` (the white symbol on the teal tile; self-hosted, the
default) or `light` (the teal symbol on a white tile; the default with `RS_DEPLOYMENT=cloud`, and for Cloud's
closed beta), and `RS_APP_NAME` (default "RecallSpring"; e.g. "RecallSpring Cloud"), so people with both
installed tell them apart. The symbol takes 58 % of the tile, leaving room around it; Android's maskable icons are
full-bleed (teal, or white for `light`) with the symbol at 48 % inside the safe zone. The icons are made from `assets/brand/recallspring-symbol-1024.png` and live
in `apps/web/public/` (`pwa-*`, `pwa-light-*`, `apple-touch-icon*.png`); the static `manifest.webmanifest` there is
the teal one, for the development server. An installed app picks up a new icon only when the browser updates it
(Chrome checks the manifest now and then; reinstalling is immediate).

## Design tokens (starting point; validate contrast)

```css
:root {
  color-scheme: light;
  --bg: #FFFFFF;
  --surface: #EDF7F4;
  --surface-elevated: #F8FBF9;
  --primary: #0F766E;
  --primary-hover: #115E59;
  --ink: #24332F;
  --muted: #52645C;
  --border: #CBDDD6;
  --warning: #A56A3A;
  --danger: #B42318;
  --focus: #0F766E;
  --radius-card: 16px;
  --radius-control: 10px;
  --space: 4px;
}
```

All text/action contrast must meet WCAG 2.2 AA; change tones as needed.

**Themes** (decision 2026-11-21; Settings → Appearance, saved on the device in `rs-theme`, `theme.ts`): **RecallSpring White** (the tokens above, default) and **RecallSpring Dark**, plus popular open-source schemes chosen to differ from each other: **Solarized Light** (warm cream, low glare), **Snow Storm** (Nord's light palette, added 2026-11-22; Nord's Frost blue darkened to #4a6a93 for 4.5:1), **Nord** (cool blue-grey, calm), **Dracula** (vivid purple, high contrast), **Gruvbox Dark** (warm retro) and **OLED Dark** (true black #000000 with RecallSpring's sage accents, added 2026-11-23; surfaces just above black, input borders 3:1), **Blossom** and **Blossom Dark** (a soft pink, added 2026-11-30; berry rose #9c3d68 for actions on the light one, errors stay orange red so they never read as the accent, input borders 3:1). "Match my computer" follows the system with White or Dark. Each theme is only a set of the same tokens under `:root[data-theme=…]`, so every page and every visual follows it. Text, muted text, links, buttons, warnings and errors meet 4.5:1 on their backgrounds in every theme (checked when the palettes were made; original Solarized tones were darkened for this); the progress ramp stays one hue from light to dark; course colours use the light or dark validated set. Scrollbars are thin and take the theme's border tone (page and inner panes such as Chat). The phone's status bar (and, where the phone allows, its navigation bar) takes the colour of the app's own top bar in the chosen theme (`theme-color` = `--surface-elevated`, set with the theme; with "Match my computer" a light and a dark one by `prefers-color-scheme`), so the bars blend in instead of showing the brand teal (2026-11-30). An installed app's navigation bar comes from the manifest, read only when the app is installed or updated, so it cannot follow a later theme change; the manifest's colour is black, which suits every theme (a per-theme manifest kept the theme chosen at install, so it was dropped the same day). The English UI calls a kolokvij a **midterm exam** (2026-11-22; the stored kind stays `kolokvij`). Since 2026-12-04 the assistants' instructions, tool descriptions, setup questions and the calendar export say "midterm" too (they name the stored kind once: kolokvij = a midterm); the Slovenian example prompts and the names learners give their exams stay as written. Use readable system font fallback, 16px base, generous line height, limited measure on reading view. Keyboard focus visible, labels on all controls, reduced-motion support, touch targets >=44 CSS px where practical.

## Navigation hierarchy

**Six areas (2026-11-27)**: `Today` (Home, with the weekly review), `Courses` (each course with its concepts, material and notes), `Review`, `Exams` (academic only), `Results` (simulations and graded answers) and `Focus`; `Chat` is listed when ChatGPT is one of the learner's assistants (chosen, in the mix or connected). History lives in Settings › Data & backups, the Guide behind a help button, Sign out in Settings › Account & system. Pages that moved into an area keep it highlighted (Library, Notes and concepts → Courses; Week → Today; Simulations → Results). Library and Notes live inside each course (`Material & notes`); the Courses page's `⋯` menu still opens all material and all notes across courses.  
**Desktop**: a rail with the RecallSpring symbol and name, an icon (Tabler, MIT) left of every label and the Review count; Settings and Help at the bottom. The active area uses the logo teal on a light sage tint. The rail can be hidden (button next to the logo or `Ctrl+B`, also `Ctrl+\` where the keyboard has it, remembered on the device in `rs-rail`) so the page uses the whole width; a small button at the top left brings it back and takes the keyboard focus.  
**Phones** (≤ 860 px): a top bar with the symbol, Settings and Help (and Chat when it is listed), and an opaque bottom bar `Review · Results · Today · Courses · Focus` with Today as the RecallSpring symbol in the middle (grey when another tab is active). Exams open from the exam card on Today and from a course.  
**Look**: RecallSpring White is the "quiet paper" palette: a cool page tone `#F6F8F9`, white raised surfaces, hairlines instead of shadows; page titles in Newsreader (shipped with the app, OFL). The other themes keep their colours.

### Today (2026-11-27)
The Home page is now **Today**. Under the date, the serif greeting and one sentence (with a quiet `Why?` for the
nearest exam) come two buttons side by side: the next step (`Start reviews`, `Open Chat` or `Open concept`) and
`Go through today's plan in…`. Below them, **Today's plan** lists the first five items as "term · course · kind" with
their minutes; the full plan stays in "Today in detail". The week panel, without a box, shows the next seven days
(today on the sage tint, exams marked in their course's colour; the strip opens the weekly review), reviews due today,
minutes focused this week, and the exams ahead ("target · date", the course below, the status on the right), each
opening its exam. The weekly review is Today's second view (`Today · This week` at the top of `/week`).
On phones Today keeps only the essentials: the greeting, the buttons, today's plan, the week and the exams;
"Today in detail" (full plan, recent activity, upload, what RecallSpring holds) stays on larger screens, except
"Needs attention" when something does.

### Review (2026-11-27)
Review says how many concepts are due ("8 due"; the Review tab and Today show the same number) and groups them per
course: its colour, "2 overdue · 4 today", `Review in…`, and its concepts folded below with `Snooze`. Beside them,
**Next 14 days** shows reviews per day as quiet bars (today highlighted) and lists what comes next. When answering on a
phone, `Unsure` and `I don't know` stay side by side; choosing `I don't know` after writing asks before the text is
dropped. `Review now` (beside `Review in…`, which becomes the secondary button) answers the course's due concepts
here, from memory: one saved question per concept (the least recently answered), `2 of 7` with a thin progress line
and `End review`. Concepts without a saved open question are named at the end with `Review in…`, where the assistant
asks new ones. The end shows **Review done**: what was saved (`Saved`, `Saved · unsure`, `I don't know`) and
"N answers waiting for a grade" with `Grade my answers in…` (the Study in… menu, with one message listing the
answers). The same block shows on Review and on Today while answers wait; until they are graded their next review
date stays open.

### Results (2026-11-27)
Results answers "How did I answer?" in two views (`Simulations · Answers`). **Simulations** lists each simulation once,
with its retakes folded in (course colour, "23 Nov · 2 versions", "check first" for a diagnostic, and the first version's
points as the benchmark). The picked one shows beside the list: its versions side by side per question with their
grades as small chips ("Partial 2"), one line on what the newest version is, `Retake without full points` and
`Open answers` (the newest version). On phones the list opens a simulation directly, each
retake has its own row, and the latest graded answers follow. **Answers** lists every answer (newest change first)
as "concept · first sentence of the feedback" with its grade or "Waiting for a grade";
a row opens the answer and the full explanation of its grade in place. "AI grades are study feedback, not a score."

**Search and filters (2026-11-30)**, so a semester of results stays findable. Each view has a search field and filter
chips; both run on the server and the list comes a page at a time with `Show 10 more` (simulations) or
`Show 20 more` (answers) and a count ("10 of 124", "3 of 3 match"). Simulations are grouped under month headings.
Simulations search the titles and questions of every version (the matching question shows in the row, matches are
marked) and filter by Course, Kind (Simulations / Check first), Score of the first version (under 50 %, 50–79 %,
80 % or more) and When (last 7 days, last 30 days, all time). Answers search the question and the learner's answer
and filter by Course, Grade (also "Fragile or lower") and When. Case and accents do not matter ("resitev" finds
"rešitev"). The Course list has the active courses first and courses of past semesters below. Filters live in the
page address, so Back and a shared link keep them; the search words are after its `#`, which a browser does not send,
so no log keeps them. `Clear` resets them. On a phone the chips stay on one line that
scrolls sideways. Web API: `POST /results/simulations` and `POST /results/answers` (`query`, filters, `offset`,
`limit`; the reply has `items` and `total`).

### Courses and a course (UI direction, 2026-11-27)

**Courses** (`/courses`): the serif heading with `+ New course`; a `⋯` menu holds New university, faculty or semester,
New interest, Move in (import), All material and All notes. Each university, faculty and semester is one quiet line
that opens and closes with its count on the right ("2 courses"), its Add inside, Edit and Archive in a `⋯` menu.
Each course is one row: its colour dot and name, the next exam ("Midterm 1 · in 10 days"; an interest shows its
goal), a thin study bar with "8 concepts", the due count and `Study in…`. `Interests` and `Archived` follow, each
closable; Recently deleted courses stay below.

**A course** (`/courses/:id`): `‹ Courses · University · Semester`, the serif title with its dot, one line ("Midterm
1 in 10 days · 8 concepts · 6 due"), `Study in…` and `Course settings` (name, colour, semester and archive via Edit
course, focus, the practice limit and the explanation pace). Four tabs: **Concepts** (study and knowledge bars, then
the concept table), **Material & notes** (material as rows, e.g. "PDF · 42 pages · 3 concepts" with `Read` once
every concept from the file is studied or `New` before; folders, kind filters, selection, moving, archiving and the
drop zone as in the library; notes as rows "Summary · 23 Nov" with Recently deleted (30 days) folded below),
**Results** (the Results views for this course: Simulations and Answers) and **Exams**. Older links
(`?tab=notes`, `simulations`, `answers`) open the tab that holds them now.

### Exams (2026-11-27)

`Exams` (`/exams`): the serif heading with `+ Add exam` and a `⋯` menu for the calendar download (.ics, all courses or
one semester). A timeline from two weeks back to about five weeks ahead (further when an exam is later, at most 12
weeks): each exam a dot in its course's colour with "name · course" above it, passed and cancelled ones hollow with
"name · passed", today a dashed line. The timeline only shows dates (its accessible name lists them); a date is
changed on the exam itself with `Edit`. Below, **Coming up** (upcoming and failed exams, the selected one outlined,
"Cell Biology · Sun 6 Dec · 10 days" and the time check `On track`, `Tight` or `At risk`) and **Behind you** (passed
and cancelled, folded, "1 passed"). Beside it the selected exam (`?exam=`): course and days left, the serif name,
`Edit` and `Full readiness`, the readiness bar with "2 not studied · 2 weak · 1 studied · 2 getting there · 1 solid",
the time check and **Weakest first**: the weakest graded concepts (with the gap from their last feedback) then the
ones not studied yet, each with where it is in the material and `Study in…`; then "Why this plan · not a prediction
of your grade". Possible duplicates and Recently deleted exams stay on the page.

### Exams that are behind the learner (owner 2026-11-23)

- Marking an exam **Passed** or **Cancelled** when its course is in focus and has no other exam coming up asks: "<course> is in focus until <date>. … End the focus now?" with `Keep until <date>` and `End focus`. Failed does not ask (a retake usually follows). Ending it is the same audited change as `End focus` on the course.
- **Sections open and close** (2026-11-23): on Courses every university, faculty and semester with something in
  it, `Not filed`, `Interests` (when there are some) and `Archived` (when something is in it) has a heading button
  with an arrow (`aria-expanded`) and what it holds on the right ("2 courses", "1 interest", "3 items"); closing a
  university hides everything inside. Closed sections are remembered on the device; Edit, Add inside and Archive stay
  usable while closed (in the section's `⋯` menu, 2026-11-27).
- **Study in…** (ADR-012 §3, 2026-11-23): each active course card has `Study in…`, which always opens a menu (owner
  2026-11-23: a choice every time, never a default launch; the last one used is marked `last used` and focused): the
  learner's connected assistants (else the welcome page's choice or mix, else
  all four) and `Copy the start message only`. Chat opens a new conversation with the course chosen; Claude Desktop and
  Codex open a new chat with "Let's study <course> (course_id …)" in the composer, never sent; Antigravity copies it
  with a note to open the course's study folder. The message is always copied as well, for an existing conversation;
  a short status line says what happened.
- A course card with no exam coming up shows the latest one behind the learner ("1. Kolokvij on 23 Nov · passed · no exam coming up"; failed reads "not passed yet", a date gone without a result "result not recorded") instead of "No exam or midterm set yet".

### Old paper next to its analysis (owner 2026-11-23)

An exam's "Exam style from an old paper" starts with **Old paper**: the linked file (opens in the Library viewer, `Unlink`), or "The old paper was only shared in a chat, so RecallSpring has no copy of it." with `Add old paper` (the course's Materials with the upload set to Past papers and scrolled into view) and, when the course has files, "Analysed from [file] Link" (past papers first). Linking changes only the link, never the analysis.

### Home: calm first (ADR-012, variants A1 + A2, owner 2026-11-23)

Typography first, no streaks or other pressure counters.

- **Top, two columns** (one column below 900 px). Left: the date, a greeting by time of day ("Good evening", or "Good evening, <name>"
  with the name set in Settings → Profile, "What should Home call you?"; none by default; on the day of the nearest
  exam or midterm and the day before, a short encouraging line instead, such as "Good luck today" or "Almost there",
  one per day picked from the date so it stays the same on every refresh, and after 18:00 on the day "Exam day done.
  Rest well"; 2026-11-30), one sentence about
  today (the nearest exam or midterm and about how many minutes are planned), a quiet "Which assistant…" line while
  none is chosen, **one next step** (the first plan item as text, the assistant hint except for reviews, and one
  button: `Start reviews`, `Open Chat` for ChatGPT, else `Open concept`; a quiet `Why?` after it when the item works
  towards an exam, ADR-013 §4) and "Then today" with the next two items. Below it, while today has a plan,
  `Go through today's plan in…` (2026-11-26): the same menu as Study in…, not a primary button, with "Let's
  go through today's plan in RecallSpring: all my courses, and how to split my time today." (no course_id). Chat
  opens a new planning conversation (`/chat/new?message=…`) with the message in the box, never sent; Codex and
  Antigravity say to use the Planning study folder. The assistant then proposes how to split today's minutes
  (blocks in order, about how long, why, short breaks) and the learner decides.
  Right, **This week**: a strip of the next seven days (today marked, a dot on days with an exam or midterm), the
  dates within seven days ("today", "tomorrow", "Mon 30 Nov"), reviews due today, minutes focused this week, and a
  link to the weekly review.
- **Today in detail**, open by default; `Hide` / `Show` is remembered on this device and a hidden section loads
  nothing: today's plan with `Start focus` and a quiet "Why this plan:" line linking each exam it works towards
  (`/exams/:id#why`), next to exams and midterms (status On track / Tight / At risk), then
  Needs attention, recent activity and Add material, and one line with what RecallSpring holds.
- Before the first course: the greeting, the first-course hint, then Today in detail.
Include quota status only when relevant; never interrupt the learner with admin chores.

### Study Workspace

Desktop split view: readable source/notes at left, tutor conversation at right; adjustable sizes and focus mode. In Mode A the right pane is a `Study with Claude` panel (connector status, how to start, questions/attempts/assessments Claude recorded in this session); in Mode B it is the in-app tutor. Mobile: switcher tabs `Source`, `Notes`, `Tutor` and a persistent save indicator. Learner can hide sources during retrieval and reveal them afterward.

Components:
- Note editor with autosave and revision history; copy/quote source anchors.
- **Files in notes** (owner 2026-11-21): `Write` / `Preview` above the text and `Insert file`. The dialog has `From Library` (search by name or folder; the note's course first, other courses marked) and `Upload new` (the usual upload, saved in the Library under the note's course). The link goes in at the cursor: a picture as `![name](source:<id>)` on its own line, any other file as `[name](source:<id>)`. Preview shows pictures (a picture that cannot be loaded becomes a link saying so) and links other files to their Library page; a deleted file shows `name (missing file)`. `Linked files:` under the text lists them. The note list shows file names instead of the raw links.
- **Course → Answers** (owner 2026-11-22): the question opens a row with the learner's exact answer (from memory or
  with notes), the grade that counts with who gave it, confidence and how many passages of the material it rests on,
  the feedback, *What was good*, *What was missing*, *Next step*, earlier grades, and the reminder that AI grades
  are study feedback, not a validated score.
- **Photos of work on paper** (owner 2026-11-22): every answer form (Chat, the RecallSpring answer page) invites,
  optionally, "Solved it on paper? A photo of your work counts as your answer": `Add a photo`, Ctrl+V or drag and
  drop, up to 4, thumbnails with remove and Saving/Saved. Each photo is saved first as an image in the course
  Library, folder `Answer photos` (category notes), then linked to the answer; a photo alone is enough. Course →
  Answers shows them with the answer. In Chat the photos stay visible after saving: the form message ("I saved my
  answer … with a photo of my work") carries them as thumbnails; every thumbnail opens a photo viewer in the page
  (owner 2026-11-22: a new tab only offered a download): large on a dark stage, `Actual size` / `Fit to screen`
  (or click the photo) to read handwriting, previous/next buttons and arrow keys when there are several, Download,
  Close / Escape / a click beside the photo. A picture that cannot be shown becomes a `Download photo N` link. ChatGPT gets each photo once. The Chat message box also takes pasted or dropped images (folder
  `Chat images`; a planning chat asks to choose a course first); ChatGPT sees them with that message. The forms
  that Claude and Codex show inline do not take photos yet: the RecallSpring link (answer page) does.
- **Summary check** (owner 2026-11-22): after a summary is saved, the assistant reads it and says what is correct,
  what is wrong and what is missing compared with the material, with page citations. It is feedback, not a grade,
  and the note is never rewritten.
- **Read again** (2026-11-22): a material list with files that could not be read shows how many and `Read these N files again`; a failed or partly read file has `Read the text again` on its page. It extracts again with the current reader; earlier citations stay.
- **New course** (owner 2026-11-22): Courses → `New course` opens a form with the name (any language, kept as
  typed), the type (university course or personal interest with an optional goal), the semester, an optional colour
  and long-term review; it opens the new course. A taken name shows the server's message. Editing stays in
  `Edit course`.
- **Deleting a course** (owner 2026-11-22): `Delete course…` in the edit dialog. The dialog lists everything that
  goes with it (material, folders, concepts, notes, exams and midterms, simulations, questions, answers with their
  grades, Chat conversations, focus blocks; zero counts left out) and says it can be restored for 30 days under
  Courses → `Recently deleted`. The learner must tick "I understand that everything in this course will be deleted"
  and then type the course name in a text area; `Delete course` stays disabled until the box is ticked and the text
  matches the name exactly (capitals, spaces, accents). The server checks the name again.
- **Deleting a note** (owner 2026-11-21): `Delete note` on the note; a dialog names the note and says it can be restored for 30 days and that linked files stay in the Library; only `Delete note` in the dialog deletes it. Notes → `Recently deleted` lists them with `Restore`.
- Topic context card linking to syllabus, sources and last practiced date.
- Tutor controls: `Explain`, `Give an example`, `Show a visual`, `Quiz me`, `Check my reasoning`, `Next question`.
- Practice limit on the course page: `Automatic (…)` (5 Evaluate, or 6 Create while an exam paper asks for it, with
  the reason below) or a level of the learner's own, 2 Understand to 6 Create; at 6 a note recommends a more capable
  model (2026-11-26).
- Question bar: `Bloom level 3–6`, `Mixed / Progressive`, `Closed notes / Open notes`, optional `Hint`.
- Attempt composer autosaves drafts but **submission is explicit**. Assessment feedback distinguished from model-generated suggestions.
- `Why this question?` link reveals concepts, difficulty rationale and source coverage.

### Reviews

`Today / Upcoming / Overdue` filtered lists, recommended small batches (e.g. 5–10 questions). User sees questions one at a time with a clear progress counter, source-free answering by default, rich feedback only after submission. No flashcard-maintenance dashboard. Allow a one-click `Snooze`, `Mark uncertain`, or `Challenge evaluation`.

### Library

Dropzone with progress, duplicates indicator, type/size constraints, extraction state `Processing`, `Ready`, `Needs attention`, `Failed`. Each parsed page/heading available for citation. Unsupported scanned PDFs clearly flagged; do not invent extracted text.

Implemented (2026-11-21, ADR-008):

- **Two ways to browse.** *By course* groups material automatically: university › semester › course, then kind (Material, Notes, Exercises, Past papers, Photos, Chats). *Folders* shows the learner's own folders inside a course, nested up to five levels. Folders are optional: nothing has to be filed, and material without a folder sits at the course's top level. A breadcrumb, a filter by kind and search work in both views.
- **Folders:** new, rename, move, archive and remove (only when empty; soft delete, audited). Files are moved with a checkbox selection and "Move to…"; the material table header has a select-all checkbox and Photos a `Select all` / `Deselect all` button (owner 2026-11-25). Upload goes into the folder you are in. A dropped or picked **folder** keeps its sub-folders, so does a **.zip** (up to 500 files at a time). Deeper levels are joined into one name ("Week 3 - Lab - Raw"), and anything skipped is listed with the reason.
- **Photos in order** (2026-11-30): a folder's photos are listed by file name, numbers as numbers (`page2` before `page10`), so a scanned old paper reads in order. A photo's page has `‹ Previous` and `Next ›` through the photos of the same folder (no wrapping round), also with ← and → (not in a field, not with Alt); `2 of 12 in <folder>` sits in the card's corner. A click on the photo opens it in the photo viewer, where the arrows go on through the same photos, and closing stays on the last one looked at.
- **Audio** (2026-12-01): a recording (MP3, M4A, WAV, Ogg/Opus, FLAC) is material like any file; the list shows `Audio` and its length. Its page opens with the **player card** in the theme's own gradient (the approved mockup's teal in the default theme, the same deep-accent-light recipe in every other theme; white text keeps at least 4:1): the title and course, then the **waveform as the bar** (press anywhere and drag; a bubble shows the time and chapter; played part white, the rest faint, a warm line where you are; keyboard on the bar: ← → 15 s, Shift+← → a chapter, Page Up/Down a minute, Home/End), the times, and below them one speed button that cycles 1×, 1.25×, 1.5×, 2×, 0.75× (the last choice is the default for the next recording), −15 s, a large play button, +30 s and, when the file has chapters, **Next chapter ›**. On the page Space plays or pauses, ← → skip, Shift+← → change the chapter and S changes the speed (never while typing). The waveform is drawn by the server with ffmpeg when it is installed (the -full image); without it the bar is even and works the same. It picks up where the learner stopped on any device (`Resumed at 12:34 · Start over`). **Chapters** stored in the file (M4A/MP4, ID3 CHAP in MP3, Ogg/FLAC/Matroska) are read by the same ffmpeg step: they are gaps in the waveform, a line above it says `Chapter 2 of 4 · title` and how much of it is left, and a Chapters card lists them with their start, length and how much has been heard (a click plays from there). **Full screen:** the button on the card. On a computer the player sits on the left and the chapters and transcript fill the right side as two tabs (only the one the recording has, without tabs; the transcript tab first, the choice remembered); with neither, the player is alone in the middle. On a phone it is the whole screen with the whole width as the waveform, opened also from the small player; swipe down keeps studying, swipe up or the list button opens the page at the chapters and transcript. Esc or the close button leaves it. **Playing across pages:** one player for the whole app; on every other page a small player (bottom right on a computer, above the bottom bar on a phone) shows the title, time and speed with play/pause, +30 s and close; on a computer the title opens the recording. The phone's lock screen and headphones control it too (Media Session: play, pause, back, forward, seek). **Transcript** lets the learner choose a subtitles or text file of the course; with times, the current line is highlighted and followed (can be turned off), the chapters appear as small headings between the lines, and a time plays from there; without times it is shown as text. Nothing is transcribed by RecallSpring, and the page says that listening does not change grades or review dates. **Chapters, step 3** (2026-12-02): where the file has none, the timed transcript's headings are chapters (a line or cue starting with `# `, or a WebVTT `NOTE Chapter: title`); the Chapters card says where they come from (`yours`, `from the file`, `from the transcript`). An assistant proposes chapters from the timed transcript only when asked (a "Suggest chapters" button when the recording has none); they are previewed on the waveform under a `Suggested` card (by whom, from the transcript) with **Accept**, **Edit** and **Dismiss**, and nothing is saved until the learner accepts. **Edit** (also for the file's or the transcript's chapters) changes titles, removes chapters and adds one where the player is (`+ Chapter at 23:10`); saving makes them the learner's own, and `Use the file's chapters` (with a confirmation) brings the others back, keeping the learner's in the history. **After listening** offers **Check what stuck (3 questions)** for what was heard (from the start to the furthest point reached on any device), this chapter or the whole recording, with the course's concepts whose source is that part of the transcript; it opens the learner's assistant with a start message, like "Let's improve", and the assistant asks three open questions one at a time and grades them as usual (without concepts it proposes them first). Without a transcript the button is disabled: the assistant cannot listen.
- **Pages and Text** (2026-11-30): a file's page shows the file as it looks (**Pages**) or its extracted text (**Text**), as two tabs with counts (`42 slides`, `42 sections`). Pages is open first for PDF, Word, PowerPoint and OpenDocument files; the last choice is remembered in the browser. Plain text, Markdown, web pages and notebooks keep the one Extracted text card.
  - The pages are drawn by the server, so browsers and phones need nothing installed: PDF pages by PDFium, Word, PowerPoint and OpenDocument pages from the PDF LibreOffice makes right after upload (only in the image with LibreOffice, `--full`). Pictures, not an embedded PDF viewer: Chrome on Android does not show a PDF inside a page.
  - PDF, Word and Writer say **Page**, PowerPoint and Impress say **Slide**. Pages load as they come near the screen (WebP at about 1400 px; the large view loads a sharper one); a page not drawn yet says `Slide 5 is being drawn…`.
  - A page bar stays at the top while scrolling: `‹ Previous`, `Slide [3] of 42` (type a number, Enter) and `Next ›`; ← and → move a page when nothing else has the focus. On a phone the bar sits under the top bar with 44 px buttons.
  - Each page has **Text of this slide**, which opens Text at that place; each text section has **See slide 3** back. A click on a page opens it in the photo viewer (Fit to screen / Actual size, ← → through all pages); closing stays on the page last seen.
  - Citations, a concept's sections, chat excerpts and search hits open `/library/<file>?section=<id>`, `?page=N` also works: Pages scrolled to that page with a short outline and `Opened at slide 12. Show from the start`, or Text at the cited section when the file has no pages.
  - Without LibreOffice a Word or PowerPoint file keeps Text, with the Pages tab dimmed and a note that its pages need LibreOffice where RecallSpring runs (the full version, about 1 GB) and that Download original opens it in an app. While LibreOffice works: `Preparing the slides…`; when it fails: `These slides could not be drawn. The text is all here.`
- **Counts include subfolders** (owner 2026-11-23): `All` and each kind count every file under the current place, subfolders included (folders nest at most 5 levels). Without a filter the list shows this level only, with one quiet line when all files are in the folders above; picking a kind (e.g. Past papers) lists matching files from every subfolder with a Folder column.
- **Archived** (`/library/archived`, linked from Library, Courses and the course page): one page for everything archived, grouped as Semesters and other groups, Courses, Folders and Files. Each has a **Restore** button and shows when it was archived. Archived material is hidden from the library and from search (Claude's course outline marks it hidden), but kept and still citable.
- **Move in** (`/library/import`, the Library's "Move in" link) brings over what the learner did in ChatGPT, in three parts:
  1. *Your instructions and memory:* paste custom instructions and saved memories into **Study preferences**. Claude reads them at the start of a session. When an export contains them, they are offered as a suggestion; nothing is saved until the learner presses Save.
  2. *Chats:* upload the data export ZIP. The picker lists the conversations, with search, a project filter and a word-for-word preview. The learner chooses which to save, and into which course and folder (default "Chats from ChatGPT"). Each saved chat becomes searchable, citable material (kind *Chats*).
  3. *Project files:* attachments found in the export are saved alongside the chats (optional), or dropped as files/folders/ZIPs.

  The upload is kept 7 days for picking, then deleted ("Remove upload" deletes it sooner).
- **Chat** (`/chat`, `/chat/:id`, in the main navigation; owner decision 2026-11-21): ChatGPT conversations on their own page.
  - One window-high page (owner request 2026-11-21): a compact header (usage, link to sign-in and privacy) and one panel with the conversation list on the left and the conversation on the right. The list and the thread scroll on their own; the thread keeps a reading width of about 780 px; the composer stays at the bottom. On phones it becomes an ordinary page with the composer sticky at the bottom.
  - Conversations are listed on the left with search and Recently deleted (Restore within 30 days). On phones the list opens with a "Conversations" button.
  - **Full page** (owner request 2026-11-22: chat over the whole page, without the menu or the conversation list beside it): a `Full page` button in the header (remembered per browser) hides the main menu and the list; the header becomes a thin bar with `Conversations` (opens the list as a drawer over the thread; Escape or a click beside it closes it) and `Exit full page`. The thread keeps a reading width of about 900 px. Not offered on phones, where the chat already fills the screen.
  - The composer is one rounded box (owner request 2026-11-21: more modern, after the look of Codex's composer): the chosen material as file chips on top, a text field that grows with the text (up to about 40 % of the window), and one row underneath with a round `+` button for Material (with a count), a `Visuals` switch (a pill, `aria-pressed`), the model as a quiet pill (remembered) and a round Send button with an arrow (a spinner while waiting). A one-line hint under the box: Enter sends, Shift+Enter adds a new line.
  - **As drawn** (UI direction, 2026-11-27): no card around the chat and no visible page heading. The list sits left of a hairline with `New chat` (primary, beside the folder button) and `Ghost chat` (starts a new chat with Ghost on); conversations show their title only (date and replies in their tooltip and for screen readers), the open one on tint; loose conversations come under `Unfiled`. The conversation title is in serif with a `Material: …` chip on the right when material is chosen; your messages are a grey bubble, replies plain text; the composer is a plain white box and asks `Ask about <course>…` when the chat studies a course.
  - **Folders** (ADR-012 §4, 2026-11-23): a folder button next to `New chat` creates a folder; each
    folder row opens and closes (remembered on the device, and the folder of the open conversation is always open),
    with `+` for a subfolder and `⋯` for its settings: name, one of 16 icons (only folders have icons), a colour
    (8 accessible ones, `Default`, or `Custom…`; on dark themes every folder colour is shown lightened by mixing 45%
    white in OKLab, at least 3:1 on every dark surface), a course (a new conversation about it goes there when it is the
    only folder linked to the course), `Inside` (top level or one top-level folder; no deeper) and `Pin to the top`.
    Folders are sorted alphabetically, pinned first; counts include subfolders. Conversations without a folder are
    listed under `No folder`; a search lists matches from every folder with the folder's name. `Move to…` in a
    conversation's title bar files it (no drag and drop). `Delete folder` asks first and says where its
    conversations go (the parent folder or No folder; subfolders to the top level); no conversation is deleted.
  - **Plain and Ghost chats** (ADR-012 §5, owner 2026-11-23): a new conversation's choice offers `Planning (all
    courses)`, `Study: <course>` and `Plain chat (no RecallSpring)`, which hides the RecallSpring switch and is
    marked `Plain chat` in the title bar. The `Ghost` button next to it (a small ghost, no checkbox; owner
    2026-11-23: on hover its eyes look right, up and left in a loop and its hem flutters, none with reduced
    motion; when on, the ghost is filled with ink and its eyes turn light, `aria-pressed`) works with all three: a note says the chat
    lives only in this tab and is not saved, reads but writes nothing, and takes no attachments (the `+` and
    paperclip buttons and pasting images are gone). The thread gets a faint diagonal pattern; the bar shows
    `Keep this chat` (saves it as a normal conversation from then on) and `End` (asks, then discards). Leaving it
    for another conversation or closing the tab asks first. A ghost chat never appears in the list; its token
    usage counts in the totals.
  - **Material** (owner request 2026-11-21): the learner chooses which of their files ChatGPT may use in this conversation (a dialog listing courses and their files, with search, "Choose all" per course, up to 20 files; files without text are shown but cannot be chosen). It says plainly that only matching parts of these files are sent with each message and nothing else from RecallSpring. **Upload files** (a paperclip next to `+`, owner request 2026-11-21) opens the Library's upload box in a dialog: the study conversation's course is used, a planning or new conversation asks for the course; the same types, limits and checks as Library, folders and ZIPs included. Uploaded files are saved in the Library and added to the conversation's material (up to 20); while RecallSpring reads them the chip says "reading…" and a line above the box says ChatGPT can use them in a moment (the conversation is checked every 3 s until then). Photos are kept, but ChatGPT in Chat cannot see pictures yet. Chosen files show as chips above the text field. Under each message, "Sent with N excerpts from …" opens the list of what was sent (S1, S2, … with file and page). In a reply, `[S2]` becomes a small link to that file in the Library and a "sources cited" list follows the reply; a reference that was never sent stays plain text. A visual based on excerpts says "based on S2 from your material · values not checked".
  - Each conversation can be renamed or deleted (deleting is confirmed).
  - Replies are shown with formatting by `components/Markdown.tsx`. It supports paragraphs, headings, lists, quotes, tables, code, bold, italic and http(s) links, and builds React elements only. HTML, scripts or styles in a reply stay visible text and are never run. Formulas in LaTeX (owner 2026-11-22) are drawn
    as MathML by `components/Math.tsx`: `\( … \)` and `$ … $` inside a line, `\[ … \]` and `$$ … $$` on lines of
    their own (also over several lines). It is a small parser written here (no new dependency), again React elements
    only: fractions, roots, sub/superscripts, sums and integrals with limits, `\overline` (Boolean NOT over a whole
    term), accents, `\left…\right`, Greek letters and the usual symbols, `\text`, `\mathbb`, cases, matrices and
    aligned rows. A formula using anything else is shown as its source text, never guessed; prices such as "$5 and
    $10" stay text. Chat tells ChatGPT to write formulas this way; notes' Preview shows them too.
    Question text, expected points and choice options are drawn the same way wherever a question is shown (answer
    pages and Chat forms, simulations, self-assessment, history; ADR-012, `MathText`). A turn's forms in Chat
    always come under all of its text.
  - **Visuals** (owner decision 2026-11-21): a `Visuals` switch in the composer (on by default, remembered on this device) lets ChatGPT add up to two diagrams per reply. They are drawn by `components/Visual.tsx` from data the server checked; only six kinds exist: a top-to-bottom process flow (a loop back is dashed), a concept map (the most linked idea in the middle), a comparison table, a timeline, a line/bar/scatter chart (with its data table) and a slider over one of four built-in formulas (straight line, exponential decay, parabola, unit circle). Each has its title, an `Illustrative example` label when numbers are examples (always for ChatGPT charts), the line "Drawn by RecallSpring from data ChatGPT sent · not checked against your material" and a `Text description` (the alt text, also the SVG's accessible name). A block that fails the checks says "This visual could not be shown: <reason>", keeps the text answer, and shows what was sent as plain text.
  - Under each reply is one quiet line: model and version, time, duration and tokens. Clicking it shows the model chosen, the model that answered, the exact time, input (cached) / output (reasoning) / total tokens, the account and the response ID.
  - A message that got no reply says why. The header shows usage over the last 24 hours and 30 days.
  - **RecallSpring** (plan-without-claude.md Phase 2, 2026-11-21): a `RecallSpring` switch in the composer (a pill next to Visuals, on by default, remembered on this device) lets ChatGPT read the learner's courses, material, notes and plan and save questions and feedback; its tooltip says it cannot delete anything or change settings. For a new conversation, `Study` picks a course (or "Planning (all courses)", see docs/04); the conversation then shows "Studying <course>" under its title. Under the learner's message, `Used RecallSpring: N steps · M saved · K not done` opens the list ("✓ Read the course outline", "+ Saved 1 question", "! Not done: …"; the marks are aria-hidden, the words carry the meaning). Forms ChatGPT asks for appear under its reply in a bordered card: the answer form (question, `Your answer`, `I used my notes or the material`, `Save and send to ChatGPT`, `I don't know`) and the summary form (topics, `Your summary`, `Save and send to ChatGPT`), both with drafts kept in the browser; a simulation shows `Open the simulation`. Saving tells ChatGPT with a `[RecallSpring] I saved my answer …` message. Only the newest turn's forms can be filled in; older ones link to the answer or summary page. While ChatGPT works: "Saved · waiting for ChatGPT (it may read or save in RecallSpring)…".
  - When signed out, conversations stay readable and a `Sign in with ChatGPT` button is shown.
- **First run and Welcome (Phase 3 of docs/plan-without-claude.md):** while an install has no account, the sign-in page is
  *Welcome to RecallSpring*: username, password and repeat (at least 12 characters), time zone (from
  the browser, a list of IANA zones). Only on the computer RecallSpring runs on; elsewhere the page says where to do
  it. Then **/welcome**, redrawn as the UI direction has it (2026-11-27): no rail yet, the mark, *Welcome to
  RecallSpring* in serif and one decision: tiles to tick for Claude Desktop, Codex, Antigravity and ChatGPT. One
  ticked is that assistant, two or more a mix, none is fine ("None yet is fine"). For the apps with a connector one
  row shows one command (`scripts\install-connectors.ps1 -Assistants … -Username …`, Copy command) and folds the
  steps for each; ChatGPT ticked shows Sign in with ChatGPT right there (the choice is saved first and the sign-in
  comes back to /welcome). Continue saves and opens Courses with New course started. Changeable later in
  Settings › Assistants. Home shows a short nudge while none is chosen.
- **First steps (2026-12-10, migration 0074):** /welcome is three steps with a step bar (*1 Your assistant · 2 How it
  works · 3 How you study*), each skippable, shown once to every new account: Home (`/`) sends an account whose
  `onboarded_at` is empty there; links to any other page still open it. **1** the tiles as above; on a server with an
  address (`RS_REMOTE_URL`) the tiles name where each runs (claude.ai, chatgpt.com …) and each ticked assistant gets a
  box with its connector steps (Settings › Assistants' remote steps: the address with Copy, Claude's and ChatGPT's
  sign-in, Codex's sign-in or token, Antigravity's token) instead of the PowerShell command, which folds under
  *RecallSpring runs on this computer?*; on one's own computer the command stays. Each box says *Waiting for … this
  page notices it by itself* and turns to *Connected: … reached RecallSpring at …* as soon as that assistant signs in
  or first uses a token (polling the connector settings every 3 s for 5 minutes, then *Check again*; no model call).
  Next saves the choice, Skip for now does not; neither needs a connection. **2** *How you learn here*: four text
  cards (learn it first, say it in your own words, practise, reviews come by themselves), Back and Next. **3** *How
  do you study now?*: free text into the study preferences assistants already read (`PUT /settings/preferences`,
  4000 characters, kept as a draft in this browser until saved) and *Start a new topic by* learning it first or
  checking what I already know (`learn_first`), with the note that reviews, grading and citing sources stay the same.
  *Add your first course* saves what changed, marks the first steps done (`PUT /settings/profile {onboarded: true}`)
  and opens Courses with New course started; Skip only marks them done. Guide › *Getting started* shows the same four
  cards and *Open the first steps again*. Home shows *Connect your assistant … Connect · Not now* while a chosen
  assistant has never connected (Not now hides it in this browser).
- **Easy start (2026-12-21, X5; replaces the three steps above):** /welcome is **one screen**, *Connect once, then
  study in your chat as usual*: the tiles and connect boxes of step 1 as above, *Skip for now* · **Done**, both
  marking the first run done; both open **Today**, not Courses (opened again later, Done only saves the choice and
  goes back). *How it works* moved to a link on Today and the Guide; *How you study* to Settings › Study, and the
  connector's `get_study_context` carries `ask_how_they_study` until the learner's first answer, so the assistant
  asks once at the first study session. **Today while getting started** (nothing studied yet: no answer, note,
  grade, simulation or fact, and nothing planned) is the greeting and one next-step card, *Getting started · n of
  4* (3 without an assistant): **Connect {assistant}** (on a server its remote steps; on one's own computer a link
  to the welcome's command) → **Plan your semester in {assistant}** (the planning hint and a prompt to copy; *Add a
  course yourself*) or, without an assistant, **Add your first course** → **Add your material to {course}** (the
  upload, formats behind *What can I add?*) → **Start studying {course}**. Account notices, the server message,
  Waiting for your OK and Needs attention (only with something in it) still show; Today in detail, This week and
  the holds line wait. *How it works (1 min)* opens the four cards in a dialog; *Show everything* turns getting
  started off in this browser. On the normal Today, *Needs attention* shows only when it holds something, *Recent
  activity* leaves out *Profile changed*, *Add material* keeps its formats behind *What can I add?*, and without
  material the sentence says the plan starts from it (not *free to explore*).
- **Settings layout** (2026-11-23, redrawn 2026-11-27): five sections, each with a one-line purpose: **Study** (study time and balance, study preferences, explanation pace), **Assistants** (rows: the assistants you use, one row each, the daily request limit), **Data & backups** (Backups, How often, Where backups go, Cloud copy, Encryption, Getting it back, Recently deleted, History, Export, Your cloud folder), **Appearance** (theme) and **Account & system** (profile, sign-in, running in the background; Sign-in is rows since 2026-11-27: Password with when it was changed and Change, which opens the current password and the new one twice in place; Passkeys with how many and when one was last used, Manage or `Add a passkey`, then `Confirm it is you` (password, or `Use a passkey instead`), the browser's own prompt and `Passkey added` with what it is (works at which address, synced or only on this device) and a name; Manage lists each passkey with its address, added, last used, Rename and Remove (asked once more); Sign out. Two-step sign-in (2026-12-18) says off, or what it uses and how many recovery codes are left; Turn on offers the passkey that is already there or an authenticator app, then shows the ten codes once with Copy all, Download and a box to tick before the button works, and ends with what else opens the account; Manage replaces the app, makes new codes and turns it off; what needs attention shows also while the row is closed; the sign-in page then has a second page, `One more step`, with the passkey first. The login page has `Sign in with a passkey` under the password form and offers passkeys in the username field where the browser can; on 127.0.0.1 it links to localhost instead). The serif "Settings" heading and the section list sit on the left (a scrolling row on narrow screens); the chosen section is on tint (`aria-current="page"`) and only that section is shown, so the page stays short. Data & backups is a list of rows: Backups (when the last one ran, where it is kept, Back up now), How often (the schedule and what is kept; Change opens a choice of daily, every 3 days, weekly, every 2 weeks, monthly or every N days, and the time, with how many days of records a failure could lose), Where backups go (the folder, another disk or not, a sync app; Change opens the folder field in place, Check folder lists what it found, Use this folder saves it; a short fold explains synced folders for Google Drive, OneDrive, Dropbox and iCloud Drive), Cloud copy (2026-11-27: off, or Google Drive with when it last copied, how many backups and how much; with encryption off the button is the link `Turn on encryption first`; Connect opens the choice in place (Google Drive; Dropbox and OneDrive since 2026-11-28; A synced folder since 2026-11-28 for iCloud Drive and any other sync app: folders sync apps usually make are offered with Use, any folder can be pasted, Check folder lists what it found (can write, free room on that disk, the sync app recognised, that RecallSpring cannot see when the sync app has uploaded) and Use this folder connects; from the server settings it shows that folder; a server without a Google app ID, Dropbox App key or Microsoft app ID says which setting it needs), then the code to type at google.com/device (OneDrive: microsoft.com/devicelogin, with a note that a school or work account works when its organisation allows it) with Copy code, polling by itself; a school that blocks code sign-in or refuses the app folder is told so plainly with `Get a new code` (Dropbox: `Open Dropbox`, then `Dropbox shows a code. Paste it here:` with Connect, the time it must be pasted by and `Start again` once it expired), then Connected with the folder, the room and the first copy's progress; Manage shows the last copy, the room and the next try, Copy now, and Disconnect with `Keep the files` / `Delete them too` (deleting asks once more); when Google, Dropbox or Microsoft withdrew access it offers `Sign in to Google again` / `Sign in to Dropbox again` / `Sign in to Microsoft again`; OneDrive's Disconnect says RecallSpring only forgets the sign-in and it can also be removed in the Microsoft account; Today shows a failing copy after a day and a withdrawn one at once), Encryption (off, or on since a date with the key id; Turn on opens three steps in place: what it means, the recovery key shown once with Download and Copy and a tick that it is kept elsewhere, then its last 4 characters and what to do with older unencrypted backups, deleting them only after a confirmation; when on, Recovery key opens when the key was made and that the server cannot show it, with Make a new key behind it, which runs the same steps), Getting it back (2026-11-27: Show steps opens in place how many backups there are, the newest and oldest, the `backup-restore` command filled in with Copy, how to switch to the restored database, and notes on the recovery key and on a cloud or older folder; restoring stays a command and never overwrites), Recently deleted (2026-11-27: how many items and when the next one stops being restorable; Open lists courses, exams, notes, focus blocks and chats deleted in the last 30 days in one list, newest first, each with its type as text, its course, when it was deleted, the days left and Restore, which needs no confirmation, says where the item is back and is recorded in History; a deleted course says what it brings back and its own items are not listed apart; a Show filter appears after ten items; the lists in Courses, Exams, Notes, Focus and Chat stay) and History (Open history; the History page has a crumb back to Settings · Data & backups). Export (2026-11-27, everything since 2026-12-20: never, or the last export; Export opens in place Everything, which is chosen, or Choose… with the courses and six parts, Also what waits in Recently deleted (not ticked, with how many items and how much), Where (Download a ZIP / To my cloud folder, only when Your cloud folder has Exports go here too), the size and counts, then Make the export, with Confirm it is you first when that was more than 5 minutes ago, as for Download; while it is made, the progress and Stop; when ready, Download, Make a new one and Delete it now, with `Kept here for 24 hours, then deleted. It is not encrypted`; Today says when it is ready) and Your cloud folder (2026-11-27 as Your Google Drive, renamed with Dropbox 2026-11-28: off, or connected with how many files and the last copy; Connect explains what it does (the folder in each provider; only the files it creates or its own folder; RecallSpring keeps working from its own copy; readable at Google, Dropbox or Microsoft) with `Connect Google Drive`, `Connect Dropbox`, `Connect OneDrive` and `Use a synced folder` (greyed until the first account chose one; then it shows the learner's own subfolder and that the folder syncs to the account of whoever runs RecallSpring, not theirs; the first account has `Choose a synced folder` / `Change the synced folder` with the same check as Cloud copy, a note that learners' copies land in their account, and `Stop offering the synced folder`), then the same sign-in as Cloud copy with the learner's own account; Manage shows the folder, `Copy my material here`, `Copy what is already here` with how many files, the size and the room in Drive (not shown for Dropbox), `Exports go here too`, and Disconnect with `Keep the files in your Google Drive` (or Dropbox) / `Delete everything RecallSpring made there` (deleting asks once more); when Google, Dropbox or Microsoft withdrew access it offers to sign in to that one again; Today shows a failing copy after a day and a withdrawn one at once). Backup details (the numbers, the folder and the same-disk note) is folded under all rows. Old links (`/settings#chatgpt`, `#connector`, `#backups`, `#history`, `#export`, `#drive`, `#profile`, `#service`, `#pace`) open the section that holds the card and scroll to it.
- **Explanation pace** (2026-11-26, migration 0035): Settings → Study has the default for every course (Step
  by step / Balanced / Larger chunks / Auto, with what each means); a course page has `Explanations` with `Default
  (…)` or its own pace. Every pace explains completely; only the size of each part changes. A pace asked for in a
  chat holds for that conversation; Claude and Codex offer once to save it (ChatGPT in Chat points to the course
  page or Settings).
- **A suspended learner** (2026-12-20, migration 0082) sees one page whatever address they open: since when and why
  (the kind and the operator's own words), the date if the account will be deleted, how to disagree, and *Your data*
  with Export and Delete my account. No navigation, no search. The page looks again every minute and opens the app
  when the account is resumed. The operator's *Suspend…*, *Resume…* and *Delete…* are dialogs in Settings → Server →
  Accounts; Delete waits 14 days unless *Now* is chosen with a reason.
- **Settings → Profile:** username, session end and editable time zone. Saving a new time zone reloads every view,
  because "today" depends on it.
- **Settings → Assistants** (2026-11-22, redrawn as rows 2026-11-27): the welcome page's tiles on top (*Assistants
  you use*; ticking saves the choice), then one row per ticked assistant, plus any still connected (`Not in your
  list`): `Connected` / `Not connected` (ChatGPT `Signed in` / `Not signed in`) from RecallSpring's own records, when
  it was last used, and one button that opens in place: `Set up` (the welcome page's steps, and, when the server has
  an address for other computers, *On this computer* / *From another computer*: a token shown once, where the
  assistant keeps it, the address and `Check connection`, which waits for the first request; Claude only with a
  public address, docs/remote-connector.md), `Manage` (its tokens with Revoke, New token, set up again, `Disconnect`
  after a confirmation) or `Sign in` / `Manage` for ChatGPT (the sign-in panel). Unticking a connected assistant asks
  `Keep it connected` / `Also disconnect` / Cancel. Last, `Daily request limit` (percent, requests a day, used today;
  `Change` opens the slider). A line says which name the tips use; every change is recorded in History.
- **Usually studied in** (2026-11-27, optional): with more than one assistant, a course's settings can name the one
  it is usually studied in (`Any` or one of the learner's assistants). Today's next step and the tips name it for that
  course, and its `Study in…` menu lists it first (`· usually`); every connected assistant still works with every
  course.
- **Assistant wording:** pages name the assistant in use (the only connected one; "your assistant" when several are; the welcome choice while none is) where it helps (Home's start and continue hints, Review,
  waiting-for-grade notices, the Guide); otherwise "your assistant". The Guide's setup card follows the choice (Claude
  Projects, Codex study folders, or Chat's planning and course conversations) and shows Claude's + menu shortcuts
  only to Claude users. Chat's Study picker offers **Planning (all courses)** (default) or one course. Factual connector text (Claude Desktop, Codex tokens) stays.
- **Settings → ChatGPT (preview):** the connection only. It holds `Sign in with ChatGPT` per OpenAI's UI guidelines, the privacy notes, the account, plan usage, Open Chat, Sign in again and Sign out (confirmed). It states clearly when sign-in is unavailable (not on 127.0.0.1, or turned off).

### Help (2026-11-27)

The Guide is no longer a tab: it opens from the **?** button next to Settings at the bottom of the rail (in the top bar on a phone) or with the `?` key. Its steps are quiet numbered sections (a tinted number, a serif heading, where it happens as a chip, then the prompts to copy) instead of boxed cards; setup and Good to know stay as cards. Settings names the ? button in its left column.

### Answering from another assistant (Codex)

Built 2026-11-21 (plan-without-claude.md, Phase 0). When an assistant cannot show RecallSpring's forms in its chat, it gives the learner a link:

- **Simulation retakes** (`/simulations/:id`, 2026-11-26, migration 0036): a submitted simulation has `Take it
  again` with `Retake all questions`, `Retake questions without full points (n)` (waits until every answer is graded)
  and `Similar, new questions in…` (the Study in… menu with a message asking for new questions on the same topics,
  kinds and Bloom levels). A retake opens as a new version; `All versions` compares them per question with totals,
  the first marked `Benchmark`. A later version shows `Version n · seen questions`, and `Practice only` when it was
  taken the same day as an earlier one; the list of simulations and Readiness show the same labels.
- **`/answer/:questionId`:** the question (never the rubric), a text field, `I used my notes or the material`, `Save answer` and `I don't know`; once there is an answer (text or a photo), `Unsure` (a toggle, aria-pressed) takes the place of `I don't know` (2026-11-26; the same in Chat's form, the simulation form's open questions and the connector's answer and simulation forms). The mark is saved with the answer, shown as "Answered · unsure" under Answers and "Unsure" on simulation results, and graded normally. A note says when the question was answered before (a new answer is another attempt). After saving: the time and "Go back to your assistant and tell it you are done".
- **`/summary`:** the chunk's title, what was covered and the topics (only topics of that course; an incomplete link says so), a text field (may stay empty) and `Save summary`. Saved exactly as the learner's note; the topics count as studied.
- Both keep a draft in the browser until it is saved and reuse one request key, so a retry never saves twice.
- **Settings → Assistant connector:** `New token for Claude Desktop` / `New token for Codex`; the token table shows which assistant each token is for. Feedback on concepts and simulations reads "Feedback from Codex · model".

### Focus (Pomodoro timer)

Built (owner decision 2026-11-21). `/focus` in the main menu.

**As drawn (UI direction, 2026-11-27):** the timer on the left ("Cell Biology · block 2 of 4 · focus 45 min", the
chosen clock face, `Start`/`Pause`, `Skip`, `Focus mode`, a quiet `Reset`, and the course the blocks count for). On
the right a quiet clock-face picker (a small preview of each of the six faces, the chosen one on tint), **Keep screen
on** (a switch; while a block runs the browser's Screen Wake Lock keeps the screen awake, released on pause or stop
and asked again when the tab comes back; browsers without it show the switch disabled with "This browser cannot
keep the screen on"; saved on this device, off by default), and focus time for the last 7 days by day (today
highlighted) and by course with its colour (finished focus blocks only; breaks are not counted). Timer settings,
Focus mode background and Latest blocks (with Remove and Recently removed) are folded below.

- **Cycle:** focus blocks with a short break after each and a long break after the last block of a cycle. Defaults are 45 min focus, 10 min short break, 15 min long break, 4 blocks per cycle. All four can be changed (focus 1–180 min, breaks 1–60 / 1–90 min, 1–12 blocks); a new length applies from the next phase that has not started.
- **Controls:** Start / Pause / Resume (on the Focus page, Start and Resume open focus mode, so only the timer fills the browser window; owner 2026-11-21: the window, not the whole screen), Skip (ends the phase; never starts the next one by itself), Reset (back to block 1), Focus mode. A block skipped or reset while paused ends at its pause (owner 2026-11-25): pausing in the evening and resetting the next morning counts the time on the evening's day. Optional: start the next phase automatically, a chime (Web Audio, no sound files), a desktop notification (asked for only when the learner turns it on).
- **Six clock faces** (Settings are per device): Default, Flip Clock, Progress Bar, Dot Matrix (one dot per minute, up to 60), Pie and Ring (a pie with a hole, the time in the middle). The bright part is the time left, so every face empties as the phase runs. Faces are visual only (`aria-hidden`); screen readers get the phase and whole minutes left, and phase changes are announced once.
- **In sync across devices (2026-11-30):** the running block, the four lengths and auto-start are the same on every device where the learner is signed in ("Keep the timer in sync across your devices" in Timer settings, on by default, per device; off = a separate timer on this device). The chime, notifications, Keep screen on, clock face and background stay per device. RecallSpring keeps only the timer's state and a change number (`/focus-timer`); each device counts the seconds itself and reads the state when it comes to the front again and every 30 s while visible (a hidden tab asks nothing), so devices may differ by about a second. A change from another device shows one short line under the buttons for 8 s ("Paused on another device."). A button pressed before this device saw that change is not applied: the device takes the saved state and says "… Press again if you still want to pause." (the first change wins). A phase that runs out is finished by whichever device sees it first; the block is saved once (same block ID). When RecallSpring cannot be reached: "Not in sync right now: RecallSpring cannot be reached. The timer keeps running here."; back online, this device's change is sent, and a newer change from another device is kept.
- **Focus mode:** the timer alone over a background the learner picks: the theme, five colour backgrounds (Night, Forest, Dusk, Ocean, Sand) or their own image. The timer on the Focus page shows the chosen background too, so a choice is visible at once. The image is chosen with a real file field (a label around it; a script click on a hidden file input does nothing in some browsers). The image (PNG, JPEG, WebP, AVIF or GIF, up to 20 MB) stays in this browser (IndexedDB) and is never uploaded or backed up; a "Darken the image" slider keeps the time readable. Space starts or pauses, `F` opens focus mode from the Focus page, `Esc` exits; focus stays inside the dialog and returns to where it was. Optional browser full screen. While the timer runs, the buttons and the hint fade after 3 seconds without a move, tap or key, and any of those brings them back; the tap that wakes them presses nothing. Paused or stopped, they stay (2026-11-30).
- **Start focus from the plan:** each item in Today's plan has `Start focus` (owner 2026-11-21). It starts a focus block for that item's course at once and shows only the timer over the window. During a break the break ends early (breaks are never saved); a focus block already under way continues and counts for that course. While that course's block runs, the button reads `Show focus`.
- **Day times and a block's course afterwards** (owner 2026-11-22): hovering a day's bar (or Tab to it) shows a
  small tip with the day ("Today" or "Fri 20 Nov") and its time ("45 min", "1 h 15 min", "2 h") and blocks. Each of
  the latest blocks shows its course as a quiet dropdown (`No course` or a course); choosing another counts the
  block for that course at once (totals by course update). History records it as audited `focus.course_changed`.
- **Removing a wrong block** (owner 2026-11-21): each of the latest blocks has `Remove`. A dialog shows the block (minutes, course, when) and says it will no longer count and can be restored for 30 days; only `Remove` in the dialog removes it. Removed blocks are listed under `Recently removed` with `Restore` for 30 days. History shows `Focus block removed` / `restored`; the note that the block was recorded stays.
- **Keeps running:** the timer is a timestamp in this browser, so it survives reloads, page changes and other tabs (they follow each other). While a phase is under way a small timer with a pause button sits in the menu, or beside Show menu when the menu is hidden. The browser tab title shows the time left.
- **Study time:** the learner may pick a course. A focus block that runs to the end, or is stopped after at least a minute, is saved as study time (pauses excluded); breaks are not. A block is kept in the browser first and sent when RecallSpring is reachable, so none is lost offline. Focus time shows on the Focus page (today, the last 7 days by day and by course, the latest blocks), on Today, in History ("Focus block finished" / "stopped early") and to Claude in `get_study_context` as `focus_time`. It is labelled as effort only, never as learning or mastery.

### Insights

Course coverage, due forecasts, recurring misconceptions, evidence per topic, exam-date planning. Avoid mastery percentages unless they are clearly labeled approximations with evidence. `Learning history` should show exactly when an answer was saved, evaluated, scheduled and corrected.

Implemented:

- **Exam readiness** (`/exams/:id`, linked from Exams and the course's Exams tab): a five-part bar (Not studied
  yet, Weak, Studied not practised, Getting there, Solid; weak uses the warning colour, the rest the green ramp)
  with a legend and counts, the time check, next steps, the weakest concepts with what was missing in their last
  answer and where to read again, simulations, and the material groups as collapsible blocks (collapsed by default,
  owner 2026-11-25, with progress bar and counts visible; `Collapse all` / `Expand all` on the card, owner 2026-11-25). Below, **Why this plan** (ADR-013 §4, `#why`, from
  `GET /targets/{id}/rationale`, nothing written by a model): the old papers (linked when RecallSpring has a copy,
  else "no copy"; a paper of several files, e.g. photos, lists and links each file; on the course's Exams tab
  the same list replaces the single "Old paper" link once a newer analysis names files; the exam each was for and "Style only" when only its kind of questions counts), the assistant's
  note on the analysis (labelled as its words), whether the analysis is confirmed with `It matches the paper` while it is not (corrections go
  through the assistant, which reads the paper again), coverage by points and a table of the topics (points or
  share, where on the paper, on how many papers, each concept with its state, "From the web" and "Not in your
  material" marked), the kinds of questions on the paper against what was practised and the practice limit,
  today's work for this course tied to its topics with "How RecallSpring orders the work" folded, the time check,
  and "What this cannot tell you" (the server's limits). It ends with "not a prediction of your grade".
- **Review** (`/review`, 2026-11-26): `Review now` lists each course with due concepts and its `Review in…`
  menu (the `Study in…` menu with a review message: one question from memory per due concept, graded); then
  Overdue, Today and the next 14 days with Snooze. A **concept page** starts with what to do now: `Study first`
  (not studied), `Review now` (due) or `Practise` (before the date), each with its menu and a message naming the
  concept. Concept-to-Clarity stays below, folded and marked optional: an explanation is not a review and does
  not move the date.
- **Weekly review** (`/week`, and a "This week" card on Today): plain summary sentences, numbers, a 0-4 grade
  distribution as a labelled table, per course, reviews, exams in the next three weeks; earlier weeks one click
  back.

## Visual learning principle

**Use a visual only when it simplifies a concept.** Supported v1 blocks:

- `process_flow` — processes and causal chains;
- `comparison` — two or more alternatives, aligned criteria;
- `timeline` — chronological sequences;
- `concept_map` — a bounded graph of relationships;
- `data_chart` — numeric data with specified units/source;
- `interactive_parameter` — safe bounded slider controlling a **predefined** formula/visual behavior.

Render each via React components with a textual accessible alternative. Model returns validated JSON specs, not executable frontend snippets. Interactive elements must not be able to call AI or mutate learning records without explicit app action. If visual spec is invalid or pedagogically questionable, render plain-language explanation instead.

## Keyboard shortcuts and `@` actions

Do not hide primary features behind keyboard commands. Optional:
- `@course` / `@topic` / `@source` in tutor composer opens a searchable context picker.
- `/explain`, `/visual`, `/quiz`, `/review` optional command palette.
- `Ctrl/Cmd+K` opens global search; `Esc` closes dialogs.
- `Ctrl/Cmd+\` hides or shows the menu rail (built).
- On the Focus page: `Space` starts or pauses the timer, `F` opens focus mode, `Esc` leaves it (built).
- `?` opens the Guide (Help), except while typing or in a dialog (built, 2026-11-27).

Provide full mouse/touch alternatives. In-context help should be short, not a tutorial maze.

## Empty, loading and failure states

- New user: friendly empty state with `Add your first course` and sample workflow.
- No reviews due: `You're caught up. Continue a topic or browse your library.`
- AI limit reached: `<Provider> is at its usage limit. Your notes and answers are saved. You can continue reading and writing.` For SIWC follow OpenAI's wording (`Usage limit reached`, `Manage usage` link); for API keys say `Monthly AI budget reached ($X of $Y)`; for RecallSpring's own daily limit say so explicitly.
- Pending evaluation: `Answer saved. Feedback is still processing.`
- Offline: `You're offline. Drafts will sync when connected.`
- The server does not answer (built, 2026-12-19, docs/outages.md): a proxy with the page from `infra/proxy` says `RecallSpring is not available right now`, that the problem is on our side, that saved work is on the server and a started answer in this browser, and tries again every minute. When nothing at all answers, the browser shows its kept page `RecallSpring cannot be reached`, which asks to check the connection first. In the open app the same two cases have their own sentences; on one's own computer it says to check that RecallSpring is running.
- Message to learners (built, 2026-12-19): Settings › Server, for a Cloud server or one with several accounts. Templates `After an outage` and `Planned work` have parts in [brackets], and `Show to learners` waits until they are filled in. On Today it stands under the account notices as a quiet notice with `Close` and `From the operator of this server`.
- Sync conflict: compare side by side; no silent overwrite.
- A page that cannot be drawn (built, 2026-12-19): `This page stopped working`, that everything saved is still there, `Reload the page`, `Go to Today` and, folded, details to copy for the operator (the error, where it failed, the path without `?` and `#`, time and browser). Nothing is sent by itself. The menu, the focus timer and the recording go on; only when the menu itself or a page outside it fails does the message take the whole screen.
- Open sign-up (built, 2026-12-19): while it is open the sign-in page says `No account yet? Create an account` in place of `Request an invitation`. `/sign-up` is the page of an invitation with another heading: first the address and `Send code`, then the code above the same form. Two boxes, the age and the terms, stand last, and the button waits for both; a server without terms shows none. Closed, paused and full look the same to a visitor: `New accounts are closed right now`, with the invitation as the next step. Settings › Server › `Open sign-up` shows Open, Paused (with the reason) or Closed, how many came and how many places are left; while it is closed also what it needs, each Ready or Missing, and the two limits. Opening asks `Confirm it is you`; `Close sign-up` does not ask. Accounts say `Signed up` under the name and can be narrowed to empty ones nobody used for 60 days. Terms of use have a card in Account & system only where the server has some; an earlier account gets one line on Today.
- Source parser failed: `Text couldn't be extracted. Try a text-based PDF or paste the content.`

## Security and privacy UI

- Distinguish RecallSpring login from AI connections: `Claude connector` (connector token, last used, revoke, setup steps for Claude Desktop), `Sign in with ChatGPT` (SIWC, per OpenAI UI guidelines; preview card in Settings, see Library above), `Claude API key` (masked, never re-displayed).
- Show AI permission state, connected account (limited identity), per-task model choice (tutor default Sonnet), monthly USD limit for API keys and daily request limit (1–100 %) for plan-based providers, with current usage.
- Explicit `Allow background AI requests` opt-in OFF by default; explain quotas and ability to revoke; do not hide consent in T&Cs.
- Destructive action dialog includes exact scope and recoverability period. Exports and backups explained in settings.

## Demo screens agents must build

1. Onboarding + connection status.
2. Home with three primary actions.
3. New study workspace and note autosave.
4. Answer submission, grading/uncertainty panel and source references.
5. Review batch and next-due explanation.
6. Interactive process flow / comparison visual.
7. Settings: theme, timezone, AI connections and limits, export, deletion.
8. `Study with Claude` panel: connector status and the records Claude created.

Demo data must be labeled as such; screenshots used for acceptance before production integration.
