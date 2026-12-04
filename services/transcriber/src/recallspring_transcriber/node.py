"""A RecallSpring transcriber node: one machine of the server's owner that transcribes pieces of recordings.

It only ever calls out (HTTPS to the RecallSpring server, with its own token): it asks for a few pieces, downloads
their audio into a temporary folder, transcribes them with faster-whisper, sends the timed text back and deletes the
audio. While it works it keeps its leases alive; a piece that fails is reported with a short reason. Nothing is
kept on the node and nothing is sent anywhere else. The model is downloaded once from Hugging Face on first start
(or read from RS_MODEL_DIR).

Settings (environment):
  RS_URL            the RecallSpring address, e.g. https://recallspring.example (required)
  RS_ALLOW_HTTP     1 allows a plain http:// RS_URL, only for a node in the same Docker network as the API
  RS_NODE_TOKEN     the token shown once when the node was added in Settings › Transcription (required)
  RS_MODEL          faster-whisper model, e.g. small, medium, large-v3 (default small)
  RS_DEVICE         auto, cpu or cuda (default auto)
  RS_COMPUTE_TYPE   e.g. int8 (CPU), float16 (GPU); default: int8 on CPU, float16 on GPU
  RS_PIECES         pieces asked for at once (default 2)
  RS_BATCH          batch size inside a piece for BatchedInferencePipeline (default 8)
  RS_IDLE_SECONDS   wait between asks when there is no work (default 15)
  RS_MODEL_DIR      where models are kept (default: the Hugging Face cache)
"""

from __future__ import annotations

import logging
import os
import signal
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

log = logging.getLogger("recallspring.transcriber")

API = "/api/v1"


class Engine(Protocol):
    name: str
    device: str

    def transcribe(self, path: Path, language: str | None) -> tuple[list[dict[str, Any]], str | None]: ...


@dataclass
class Config:
    url: str
    token: str
    model: str = "small"
    device: str = "auto"
    compute_type: str | None = None
    pieces: int = 2
    batch: int = 8
    idle_seconds: float = 15.0
    model_dir: str | None = None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = dict(os.environ if env is None else env)
        url, token = env.get("RS_URL", "").rstrip("/"), env.get("RS_NODE_TOKEN", "")
        local = ("https://", "http://localhost", "http://127.0.0.1", "http://demo.localhost")
        # Plain http to another host only when asked for: a node in the same Docker network as RecallSpring's API
        # (compose.yml, profile transcriber) talks to http://api:4318 and never leaves the machine.
        allow_http = env.get("RS_ALLOW_HTTP", "") == "1" and url.startswith("http://")
        if not (url.startswith(local) or allow_http):
            raise SystemExit("RS_URL must be the https:// address of your RecallSpring.")
        if not token.startswith("rsn_"):
            raise SystemExit("RS_NODE_TOKEN must be the token from Settings › Transcription (it starts with rsn_).")
        return cls(
            url=url,
            token=token,
            model=env.get("RS_MODEL", "small"),
            device=env.get("RS_DEVICE", "auto"),
            compute_type=env.get("RS_COMPUTE_TYPE") or None,
            pieces=max(1, min(16, int(env.get("RS_PIECES", "2")))),
            batch=max(1, min(64, int(env.get("RS_BATCH", "8")))),
            idle_seconds=max(2.0, float(env.get("RS_IDLE_SECONDS", "15"))),
            model_dir=env.get("RS_MODEL_DIR") or None,
        )


class WhisperEngine:
    """faster-whisper with BatchedInferencePipeline: the piece is split at speech by VAD and the parts are
    transcribed in batches."""

    def __init__(self, config: Config) -> None:
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        device = config.device
        if device == "auto":
            try:
                import ctranslate2

                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:  # noqa: BLE001 - no CUDA runtime: CPU
                device = "cpu"
        compute = config.compute_type or ("float16" if device == "cuda" else "int8")
        model = WhisperModel(config.model, device=device, compute_type=compute, download_root=config.model_dir)
        self.pipeline = BatchedInferencePipeline(model=model)
        self.batch = config.batch
        self.name, self.device = config.model, device

    def transcribe(self, path: Path, language: str | None) -> tuple[list[dict[str, Any]], str | None]:
        segments, info = self.pipeline.transcribe(
            str(path), language=language, batch_size=self.batch, task="transcribe"
        )
        out = [{"start": float(s.start), "end": float(s.end), "text": s.text.strip()} for s in segments]
        return [s for s in out if s["text"]], info.language


