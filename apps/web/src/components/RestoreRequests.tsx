import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { request } from "../api";
import { dateLabel, dateTime, daysFromToday, timeOnly } from "../format";
import type { AlertSettings, MyRestoreRequests, OperatorRestoreRequests, RestoreRequest } from "../types";
import { CopyButton } from "./Copy";
import { Async, Card, ErrorNote, Modal } from "./ui";

/**
 * Restore from a backup on request, and alerts to the operator's phone (2026-12-08). The learner only asks: encrypted
 * backups open only with the operator's recovery key, so the operator restores by hand with `recallspring
 * restore-learner` on the server. A restore fills in what is missing, never replaces newer work. Never offered to an
 * assistant.
 */

export const myRestoreKey = ["restore-requests"] as const;
export const operatorRestoreKey = ["server", "restore-requests"] as const;
const ALERTS = ["server", "alerts"] as const;

const STATUS: Record<RestoreRequest["status"], [string, string]> = {
  sent: ["Sent", "chip warn"],
  in_progress: ["In progress", "chip warn"],
  done: ["Done", "chip good"],
  not_possible: ["Not possible", "chip bad"],
  withdrawn: ["Withdrawn", "chip"],
};

function what(r: RestoreRequest): string {
  return r.scope === "course" ? `${r.course_name ?? "A course"} · one course` : "Everything that is missing";
}

function sentAt(iso: string): string {
  return daysFromToday(iso) === 0 ? `today ${timeOnly(iso)}` : dateLabel(iso);
}

function weeks(days: number | null): string {
  if (!days) return "a few weeks";
  return days <= 13 ? `${days} days` : `${Math.round(days / 7)} weeks`;
}

/** Sent → In progress → Done, with the current one marked. */
function Progress({ status }: { status: RestoreRequest["status"] }) {
  const steps: [RestoreRequest["status"], string][] = [
    ["sent", "Sent"],
    ["in_progress", "In progress"],
    ["done", "Done"],
  ];
  const at = steps.findIndex(([s]) => s === status);
  return (
    <ol className="restore-progress tiny" aria-label="Progress of the request">
      {steps.map(([s, label], i) => (
        <li key={s} aria-current={s === status ? "step" : undefined} className={i <= at ? "reached" : undefined}>
          {label}
        </li>
      ))}
    </ol>
  );
}

// ---------------------------------------------------------------- the learner

/** Settings › Data & backups: the row under Recently deleted. The operator restores with the command instead. */
export function RestoreFromBackupRow({ operator, asking, setAsking }: { operator: boolean; asking: boolean; setAsking: (on: boolean) => void }) {
  const q = useQuery({ queryKey: myRestoreKey, queryFn: () => request<MyRestoreRequests>("/settings/restore-requests"), enabled: !operator });
  if (operator) {
    return (
      <div className="settings-row" id="restore-from-backup">
        <span>
          <h3 className="settings-row-title">Restore from a backup</h3>
          <span className="small muted">
            You are the operator: restore what is gone for good with <code>recallspring restore-learner</code> on the server (see
            docs/restore-from-backup.md). Learners' requests appear in <Link to={{ hash: "server" }}>Settings › Server</Link>.
          </span>
        </span>
      </div>
    );
  }
  const data = q.data;
  const days = data?.backup_days ?? null;
  const closed = (data?.items ?? []).filter((r) => r.status === "done" || r.status === "not_possible");
  return (
    <div id="restore-from-backup">
      <div className="settings-row">
        <span>
          <h3 className="settings-row-title">Restore from a backup</h3>
          <span className="small muted">
            {q.isError
              ? "Could not load your requests"
              : days === null && data
                ? "This server makes no backups, so nothing that is gone for good can come back."
                : `The server keeps backups for about ${weeks(days)}. The operator can bring back a course, or everything, that is no longer in Recently deleted.`}
          </span>
        </span>
        {data && !data.open && days !== null ? (
          <button type="button" className="btn small" onClick={() => setAsking(true)}>
            Ask the operator…
          </button>
        ) : (
          <span />
        )}
      </div>
      {data?.open && <OpenRequest r={data.open} />}
      {closed.map((r) => (
        <ClosedRequest key={r.id} r={r} />
      ))}
      <AskDialog open={asking} onClose={() => setAsking(false)} />
    </div>
  );
}

