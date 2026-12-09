# Capacity test tools

How many learners one RecallSpring server can carry, measured on a separate **test instance** on the same machine,
with synthetic learners and a fake grading model. The answer sets `RS_MAX_ACCOUNTS` for that server (see
[What the numbers mean](#what-the-numbers-mean)).

Nothing here is part of RecallSpring itself: the image, the API and the database are the normal ones. These tools only
start a second instance beside the live one, fill it with synthetic accounts and load it.

## Safety rules

1. **Never against a server with real learners.** The test instance has its own Compose project
   (`recallspring-loadtest`), database volume, networks, ports (4418, 4419), data and backup folders. `run.sh` and
   `transcribe.py` refuse any address that is not `127.0.0.1`, and `run.sh` refuses the live instance's address.
2. **Only on this computer.** The load generator runs on the server itself and talks to `127.0.0.1`. Never through a
   reverse proxy, a tunnel or another machine: whatever else runs there would feel the load.
3. **The live instance is watched all the time.** `sampler.sh` checks its health every 30 s and stops the test when
   it fails twice in a row, when the CPU reaches 90 °C, or when fewer than 10 GB are free on `/`.
4. **The same image as the live instance**, so the numbers describe what learners get. Same container limits, too
   (from `infra/docker/compose.yml`).
5. **No real model calls.** Grading goes to `fake_provider.py`, which waits 5-30 s like a real model and answers
   with a provisional grade marked as synthetic. No API key, no cost.
6. **Synthetic data only.** `seed.py` refuses to run without `RS_LOADTEST=1` or on a server with a public address
   (`RS_REMOTE_URL`). The accounts file (passwords, tokens) is written with mode 600 and never goes into Git.
7. **Clean up afterwards** (step 8): the test instance and its volume are removed; the live instance is not touched.

Pick quiet hours for the tests that load the server hard. The soak test runs overnight.

## Steps

### 1. A folder for the test instance

On a disk with room (uploads and the database grow during the tests; plan for 20 GB):

```sh
LT=/home/<user>/rs-loadtest            # any folder outside the live instance's
mkdir -p "$LT/data" "$LT/backups"
cp tools/loadtest/loadtest.env.example "$LT/loadtest.env"
chmod 600 "$LT/loadtest.env"
```

Edit `loadtest.env`: `RS_IMAGE` = the live instance's image, a new random `RS_DB_PASSWORD`, the two folders, and
`LOADTEST_DIR` = this folder (`tools/loadtest` of the checkout). Keep the ports 4418 and 4419.

### 2. The load generator

Python 3.11 or newer, in its own virtual environment, from the locked and hashed requirements:

```sh
python3 -m venv "$LT/venv"
"$LT/venv/bin/pip" install --require-hashes -r tools/loadtest/requirements.lock
export PATH="$LT/venv/bin:$PATH"
```

`run.sh` pins it to two CPU threads (`LOADTEST_CPUS`, default: the machine's last two) so its own
share stays the same in every test.

### 3. Start the test instance

```sh
docker compose -p recallspring-loadtest --project-directory "$LT" -f infra/docker/compose.yml \
  -f tools/loadtest/compose.loadtest.yml --env-file "$LT/loadtest.env" up -d
```

Always with all four of `-p recallspring-loadtest`, `--project-directory`, both `-f` files and `--env-file`. Call
this command `ltc` below (`alias ltc='docker compose -p recallspring-loadtest ...'`).

### 4. Synthetic learners

```sh
ltc exec -T api python /loadtest/seed.py --learners 200
```

Each learner gets an account and a connector token, a course with a 5-part source, 5 concepts marked as studied, 10
questions, one graded answer per concept 1-9 days old (so reviews are due, as for someone who has studied a while)
and grading in the app through the fake provider (8 learners at a time, `--parallel`). It writes `data/loadtest/accounts.json` and
`sample.pdf` (10 pages, for the uploader) in the test instance's data folder:

```sh
export LOADTEST_ACCOUNTS="$LT/data/loadtest/accounts.json"
```

Seed as many learners as the biggest test needs (stress goes up to 400 virtual learners; they share accounts round
robin when there are fewer, which is fine for load but not for the per-account limits).

### 5. Run a test

```sh
tools/loadtest/run.sh <profile> [L]
```

| Profile | What it shows | Load | Duration |
|---|---|---|---|
| `smoke` | the scenarios work, nothing fails | 3 learners | 10 min |
| `load` | response times at the expected peak | L learners | 35 min (5 min ramp, 30 min steady) |
| `stress` | where it stops meeting the criteria | +10 learners every 3 min | up to 60 min + 5 min recovery |
| `spike` | a whole class arriving at once, and recovery | 5 → 1.5 L in 30 s, twice | 15 min |
| `uploads` | upload and parsing throughput | L/2 uploaders | 15 min |
| `soak` | memory leaks, slow growth, the night jobs | 0.7 L learners | 4 h |

`L` is the learner count the profile is built on (default 30): the stress result times 0.7 is a good L for `load`
and `soak`. Each run writes `tools/loadtest/results/<time>-<profile>-L<L>/`:

* `report.html`: Locust's report (response times per request, over time);
* `locust_stats.csv`, `locust_stats_history.csv`, `locust_failures.csv`: the same as tables;
* `samples.csv`: every 5 s, each test container's CPU and memory, database connections, queued jobs and the oldest
  one's wait, CPU temperature, free space, and the live instance's health;
* `STOP`: only when a stop rule ended the run, with the reason;
* `stress-limit.txt`: for `stress`, the learner count at which a criterion was first missed.

The three kinds of virtual learner, with the think times of an active learner:

* **AssistantLearner** (6 of 10): the assistant's tool calls over MCP: study context, due reviews, outline, notes,
  source search, an answer graded by the assistant, a saved note. One call every 15-45 s.
* **WebLearner** (3 of 10): the web app: Today, Review now, results, library, and now and then an answer graded in
  the app (waits 5-30 s for the fake model). One page every 20-60 s.
* **Uploader** (1 of 10): a 10-page PDF every 1-3 minutes, then waits until it is parsed ("upload parsed" in the
  report is the time from upload to ready, measured every 5 s).

### 6. Transcription (test 5)

Needs the GPU and public-domain recordings (for example a few LibriVox chapters; no learner's audio). Stop the live
instance's transcriber first if both would not fit in the GPU's memory. Then, in the test instance:

```sh
ltc exec -T api python /loadtest/seed.py --learners 1 --prefix lta --out /data/loadtest/accounts-lta.json \
  --transcriber-token-out /data/loadtest/transcriber-token
# loadtest.env: COMPOSE_PROFILES=transcriber and RS_TRANSCRIBER_TOKEN=<that file's content>, then step 3 again
LOADTEST_ACCOUNTS="$LT/data/loadtest/accounts-lta.json" "$LT/venv/bin/python" tools/loadtest/transcribe.py --audio <folder>
```

The test instance's transcriber downloads its own copy of the speech model the first time (about 3 GB). The result
is the speed factor (hours of audio per hour) and how long the last file waited, in `transcription.csv`.

Fair turns between learners: seed three learners into their own accounts file, then start three runs at once, each
with its own folder, account and output folder: account 1 with several long recordings at once, accounts 2 and 3 with
`--wait 60` and a short recording (a few minutes) or one long one. With fair turns the short one is done within
seconds of its turn coming up and the long one of account 3 shares the transcriber with account 1, instead of
waiting until account 1's queue is empty.

### 7. Read the results

A test passes when, over its steady part:

* reads (`GET` and the assistant's read tools): p95 under 500 ms;
* writes: p95 under 1 s (the answer graded in the app is measured apart: it waits for the model);
* fewer than 0.5 % failed requests;
* no stop rule, and the live instance healthy throughout;
* the test containers' memory stays under their limits, and the job queue empties within a few minutes after load.

### 8. Clean up

```sh
ltc down -v        # only the test project: its containers, networks and database volume
rm -rf "$LT"       # its data, backups, accounts and the load generator
```

Then check that the live instance is still as it was (`docker ps`, its health check).

## What the numbers mean

The stress test gives the learner count `C` at which the server first misses a criterion. Not every account is active
at the same moment: if a share `P` of all accounts are active at the busiest hour (30 % is a careful guess for a
class; use 50 % before a shared exam), then

```
RS_MAX_ACCOUNTS ≈ 0.7 × C / P
```

The 0.7 keeps a margin for what the test does not cover (larger files, other machines' load, longer answers).

What the test does not show: a real model's answers (the fake one is fast and small), learners' real files (sizes
and formats vary much more), and network time from outside (everything here is local). Every seeded learner has
reviews due, a little more than typical, so the numbers err on the careful side.