class Node:
    def __init__(self, config: Config, engine: Engine, client: httpx.Client | None = None) -> None:
        self.config = config
        self.engine = engine
        self.client = client or httpx.Client(
            base_url=config.url,
            headers={"Authorization": f"Bearer {config.token}", "User-Agent": "recallspring-transcriber/0.1"},
            timeout=httpx.Timeout(60.0, connect=15.0),
            follow_redirects=False,
        )
        self.speed: float | None = None
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    # -------------------------------------------------------- talking to RecallSpring

    def lease(self) -> list[dict[str, Any]]:
        r = self.client.post(
            f"{API}/transcriber/lease",
            json={
                "batch": self.config.pieces,
                "model": self.engine.name,
                "device": "cuda" if self.engine.device == "cuda" else "cpu",
                "speed": self.speed,
            },
        )
        r.raise_for_status()
        return list(r.json()["pieces"])

    def heartbeat(self) -> None:
        with self._lock:
            ids = sorted(self._busy)
        if not ids:
            return
        r = self.client.post(f"{API}/transcriber/heartbeat", json={"piece_ids": ids})
        r.raise_for_status()
        lost = set(r.json().get("lost", []))
        if lost:
            log.info("%d pieces are no longer ours", len(lost))

    def download(self, piece: dict[str, Any], folder: Path) -> Path:
        path = folder / f"{piece['id']}.flac"
        with self.client.stream("GET", f"{API}{piece['audio']}") as r:
            r.raise_for_status()
            with path.open("wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
        return path

    def send(self, piece: dict[str, Any], segments: list[dict[str, Any]], language: str | None) -> bool:
        r = self.client.post(
            f"{API}/transcriber/pieces/{piece['id']}/result",
            json={"segments": segments, "language": language, "model": self.engine.name},
        )
        r.raise_for_status()
        return bool(r.json().get("accepted"))

    def report(self, piece: dict[str, Any], reason: str) -> None:
        try:
            self.client.post(f"{API}/transcriber/pieces/{piece['id']}/fail", json={"reason": reason[:60]})
        except httpx.HTTPError:
            log.warning("could not report a failed piece")

    # -------------------------------------------------------- the work

    def work_once(self) -> int:
        """Lease, transcribe and send one round of pieces. Returns how many were leased."""
        pieces = self.lease()
        if not pieces:
            return 0
        with self._lock:
            self._busy = {p["id"] for p in pieces}
        with tempfile.TemporaryDirectory(prefix="rs-pieces-") as tmp:
            for piece in pieces:
                try:
                    path = self.download(piece, Path(tmp))
                    began = time.monotonic()
                    segments, language = self.engine.transcribe(path, piece.get("language"))
                    took = max(time.monotonic() - began, 0.001)
                    self.speed = round(float(piece["seconds"]) / took, 2)
                    accepted = self.send(piece, segments, language)
                    log.info(
                        "piece %s: %d lines, %.1fx real time, accepted=%s",
                        piece["id"][:8],
                        len(segments),
                        self.speed,
                        accepted,
                    )
                except httpx.HTTPStatusError as exc:
                    log.warning("piece %s: server said %s", piece["id"][:8], exc.response.status_code)
                    self.report(piece, f"http_{exc.response.status_code}")
                except Exception as exc:  # noqa: BLE001 - one bad piece must not stop the node
                    log.exception("piece %s failed", piece["id"][:8])
                    self.report(piece, type(exc).__name__)
                finally:
                    with self._lock:
                        self._busy.discard(piece["id"])
                    (Path(tmp) / f"{piece['id']}.flac").unlink(missing_ok=True)
        return len(pieces)

    def run(self, stop: threading.Event) -> None:
        beat = threading.Thread(target=self._beat, args=(stop,), daemon=True)
        beat.start()
        log.info(
            "transcriber started: model %s on %s, asking %s", self.engine.name, self.engine.device, self.config.url
        )
        while not stop.is_set():
            try:
                if self.work_once() == 0:
                    stop.wait(self.config.idle_seconds)
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                log.warning("RecallSpring answered %s%s", code, " (token revoked or wrong)" if code == 401 else "")
                stop.wait(60 if code == 401 else self.config.idle_seconds)
            except httpx.HTTPError as exc:
                log.warning("RecallSpring could not be reached: %s", type(exc).__name__)
                stop.wait(self.config.idle_seconds)

    def _beat(self, stop: threading.Event) -> None:
        while not stop.wait(60):
            try:
                self.heartbeat()
            except httpx.HTTPError:
                log.warning("heartbeat failed")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = Config.from_env()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    Node(config, WhisperEngine(config)).run(stop)


if __name__ == "__main__":
    main()