function OpenRequest({ r }: { r: RestoreRequest }) {
  const qc = useQueryClient();
  const withdraw = useMutation({
    mutationFn: () => request<MyRestoreRequests>(`/settings/restore-requests/${r.id}/withdraw`, { method: "POST" }),
    onSuccess: (d) => qc.setQueryData(myRestoreKey, d),
  });
  const [label, chip] = STATUS[r.status];
  return (
    <div className="assistant-steps stack restore-request" style={{ gap: 6 }} aria-label="Your request">
      <div className="row" style={{ justifyContent: "space-between", gap: 8 }}>
        <span>
          <strong>{what(r)}</strong> <span className="small muted">· sent {sentAt(r.created_at)}</span>
        </span>
        <span className={chip}>{label}</span>
      </div>
      <Progress status={r.status} />
      <p className="small muted" style={{ margin: 0 }}>
        {r.status === "sent"
          ? "The operator has been told. You can keep studying meanwhile; nothing changes until they restore it."
          : "The operator is working on it. You can keep studying meanwhile."}
      </p>
      {withdraw.error && <ErrorNote error={withdraw.error} />}
      {r.status === "sent" && (
        <div>
          <button type="button" className="btn small ghost" disabled={withdraw.isPending} onClick={() => withdraw.mutate()}>
            Withdraw request
          </button>
        </div>
      )}
    </div>
  );
}

function ClosedRequest({ r }: { r: RestoreRequest }) {
  const qc = useQueryClient();
  const dismiss = useMutation({
    mutationFn: () => request<MyRestoreRequests>(`/settings/restore-requests/${r.id}/dismiss`, { method: "POST" }),
    onSuccess: (d) => qc.setQueryData(myRestoreKey, d),
  });
  const [label, chip] = STATUS[r.status];
  return (
    <div className="assistant-steps stack restore-request" style={{ gap: 6 }}>
      <div className="row" style={{ justifyContent: "space-between", gap: 8 }}>
        <span>
          <strong>{what(r)}</strong> <span className="small muted">· sent {sentAt(r.created_at)}</span>
        </span>
        <span className={chip}>{label}</span>
      </div>
      {r.status === "done" ? (
        <p className="small" style={{ margin: 0 }}>
          Restored: {r.result_text} <Link to="/courses">Open your courses</Link>
        </p>
      ) : (
        <p className="small" style={{ margin: 0 }}>
          From the operator: “{r.operator_note}”
        </p>
      )}
      {dismiss.error && <ErrorNote error={dismiss.error} />}
      <div>
        <button type="button" className="btn small ghost" disabled={dismiss.isPending} onClick={() => dismiss.mutate()}>
          Dismiss
        </button>
      </div>
    </div>
  );
}

const NOTE_MAX = 500;

function AskDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const [scope, setScope] = useState<"course" | "everything">("course");
  const [name, setName] = useState("");
  const [when, setWhen] = useState("");
  const [note, setNote] = useState("");
  const [onPurpose, setOnPurpose] = useState(false);
  const ask = useMutation({
    mutationFn: () =>
      request<MyRestoreRequests>("/settings/restore-requests", {
        method: "POST",
        json: {
          scope,
          course_name: scope === "course" ? name.trim() : null,
          when: when.trim() || null,
          note: note.trim() || null,
          deleted_on_purpose: onPurpose,
        },
      }),
    onSuccess: (d) => {
      qc.setQueryData(myRestoreKey, d);
      close();
    },
  });
  function close() {
    setScope("course");
    setName("");
    setWhen("");
    setNote("");
    setOnPurpose(false);
    ask.reset();
    onClose();
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    ask.mutate();
  }
  const ready = scope === "everything" || name.trim().length > 0;
  return (
    <Modal open={open} title="Ask the operator to restore from a backup" onClose={close}>
      <form className="stack" onSubmit={submit}>
        <fieldset className="stack" style={{ gap: 6, border: 0, padding: 0, margin: 0 }}>
          <legend className="sr-only">What to restore</legend>
          <label>
            <input type="radio" name="restore-scope" checked={scope === "course"} onChange={() => setScope("course")} /> <strong>One course</strong>{" "}
            <span className="small muted">Brought back next to what you have now.</span>
          </label>
          <label>
            <input type="radio" name="restore-scope" checked={scope === "everything"} onChange={() => setScope("everything")} />{" "}
            <strong>Everything that is missing</strong>{" "}
            <span className="small muted">Every course, note, file and answer that a backup has and your account no longer has.</span>
          </label>
        </fieldset>
        {scope === "course" && (
          <label className="field">
            Name of the course <span className="muted small">(as you remember it; it does not have to be exact)</span>
            <input type="text" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} autoFocus />
          </label>
        )}
        <label className="field">
          Roughly when was it still there? <span className="muted small">(optional)</span>
          <input type="text" value={when} onChange={(e) => setWhen(e.target.value)} maxLength={100} placeholder="e.g. end of November" />
        </label>
        <label className="field">
          Anything the operator should know <span className="muted small">(optional)</span>
          <textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={NOTE_MAX} rows={3} />
          <span className="tiny muted">
            {note.length} / {NOTE_MAX}
          </span>
        </label>
        <label className="small">
          <input type="checkbox" checked={onPurpose} onChange={(e) => setOnPurpose(e.target.checked)} /> I removed it myself with Delete now
        </label>
        <div className="notice small">
          {onPurpose
            ? "What you removed with Delete now comes back only if the operator agrees to it. "
            : "What you removed with Delete now, or by deleting your account, does not come back. "}
          The operator restores by hand: this can take a few days. Nothing you have now is changed or replaced.
        </div>
        {ask.error && <ErrorNote error={ask.error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={!ready || ask.isPending}>
            {ask.isPending ? "Sending…" : "Send request"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

// ---------------------------------------------------------------- the operator

/** How many requests wait (for the Server badge in the Settings contents). */
export function useWaitingRestores(operator: boolean): number {
  const q = useQuery({
    queryKey: operatorRestoreKey,
    queryFn: () => request<OperatorRestoreRequests>("/server/restore-requests"),
    enabled: operator,
  });
  return q.data?.waiting ?? 0;
}

export function ServerRestoreRequests() {
  const q = useQuery({ queryKey: operatorRestoreKey, queryFn: () => request<OperatorRestoreRequests>("/server/restore-requests") });
  return (
    <Card
      title="Restore requests"
      id="restore-requests"
      level={3}
      meta={q.data ? `${q.data.waiting} waiting · learners ask here when something is gone for good` : undefined}
    >
      <Async q={q}>
        {(d) =>
          d.items.length === 0 ? (
            <p className="small muted" style={{ margin: 0 }}>
              No requests. A learner asks here when something is gone for good from Recently deleted.
            </p>
          ) : (
            <ul className="list stack" style={{ gap: 10 }} aria-label="Restore requests">
              {d.items.map((r) => (
                <OperatorRequest key={r.id} r={r} />
              ))}
            </ul>
          )
        }
      </Async>
    </Card>
  );
}

function OperatorRequest({ r }: { r: RestoreRequest }) {
  const qc = useQueryClient();
  const [closing, setClosing] = useState(false);
  const [why, setWhy] = useState("");
  const done = (d: OperatorRestoreRequests) => qc.setQueryData(operatorRestoreKey, d);
  const start = useMutation({
    mutationFn: () => request<OperatorRestoreRequests>(`/server/restore-requests/${r.id}/in-progress`, { method: "POST" }),
    onSuccess: done,
  });
  const notPossible = useMutation({
    mutationFn: () => request<OperatorRestoreRequests>(`/server/restore-requests/${r.id}/not-possible`, { method: "POST", json: { note: why.trim() } }),
    onSuccess: (d) => {
      done(d);
      setClosing(false);
      setWhy("");
    },
  });
  const open = r.status === "sent" || r.status === "in_progress";
  const [label, chip] = STATUS[r.status];
  const head = [r.username, r.scope === "course" ? `one course: ${r.course_name ?? ""}` : "everything missing"];
  const meta = open ? `sent ${sentAt(r.created_at)}` : r.closed_at ? `closed ${dateLabel(r.closed_at)}` : "";
  const remote = `ssh server '${r.command ?? ""}' < recovery-key.txt`;
  return (
    <li className="stack restore-request" style={{ gap: 6 }}>
      <div className="row" style={{ justifyContent: "space-between", gap: 8 }}>
        <span style={{ minWidth: 0, overflowWrap: "anywhere" }}>
          <strong>{head.join(" · ")}</strong>{" "}
          <span className="small muted">
            · {meta}
            {r.when ? ` · “still there ${r.when}”` : ""}
            {r.deleted_on_purpose ? " · removed with Delete now" : ""}
          </span>
        </span>
        <span className={chip}>{label}</span>
      </div>
      {r.note && <p className="small" style={{ margin: 0 }}>“{r.note}”</p>}
      {!open && r.status === "done" && r.result_text && <p className="small muted" style={{ margin: 0 }}>{r.result_text}</p>}
      {!open && r.status === "not_possible" && <p className="small muted" style={{ margin: 0 }}>Told the learner: “{r.operator_note}”</p>}
      {open && r.command && (
        <>
          <div className="server-link">
            <span className="mono small">{r.command} &lt; recovery-key.txt</span>
            <CopyButton text={`${r.command} < recovery-key.txt`} />
          </div>
          <p className="tiny muted" style={{ margin: 0 }}>
            Run it on the server with the recovery key on stdin (from your own computer: <span className="mono">{remote}</span>). Without{" "}
            <span className="mono">--from</span> it only lists the backups that hold it; nothing is changed until <span className="mono">--apply</span>.
            {r.deleted_on_purpose ? " The learner says they removed it with Delete now: decide whether it should come back." : ""}
          </p>
          {(start.error || notPossible.error) && <ErrorNote error={start.error ?? notPossible.error} />}
          <div className="row" style={{ gap: 6 }}>
            {r.status === "sent" && (
              <button type="button" className="btn small" disabled={start.isPending} onClick={() => start.mutate()}>
                Mark in progress
              </button>
            )}
            <button type="button" className="btn small ghost" onClick={() => setClosing(true)}>
              Not possible…
            </button>
          </div>
        </>
      )}
      <Modal open={closing} title={`Not possible: tell ${r.username ?? "the learner"} why`} onClose={() => setClosing(false)}>
        <form
          className="stack"
          onSubmit={(e) => {
            e.preventDefault();
            notPossible.mutate();
          }}
        >
          <label className="field">
            Message to the learner
            <textarea value={why} onChange={(e) => setWhy(e.target.value)} maxLength={NOTE_MAX} rows={3} autoFocus />
          </label>
          {notPossible.error && <ErrorNote error={notPossible.error} />}
          <div className="row" style={{ justifyContent: "flex-end" }}>
            <button type="button" className="btn" onClick={() => setClosing(false)}>
              Cancel
            </button>
            <button type="submit" className="btn primary" disabled={!why.trim() || notPossible.isPending}>
              Close the request
            </button>
          </div>
        </form>
      </Modal>
    </li>
  );
}

/** Settings › Server › Alerts: a push to the operator's phone through ntfy or any webhook. */
export function ServerAlerts() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ALERTS, queryFn: () => request<AlertSettings>("/server/alerts") });
  const [replacing, setReplacing] = useState(false);
  const [url, setUrl] = useState("");
  const [tested, setTested] = useState<string | null>(null);
  const change = useMutation({
    mutationFn: (json: { url?: string; on?: Record<string, boolean>; remove?: boolean }) => request<AlertSettings>("/server/alerts", { method: "PUT", json }),
    onSuccess: (d) => {
      qc.setQueryData(ALERTS, d);
      setReplacing(false);
      setUrl("");
      setTested(null);
    },
  });
  const test = useMutation({
    mutationFn: () => request<AlertSettings & { sent: boolean }>("/server/alerts/test", { method: "POST" }),
    onSuccess: () => setTested(new Date().toISOString()),
  });
  return (
    <Card title="Alerts to your phone" id="alerts" level={3}>
      <Async q={q}>
        {(a) => (
          <div className="stack" style={{ gap: 10 }}>
            <p className="small muted" style={{ margin: 0 }}>
              A short push when something needs you. Works with ntfy (an app for Android and iOS) or any webhook.
            </p>
            {a.set && !replacing ? (
              <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                <span className="small">
                  Saved · ends …{a.ends_with}
                </span>
                <button type="button" className="btn small ghost" onClick={() => setReplacing(true)}>
                  Replace
                </button>
                <button type="button" className="btn small ghost" disabled={change.isPending} onClick={() => change.mutate({ remove: true })}>
                  Remove
                </button>
              </div>
            ) : (
              <form
                className="stack"
                style={{ gap: 6 }}
                onSubmit={(e) => {
                  e.preventDefault();
                  change.mutate({ url: url.trim() });
                }}
              >
                <label className="field">
                  ntfy topic or webhook address
                  <input type="password" autoComplete="off" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://ntfy.sh/…" maxLength={500} />
                </label>
                <span className="tiny muted">Use a long, random topic name: anyone who knows it can read the alerts. https only.</span>
                <div className="row" style={{ gap: 6 }}>
                  <button type="submit" className="btn small primary" disabled={!url.trim() || change.isPending}>
                    Save
                  </button>
                  {replacing && (
                    <button type="button" className="btn small" onClick={() => setReplacing(false)}>
                      Cancel
                    </button>
                  )}
                </div>
              </form>
            )}
            {change.error && <ErrorNote error={change.error} />}
            <fieldset className="stack" style={{ gap: 4, border: 0, padding: 0, margin: 0 }}>
              <legend className="small">Send an alert when</legend>
              {a.kinds.map((k) => (
                <label key={k.kind} className="small">
                  <input type="checkbox" checked={k.on} disabled={change.isPending} onChange={(e) => change.mutate({ on: { [k.kind]: e.target.checked } })} /> {k.label}
                </label>
              ))}
            </fieldset>
            {a.set && (
              <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                <button type="button" className="btn small" disabled={test.isPending} onClick={() => test.mutate()}>
                  Send a test
                </button>
                {tested && <span className="small" role="status">Test sent at {timeOnly(tested)}. Did it arrive on your phone?</span>}
              </div>
            )}
            {test.error && <ErrorNote error={test.error} />}
            <p className="tiny muted" style={{ margin: 0 }}>
              An alert never names a learner, a course or anything they wrote. The same alert is sent at most once an hour.
              {a.last_sent_at ? ` Last alert: ${dateTime(a.last_sent_at)}.` : ""} The address is kept like a password: never shown again.
            </p>
          </div>
        )}
      </Async>
    </Card>
  );
}
