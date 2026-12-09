# Transcription

RecallSpring can transcribe a learner's recordings itself (2026-12-04). Nothing is sent to an outside service: the
server keeps a queue, and **transcriber nodes** that the server's owner runs pick up the work. A node is
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) in a small worker (`services/transcriber`).

## How it works

1. A learner opens a recording without a transcript and chooses **Transcribe** (language: Detect, or one they name;
   the text is never translated).
2. The worker cuts the recording into pieces of about three minutes at pauses (ffmpeg `silencedetect`; 2 to 5
   minutes, 1.5 s overlap) and queues them as 16 kHz mono FLAC.
3. Nodes call the server over HTTPS with their own token, lease a batch of pieces, download each piece's audio and
   send back timed segments. A node opens no port. Its token can only lease pieces, fetch the audio of pieces leased
   to it and return text: it never reads learners' data otherwise.
4. Learners take turns (by the audio they have queued, one minute at a time); a learner's own recordings go in the
   order they were added.
5. When every piece is back, RecallSpring saves a `.vtt` subtitles file in the course (origin `transcribed`, a NOTE
   names the model) and links it as the recording's transcript. A piece that fails three times is left out and named
   on the recording's page.

## Limits

| Setting (environment) | Default | Meaning |
| --- | --- | --- |
| `RS_TRANSCRIPTION` | `auto` | `off` turns transcription off |
| `RS_TRANSCRIPTION_LEARNER_DAILY_MINUTES` | 60 | audio minutes per learner a day; the rest waits for the next day by itself |
| `RS_TRANSCRIPTION_SERVER_DAILY_MINUTES` | 480 | audio minutes for the whole server a day |
| `RS_TRANSCRIPTION_LEASE_SECONDS` | 300 | a piece goes back to the queue when its node stops sending heartbeats |
| `RS_TRANSCRIPTION_MAX_TRIES` | 3 | tries per piece before it is left out |

Days are UTC days. The server needs ffmpeg (the full image has it). In the Docker install, put the first three in
the `.env` in the install folder, then `recallspring start`; Settings › Account & system › Transcription shows the
limits in effect.

## Running a node

The operator (on a server of one owner, its first account) adds a node in **Settings › Account & system › Transcription**. The token is
shown once, inside a ready `docker run` command (tick "The machine has an NVIDIA GPU" for a GPU). Build the image
once from this repository:

```sh
docker build -f infra/docker/transcriber.Dockerfile -t recallspring-transcriber .                          # CPU
docker build -f infra/docker/transcriber.Dockerfile --build-arg CUDA=1 -t recallspring-transcriber:cuda .  # GPU
```

The GPU image adds cuBLAS and cuDNN from their pip wheels (`services/transcriber/requirements-cuda.lock`), so the
machine needs only the NVIDIA driver and the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
with its CDI spec, which Docker 28.2 and newer read without a restart:

```sh
sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml
```

The container then gets the GPU with `--device nvidia.com/gpu=all`. With a GPU, use `RS_MODEL=large-v3` (more
accurate, especially outside English; about 4 GB of graphics memory with float16).

| Variable | Default | |
| --- | --- | --- |
| `RS_URL` | – | the server's `https://` address (`http://localhost` only for a local test) |
| `RS_NODE_TOKEN` | – | the node's token (`rsn_…`) |
| `RS_MODEL` | `small` | a faster-whisper model, e.g. `small`, `medium`, `large-v3` |
| `RS_DEVICE` / `RS_COMPUTE_TYPE` | `auto` / by device | `cpu` or `cuda`; `int8` on a CPU, `float16` on a GPU |
| `RS_PIECES` | 2 | pieces leased at once (at most 16) |
| `RS_BATCH` | 8 | faster-whisper batch size |
| `RS_MODEL_DIR` | `/models` in the image | where the model is kept (a volume, so it is downloaded once) |

### On the RecallSpring machine itself (Docker install, NVIDIA GPU)

When the GPU is in the machine that runs RecallSpring, run the node as the optional `transcriber` service of
`compose.yml`: it talks to the API inside RecallSpring's own Docker network (`http://api:4318`, allowed with
`RS_ALLOW_HTTP=1`), so recordings never leave the machine. Build `recallspring-transcriber:cuda` as above, add a
transcriber in Settings, put its token in `.env` as `RS_TRANSCRIBER_TOKEN=rsn_…` (optionally `RS_TRANSCRIBER_MODEL`,
`RS_TRANSCRIBER_IMAGE`) and `COMPOSE_PROFILES=transcriber`, so that `recallspring start`, `stop` and `update` include it,
then:

```sh
~/RecallSpring/recallspring start
```

It runs read-only, without capabilities, with 6 GB of memory at most and its model in the `transcriber-models`
volume. Stopping it puts the pieces it was working on back in the queue once their
lease runs out.

### Without Docker

Install the node from
`services/transcriber` (`pip install --require-hashes -r requirements.lock`, then `pip install --no-deps .`) and run
`recallspring-transcriber` with the same variables.

Removing a node in Settings revokes its token at once; pieces it was working on go back to the queue.
