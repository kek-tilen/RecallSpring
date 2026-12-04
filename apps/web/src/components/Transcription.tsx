import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, get, request } from "../api";
import { Card, Confirm, ErrorNote } from "./ui";
import { CopyButton } from "./Copy";
import { dateLabel, lengthLabel, mediaTime, plural, relativeDay } from "../format";
import type { Source } from "../types";

/**
 * Transcription (2026-12-04): RecallSpring's own queue, worked through by transcriber nodes the server's owner runs
 * (faster-whisper). Nothing is sent to any other service. A learner starts it on a recording without a transcript;
 * the finished text becomes a subtitles file of the course and is linked as the recording's transcript.
 */

export type TranscriptionLine = { start: number; end: number; text: string };

export type TranscriptionState = {
  id: string;
  status: "preparing" | "queued" | "running" | "done" | "failed" | "stopped";
  language: string | null;
  seconds: number | null;
  seconds_done: number;
  seconds_counted: number;
  pieces: number;
  pieces_done: number;
  failed: { start: number; end: number; reason: string | null }[];
  recordings_ahead: number;
  continues_on: string | null;
  lines: TranscriptionLine[];
  transcript_source_id: string | null;
  models: string[] | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
};

export type TranscriptionView = {
  available: boolean;
  minutes_left_today: number;
  daily_minutes: number;
  transcription: TranscriptionState | null;
};

export type TranscriberNode = {
  id: string;
  name: string;
  token_hint: string;
  model: string | null;
  device: string | null;
  speed: number | null;
  last_seen_at: string | null;
  online: boolean;
  seconds_today: number;
  created_at: string;
};

export type TranscriberNodes = {
  enabled: boolean;
  nodes: TranscriberNode[];
  learner_daily_minutes: number;
  server_daily_minutes: number;
  queue_seconds: number;
  queue_learners: number;
};

const OPEN = new Set(["preparing", "queued", "running"]);

/** Languages offered by name; Detect covers every other one (the transcript is never translated). */
const LANGUAGES: [string, string][] = [
  ["", "Detect"],
  ["en", "English"],
  ["sl", "Slovenian"],
  ["de", "German"],
  ["hr", "Croatian"],
  ["sr", "Serbian"],
  ["it", "Italian"],
  ["fr", "French"],
  ["es", "Spanish"],
];

const ERRORS: Record<string, string> = {
  nothing_transcribed: "no part of it could be transcribed. Try again later; if it fails again, the server's owner can look at the transcriber's log.",
  recording_deleted: "the recording was deleted.",
  unsupported_audio: "the recording's format cannot be read.",
  audio_unreadable: "the recording could not be read.",
  no_audio_tool: "this server cannot cut recordings (ffmpeg is not installed).",
};

export function errorText(code: string | null): string {
  return (code && ERRORS[code]) || "something went wrong on the server.";
}

export const transcriptionKey = (sourceId: string) => ["transcription", sourceId] as const;

export function useTranscription(sourceId: string) {
  return useQuery({
    queryKey: transcriptionKey(sourceId),
    queryFn: () => get<TranscriptionView>(`/sources/${sourceId}/transcription`),
    // While it is being transcribed the lines and progress come in by themselves; while no transcriber is running,
    // the page looks again now and then, so Transcribe appears once one starts.
    refetchInterval: (q) => {
      const d = q.state.data;
      if (d?.transcription && OPEN.has(d.transcription.status)) return 5000;
      return d && !d.available ? 30000 : false;
    },
  });
}

/** "the first 60 minutes today, the rest tomorrow" when the recording is longer than what is left today. */
export function dailyLimitText(seconds: number | null | undefined, left: number, daily: number): string {
  const minutes = seconds ? Math.ceil(seconds / 60) : null;
  if (minutes === null) return `You can transcribe ${left} of your ${daily} minutes today.`;
  if (minutes <= left) return `Uses ${minutes} of the ${left} minutes you have left today.`;
  if (left <= 0) return `Your ${daily} minutes for today are used up: it starts tomorrow and goes on by itself.`;
  return `Uses ${minutes} minutes, ${left} left today: the first ${left} minutes today, the rest on the next ${minutes - left > daily ? "days" : "day"} by itself.`;
}

