# What is in an export

*Settings › Data & backups › Export* makes one ZIP with everything of yours. Open it with any program for ZIP files:
notes are text, tables open in a spreadsheet, and files are as you uploaded them. Nothing in it needs RecallSpring.

Making an export and downloading it ask for your password or a passkey, and your confirmed address gets a message. The
ZIP is kept on the server for 24 hours. **It is not encrypted**: keep it where only you can open it.

## For you

```
RecallSpring export 2026-12-20/
  README.txt                 what is where, and what is not here
  <course>/
    material/                your files, in your own folders
    notes/                   "<date> <title>.md", exactly as saved; "earlier versions/" has the older ones
    cheat sheets/            one page for each exam
    simulations/             questions, your answers, points and feedback
    explanations.md          your explanations of concepts and the feedback on them
    concepts.csv             concepts, whether you studied them, the next review
    exams.csv                exams and midterms, what they cover, how they went
    answers.csv              one row for each answer, with the grade in force
    facts.csv                facts to learn by heart; "fact answers.csv" has every answer
    study sessions.csv       sessions with an assistant and their summaries
  chats/                     conversations in Chat, in your own folders
  focus.csv                  Focus blocks
  history.csv                what happened in your account, as History says it, and sign-ins
  account/                   account.md (settings, connections) and "ai usage.csv" (what grading cost)
  answers.json               every answer with its question, sources and every assessment
  data/                      the same records for another program
  Recently deleted/          the same for what you deleted in the last 30 days, if you ask for it
```

A file is there only when there is something to put in it. CSV files are UTF-8 with commas; times in them are in your
time zone.

You can also choose some courses or some parts. History and your account go only into an export of everything.

## What is not in it

- Passwords, the keys of passkeys, API keys, sign-in tokens and two-step sign-in codes: they only prove who you are to
  that server.
- The answer key of a question you have not answered yet, also in a simulation you have not submitted, so that an
  export never gives it away.
- What waits in *Recently deleted*, unless you tick it.
- The server's own records, and anything of another learner's.

## For another program: `data/`

`data/manifest.json` says what the rest is:

| Field | |
| --- | --- |
| `format` | `recallspring-export/1`. The number goes up when an older reader would misread the files; new tables and columns do not change it |
| `made_by`, `exported_at`, `timezone` | the version, the moment, and the learner's time zone |
| `parts`, `courses`, `recently_deleted` | what was asked for; `courses` is `"all"` or a list of ids |
| `records` | how many records each table has |
| `left_out` | every table and column that is not there, and why |
| `missing_files` | files the server could not find (normally empty) |

Each `data/<table>.json` is `{"format", "table", "rows": [...]}` with one record on a line, so a large file can be read
line by line. The records have their ids, and fields like `course_id` or `question_id` refer to them. Times are ISO 8601
with an offset, ids are UUIDs, and `null` means not set. The tables are those of the database
(`services/api/src/recallspring_api/models.py`), except `history.json`, which has History as the app shows it.

Good to know when you read it:

- In an export of some courses a record may refer to one that is not there (for example the folder of a chat).
- The text read out of your files is not repeated, because the files are there. `source_sections.json` has the pages and
  headings that answers and concepts refer to.
- A question without an answer has `rubric: null` and says so in `answer_key`.
- A grade is a judgement of one answer, not a validated test score. `assessments.json` keeps all of them; one that
  replaces another names it in `supersedes_id`.

RecallSpring cannot read an export in again yet. To get back something you lost, ask your operator for a backup
([Restore from a backup](restore-from-backup.md)).

## For developers

`services/exports.py` takes the request, `export_build.py` puts the ZIP together in the worker, `export_pages.py` writes
the pages and tables, and `export_data.py` writes `data/`. When you add a table, put it in `PARTS` or, with the reason, in
`LEFT_OUT` there; a secret column goes into `HIDDEN`. `tests/test_export_complete.py` fails until you do.
The words of History, in the app and here, are in `services/history_text.py`; a new kind of entry needs its own.