/** The Transcribe part of a recording's Transcript card, shown while the recording has no transcript. */
export function Transcribe({ s }: { s: Source }) {
  const qc = useQueryClient();
  const q = useTranscription(s.id);
  const [language, setLanguage] = useState("");
  const status = q.data?.transcription?.status;
  // When it finishes, the server links the new subtitles as the transcript: show them.
  const was = useRef(status);
  useEffect(() => {
    if (was.current && OPEN.has(was.current) && status === "done") {
      void qc.invalidateQueries({ queryKey: ["source", s.id] });
      void qc.invalidateQueries({ queryKey: ["transcript", s.id] });
      void qc.invalidateQueries({ queryKey: ["sources"] });
    }
    was.current = status;
  }, [status, qc, s.id]);

  const start = useMutation({
    mutationFn: () =>
      request<TranscriptionView>(`/sources/${s.id}/transcription`, {
        method: "POST",
        json: { language: language || null },
      }),
    onSuccess: (v) => qc.setQueryData(transcriptionKey(s.id), v),
  });
  const stop = useMutation({
    mutationFn: (id: string) => request<TranscriptionView>(`/transcriptions/${id}/stop`, { method: "POST", json: {} }),
    onSuccess: (v) => qc.setQueryData(transcriptionKey(s.id), v),
  });

  if (q.isLoading) return null;
  if (q.error) return <ErrorNote error={q.error} />;
  const v = q.data!;
  const t = v.transcription;

  if (t && OPEN.has(t.status)) return <Transcribing t={t} stop={stop} />;

  return (
    <div className="transcribe">
      {t?.status === "failed" && (
        <div className="notice bad small" role="status">
          The last transcription did not finish: {errorText(t.error)}
        </div>
      )}
      {t?.status === "stopped" && <p className="tiny muted">You stopped the last transcription.</p>}
      {v.available ? (
        <>
          <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
            <button type="button" className="btn primary" disabled={start.isPending} onClick={() => start.mutate()}>
              {start.isPending ? "Starting…" : "Transcribe"}
            </button>
            <label className="row small" style={{ gap: 6 }}>
              Language
              <select value={language} onChange={(e) => setLanguage(e.target.value)}>
                {LANGUAGES.map(([code, name]) => (
                  <option key={code} value={code}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <p className="tiny muted" style={{ margin: "8px 0 0" }}>
            Transcribed on this server's own transcriber, not sent to any other service. The text stays in the language
            spoken. {dailyLimitText(s.duration_seconds, v.minutes_left_today, v.daily_minutes)}
          </p>
          {start.error && <ErrorNote error={start.error} />}
        </>
      ) : (
        <p className="tiny muted" style={{ margin: 0 }}>
          No transcriber is running on this server right now, so RecallSpring cannot transcribe it.
        </p>
      )}
    </div>
  );
}

function Transcribing({
  t,
  stop,
}: {
  t: TranscriptionState;
  stop: { mutate: (id: string) => void; isPending: boolean; error: unknown };
}) {
  const [confirm, setConfirm] = useState(false);
  const total = t.seconds_counted || t.seconds || 0;
  const done = t.seconds_done;
  const waiting = t.status !== "preparing" && t.pieces_done === 0 && t.recordings_ahead > 0;
  const title =
    t.status === "preparing"
      ? "Getting it ready…"
      : waiting
        ? "Waiting for its turn"
        : `Transcribing… ${Math.round(done / 60)} of ${Math.max(1, Math.round(total / 60))} min`;
  return (
    <div className="transcribe" aria-live="polite">
      <div className="row" style={{ justifyContent: "space-between", gap: 10 }}>
        <b className="small">{title}</b>
        <span className="row" style={{ gap: 8 }}>
          {waiting && <span className="chip">{plural(t.recordings_ahead, "recording")} before it</span>}
          <button type="button" className="btn small" disabled={stop.isPending} onClick={() => setConfirm(true)}>
            Stop
          </button>
        </span>
      </div>
      {!waiting && t.status !== "preparing" && (
        <progress className="transcribe-progress" max={total || 1} value={done} aria-label="Transcribed so far" />
      )}
      <p className="tiny muted" style={{ margin: "4px 0 0" }}>
        {t.status === "preparing"
          ? "Cutting the recording into pieces at pauses. "
          : waiting
            ? "Learners take turns; your own recordings go in the order you added them. "
            : ""}
        {t.continues_on
          ? `Today's minutes are used up: the rest goes on ${relativeDay(t.continues_on)}. `
          : ""}
        You can listen, leave the page or close RecallSpring; it goes on.
      </p>
      {t.failed.length > 0 && (
        <p className="tiny" style={{ margin: "4px 0 0" }}>
          {plural(t.failed.length, "part")} could not be transcribed (
          {t.failed.map((f) => `${mediaTime(f.start)}–${mediaTime(f.end)}`).join(", ")}); the transcript leaves{" "}
          {t.failed.length === 1 ? "it" : "them"} out.
        </p>
      )}
      {t.lines.length > 0 && (
        <ul className="transcribe-lines">
          {t.lines.map((l, i) => (
            <li key={`${l.start}-${i}`}>
              <span className="t">{mediaTime(l.start)}</span>
              <span lang={t.language ?? undefined}>{l.text}</span>
            </li>
          ))}
          <li className="muted">
            <span className="t" />
            <span>next part being transcribed…</span>
          </li>
        </ul>
      )}
      {stop.error != null && <ErrorNote error={stop.error} />}
      <Confirm
        open={confirm}
        title="Stop transcribing?"
        confirmLabel="Stop"
        busy={stop.isPending}
        onConfirm={() => {
          stop.mutate(t.id);
          setConfirm(false);
        }}
        onClose={() => setConfirm(false)}
      >
        <p>The parts not yet transcribed are dropped and nothing is saved as a transcript. You can start again later.</p>
      </Confirm>
    </div>
  );
}

// ---------------------------------------------------------------- Settings › Transcription (the server's owner)

const NODES_KEY = ["transcriber-nodes"] as const;

function deviceText(n: TranscriberNode): string {
  const parts = [n.device === "cuda" ? "GPU" : n.device === "cpu" ? "CPU" : n.device];
  if (n.speed) parts.push(`${n.speed < 10 ? n.speed.toFixed(1) : Math.round(n.speed)}× real time`);
  return parts.filter(Boolean).join(" · ");
}

function hours(minutes: number): string {
  return minutes % 60 === 0 && minutes >= 60 ? `${minutes / 60} h` : `${minutes} min`;
}

/** Shown only to the server's owner: everyone else gets 403 and the card is not drawn. */
export function TranscriberSettings() {
  const q = useQuery({
    queryKey: NODES_KEY,
    queryFn: () => get<TranscriberNodes>("/transcriber/nodes"),
    retry: (n, e) => !(e instanceof ApiError && e.status < 500) && n < 2,
  });
  if (q.error instanceof ApiError && (q.error.status === 403 || q.error.status === 404)) return null;
  return (
    <Card title="Transcription" id="transcription" level={3}>
      {q.isLoading ? (
        <p className="small muted">Loading…</p>
      ) : q.error ? (
        <ErrorNote error={q.error} />
      ) : (
        <TranscriberPanel d={q.data!} />
      )}
    </Card>
  );
}

function TranscriberPanel({ d }: { d: TranscriberNodes }) {
  const qc = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<TranscriberNode | null>(null);
  const remove = useMutation({
    mutationFn: (id: string) => request(`/transcriber/nodes/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setRemoving(null);
      void qc.invalidateQueries({ queryKey: NODES_KEY });
    },
  });
  return (
    <div className="stack">
      <p className="small muted" style={{ margin: 0 }}>
        Learners can transcribe recordings on transcribers you run (faster-whisper, on a machine with spare CPU or a
        GPU). A transcriber calls this server; it needs no open port. Only you see this.
      </p>
      {!d.enabled && <div className="notice warn small">Transcription is turned off in this server's settings.</div>}
      {d.nodes.length > 0 ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Transcriber</th>
                <th>Model</th>
                <th>Last seen</th>
                <th>Today</th>
                <th>
                  <span className="sr-only">Remove</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {d.nodes.map((n) => (
                <tr key={n.id}>
                  <td>
                    <b>{n.name}</b>
                    <div className="tiny muted">{deviceText(n) || `token …${n.token_hint}`}</div>
                  </td>
                  <td>{n.model ?? "–"}</td>
                  <td>
                    {n.online ? (
                      <span className="chip good">now</span>
                    ) : n.last_seen_at ? (
                      <span className="chip warn">{dateLabel(n.last_seen_at)}</span>
                    ) : (
                      <span className="chip">never</span>
                    )}
                  </td>
                  <td>{n.seconds_today > 0 ? lengthLabel(n.seconds_today) : "–"}</td>
                  <td>
                    <button type="button" className="link-button small" onClick={() => setRemoving(n)}>
                      Remove
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="small">No transcriber yet. Add one, then run it on a machine with the token it gets.</p>
      )}
      {adding ? (
        <AddNode onClose={() => setAdding(false)} />
      ) : (
        <div>
          <button type="button" className="btn small" onClick={() => setAdding(true)}>
            Add a transcriber
          </button>
        </div>
      )}
      <div>
        <h4 className="small" style={{ margin: "4px 0" }}>
          Limits
        </h4>
        <p className="small muted" style={{ margin: 0 }}>
          Each learner: <b>{d.learner_daily_minutes}</b> min a day · The whole server: <b>{hours(d.server_daily_minutes)}</b>{" "}
          a day · Queue now:{" "}
          {d.queue_seconds > 0 ? `${lengthLabel(d.queue_seconds)}, ${plural(d.queue_learners, "learner")}` : "empty"}
        </p>
      </div>
      <Confirm
        open={removing !== null}
        title={`Remove ${removing?.name ?? "the transcriber"}?`}
        confirmLabel="Remove"
        danger
        busy={remove.isPending}
        onConfirm={() => removing && remove.mutate(removing.id)}
        onClose={() => setRemoving(null)}
      >
        <p>
          Its token stops working at once; pieces it is working on go back to the queue. Transcripts it already made
          stay.
        </p>
        {remove.error != null && <ErrorNote error={remove.error} />}
      </Confirm>
    </div>
  );
}

/**
 * The run command with the address of this RecallSpring; the token is shown once, here only. The image is built from
 * this repository (infra/docker/transcriber.Dockerfile, with CUDA=1 for an NVIDIA GPU).
 */
export function runCommand(url: string, token: string, gpu = false): string {
  return [
    `docker run -d --name recallspring-transcriber --restart unless-stopped${gpu ? " --device nvidia.com/gpu=all" : ""} \\`,
    `  -e RS_URL=${url} \\`,
    `  -e RS_NODE_TOKEN=${token} \\`,
    `  -e RS_MODEL=${gpu ? "large-v3" : "small"} \\`,
    "  -v recallspring-models:/models \\",
    `  recallspring-transcriber${gpu ? ":cuda" : ""}`,
  ].join("\n");
}

export function buildCommand(gpu = false): string {
  return gpu
    ? "docker build -f infra/docker/transcriber.Dockerfile --build-arg CUDA=1 -t recallspring-transcriber:cuda ."
    : "docker build -f infra/docker/transcriber.Dockerfile -t recallspring-transcriber .";
}

function AddNode({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [gpu, setGpu] = useState(false);
  const add = useMutation({
    mutationFn: () =>
      request<{ node: TranscriberNode; token: string }>("/transcriber/nodes", { method: "POST", json: { name } }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: NODES_KEY }),
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    if (name.trim()) add.mutate();
  }
  if (add.data) {
    const cmd = runCommand(window.location.origin, add.data.token, gpu);
    return (
      <div className="stack transcriber-token">
        <h4 className="small" style={{ margin: 0 }}>
          Run {add.data.node.name}
        </h4>
        <p className="small muted" style={{ margin: 0 }}>
          Run this on the machine. The token is shown once: copy it now. It can only take transcription work, never
          read learners' data.
        </p>
        <label className="row small" style={{ gap: 6 }}>
          <input type="checkbox" checked={gpu} onChange={(e) => setGpu(e.target.checked)} />
          The machine has an NVIDIA GPU
        </label>
        <p className="tiny muted" style={{ margin: 0 }}>
          {gpu
            ? "With a GPU it uses the large-v3 model (more accurate, about 4 GB of graphics memory); the machine needs the NVIDIA driver, the NVIDIA Container Toolkit and its CDI spec (sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml)."
            : "It uses the CPU and the small model, about two to four times faster than real time on a recent machine."}{" "}
          Build the image once in the RecallSpring repository: <code>{buildCommand(gpu)}</code>
        </p>
        <pre className="template">{cmd}</pre>
        <div className="row" style={{ gap: 8 }}>
          <CopyButton text={cmd} label="Copy the command" />
          <button type="button" className="btn small" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    );
  }
  return (
    <form className="row" style={{ gap: 8, alignItems: "end", flexWrap: "wrap" }} onSubmit={submit}>
      <label className="field" style={{ minWidth: 220 }}>
        <span className="small">Name</span>
        <input value={name} maxLength={60} placeholder="e.g. desktop-gpu" onChange={(e) => setName(e.target.value)} autoFocus />
      </label>
      <button type="submit" className="btn small primary" disabled={!name.trim() || add.isPending}>
        Add
      </button>
      <button type="button" className="btn small" onClick={onClose}>
        Cancel
      </button>
      {add.error != null && <ErrorNote error={add.error} />}
    </form>
  );
}
