import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { API, ApiError, get, request } from "../api";
import { bytes, dateLabel, dateTime, plural } from "../format";
import type { ExportItem, ExportPart, ExportView, SignInView } from "../types";
import { ConfirmItIsYou, confirmedNow, signInKey } from "./SignInRows";
import { ErrorNote } from "./ui";

/**
 * Settings › Data & backups › Export (services/exports.py). Everything is the default, with one button; Choose… opens
 * the courses and parts. Making and downloading one needs the password or a passkey (2026-12-20).
 */

const KEY = ["exports"] as const;
const ACTIVE = new Set(["queued", "running"]);

const FAILURES: Record<string, string> = {
  not_enough_space: "The server ran out of disk space while making it.",
  export_failed: "Something went wrong while making it. Try again.",
};

const DRIVE_FAILURES: Record<string, string> = {
  drive_revoked: "Your cloud folder no longer allows RecallSpring.",
  drive_no_room: "Not enough room in your cloud folder.",
  drive_busy: "A copy to your cloud folder was running.",
};

const PARTS: [ExportPart, string][] = [
  ["material", "Material, as you uploaded it"],
  ["notes", "Notes, cheat sheets and explanations"],
  ["answers", "Answers, grades, simulations and facts"],
  ["chats", "Chats"],
  ["activity", "Focus and History"],
  ["account", "Account: settings, connections, grading costs"],
];

function readyNow(c: ExportItem | null): boolean {
  return !!c && c.state === "ready" && !!c.expires_at && Date.parse(c.expires_at) > Date.now();
}

function summary(v: ExportView): string {
  const c = v.current;
  if (c && ACTIVE.has(c.state)) {
    const p = c.progress;
    return p?.total_files ? `Being made · ${p.done_files} of ${p.total_files} steps` : "Being made…";
  }
  if (c && readyNow(c) && c.destination === "drive" && c.error) return "Could not go to your cloud folder · ready to download instead";
  if (c && readyNow(c)) return `Ready · ${bytes(c.byte_size ?? 0)} · kept until ${dateTime(c.expires_at!)}`;
  if (c?.destination === "drive" && c.state === "expired" && c.finished_at && !c.error)
    return `Sent to your cloud folder · ${dateLabel(c.finished_at)} · in its Exports folder`;
  if (c?.state === "failed") return `The last export failed · ${FAILURES[c.error ?? ""] ?? "try again"}`;
  if (v.last_export_at) return `Everything of yours as plain files · last export ${dateLabel(v.last_export_at)}`;
  return "Never · everything of yours as a ZIP of plain files";
}

/** "Confirm it is you" in front of something: `ask(go)` runs `go` at once when that was done within 5 minutes. */
function useConfirm(why: string) {
  const qc = useQueryClient();
  const signIn = useQuery({ queryKey: signInKey, queryFn: () => get<SignInView>("/auth/passkeys") });
  const [asking, setAsking] = useState(false);
  const next = useRef<() => void>(() => undefined);
  return {
    asking,
    ready: !!signIn.data,
    ok: confirmedNow(signIn.data),
    ask(go: () => void) {
      next.current = go;
      setAsking(true);
    },
    form: asking && signIn.data && (
      <ConfirmItIsYou
        v={signIn.data}
        why={why}
        onCancel={() => setAsking(false)}
        onConfirmed={(v) => {
          qc.setQueryData(signInKey, v);
          setAsking(false);
          next.current();
        }}
      />
    ),
  };
}

/** `leaving`: on the page of a suspended learner, who has no Today that would tell them. */
export function ExportRow({ leaving = false }: { leaving?: boolean }) {
  const qc = useQueryClient();
  const view = useQuery({
    queryKey: KEY,
    queryFn: () => get<ExportView>("/exports"),
    refetchInterval: (q) => (q.state.data?.current && ACTIVE.has(q.state.data.current.state) ? 2000 : false),
  });
  const [open, setOpen] = useState(false);
  const [newOne, setNewOne] = useState(false);
  const v = view.data;
  const c = v?.current ?? null;
  const active = !!c && ACTIVE.has(c.state);
  const ready = readyNow(c);
  const panel = open || active;
  const set = (next: ExportView) => qc.setQueryData(KEY, next);

  const stop = useMutation({
    mutationFn: (id: string) => request<ExportView>(`/exports/${id}/cancel`, { method: "POST" }),
    onSuccess: set,
  });

  return (
    <div id="export">
      <div className="settings-row">
        <span style={{ minWidth: 0 }}>
          <h3 className="settings-row-title">Export</h3>
          <span className={`small ${c?.state === "failed" ? "warn-text" : "muted"}`}>{v ? summary(v) : view.error ? "Could not load." : "…"}</span>
        </span>
        {v && !active && (
          <button type="button" className="btn small" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Close" : ready ? "Download" : "Export"}
          </button>
        )}
      </div>
      {panel && v && (
        <div className="assistant-steps stack" style={{ gap: 10 }}>
          {active && c ? (
            <Running c={c} leaving={leaving} onStop={() => stop.mutate(c.id)} stopping={stop.isPending} />
          ) : ready && c && !newOne ? (
            <Ready c={c} keepHours={v.keep_hours} onNew={() => setNewOne(true)} onRemove={() => stop.mutate(c.id)} />
          ) : (
            <Choose
              v={v}
              onDone={() => setNewOne(false)}
              onCancel={() => {
                setNewOne(false);
                setOpen(false);
              }}
            />
          )}
          {stop.error && <ErrorNote error={stop.error} />}
        </div>
      )}
    </div>
  );
}

const EVERY = Object.fromEntries(PARTS.map(([p]) => [p, true])) as Record<ExportPart, boolean>;

function Choose({ v, onDone, onCancel }: { v: ExportView; onDone: () => void; onCancel: () => void }) {
  const qc = useQueryClient();
  const confirm = useConfirm("Before a copy of your data is made.");
  const [everything, setEverything] = useState(true);
  const [allCourses, setAllCourses] = useState(true);
  const [picked, setPicked] = useState<Set<string>>(() => new Set(v.courses.map((c) => c.id)));
  const [ticked, setTicked] = useState(EVERY);
  const [deleted, setDeleted] = useState(false);
  const [toDrive, setToDrive] = useState(!!v.drive);

  const whole = everything || allCourses;
  const parts = everything ? EVERY : whole ? ticked : { ...ticked, account: false }; // the account goes with everything only
  const withDeleted = whole && deleted;
  const chosen = whole ? v.courses : v.courses.filter((c) => picked.has(c.id));
  const sum = (of: "files" | "bytes" | "notes" | "answers") => chosen.reduce((n, c) => n + c[of], 0);
  const size = parts.material ? sum("bytes") + (withDeleted ? v.recently_deleted.bytes : 0) : 0;
  const about = [
    parts.material && plural(sum("files"), "file"),
    parts.notes && plural(sum("notes"), "note"),
    parts.answers && plural(sum("answers"), "answer"),
    parts.chats && whole && plural(v.chats, "chat"),
  ].filter(Boolean);

  const make = useMutation({
    mutationFn: () =>
      request<ExportView>("/exports", {
        method: "POST",
        json: { course_ids: whole ? null : [...picked], ...parts, deleted: withDeleted, destination: toDrive && v.drive ? "drive" : "download" },
      }),
    onSuccess: (next) => {
      qc.setQueryData(KEY, next);
      onDone();
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === "confirm_required") confirm.ask(() => make.mutate());
    },
  });
  const toggle = (id: string) => {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setPicked(next);
  };
  const nothing = !Object.values(parts).some(Boolean) || (!whole && chosen.length === 0);

  if (confirm.asking) return <>{confirm.form}</>;
  return (
    <>
      <div className="row" role="radiogroup" aria-label="What goes in">
        <label className="small">
          <input type="radio" name="export-what" checked={everything} onChange={() => setEverything(true)} /> Everything
        </label>
        <label className="small">
          <input type="radio" name="export-what" checked={!everything} onChange={() => setEverything(false)} /> Choose…
        </label>
      </div>
      {everything ? (
        <p className="small muted" style={{ margin: 0 }}>
          Your files, notes, answers and grades, simulations, chats, Focus, History and settings. Files you can open anywhere, and the same
          records for another program.
        </p>
      ) : (
        <>
          <fieldset className="plain-fieldset stack" style={{ gap: 6 }}>
            <legend className="small muted">Courses</legend>
            <div className="row" role="radiogroup" aria-label="Which courses">
              <label className="small">
                <input type="radio" name="export-courses" checked={allCourses} onChange={() => setAllCourses(true)} /> All {v.courses.length}
              </label>
              <label className="small">
                <input type="radio" name="export-courses" checked={!allCourses} onChange={() => setAllCourses(false)} /> Only some
              </label>
            </div>
            {!allCourses && (
              <ul className="export-courses" aria-label="Courses to export">
                {v.courses.map((c) => (
                  <li key={c.id}>
                    <label className="small">
                      <input type="checkbox" checked={picked.has(c.id)} onChange={() => toggle(c.id)} /> {c.title}
                    </label>
                  </li>
                ))}
              </ul>
            )}
          </fieldset>
          <fieldset className="plain-fieldset stack" style={{ gap: 4 }}>
            <legend className="small muted">Parts</legend>
            {PARTS.filter(([p]) => whole || p !== "account").map(([p, label]) => (
              <label key={p} className="small">
                <input type="checkbox" checked={ticked[p]} onChange={(e) => setTicked({ ...ticked, [p]: e.target.checked })} />{" "}
                {p === "activity" && !whole ? "Focus blocks of these courses" : p === "chats" && !whole ? "Chats of these courses" : label}
              </label>
            ))}
          </fieldset>
        </>
      )}
      {whole && v.recently_deleted.items > 0 && (
        <label className="small">
          <input type="checkbox" checked={deleted} onChange={(e) => setDeleted(e.target.checked)} /> Also what waits in Recently deleted (
          {plural(v.recently_deleted.items, "item")}
          {v.recently_deleted.bytes > 0 && `, ${bytes(v.recently_deleted.bytes)}`})
        </label>
      )}
      {v.drive && (
        <fieldset className="plain-fieldset stack" style={{ gap: 6 }}>
          <legend className="small muted">Where</legend>
          <div className="row" role="radiogroup" aria-label="Where the export goes">
            <label className="small">
              <input type="radio" name="export-where" checked={!toDrive} onChange={() => setToDrive(false)} /> Download a ZIP
            </label>
            <label className="small">
              <input type="radio" name="export-where" checked={toDrive} onChange={() => setToDrive(true)} /> To my cloud folder
            </label>
          </div>
        </fieldset>
      )}
      {about.length > 0 && (
        <p className="tiny muted" style={{ margin: 0 }} aria-live="polite">
          {size > 0 && `About ${bytes(size)} · `}
          {about.join(", ")}
        </p>
      )}
      {make.error && <ErrorNote error={make.error} />}
      <div className="row">
        <button
          type="button"
          className="btn primary small"
          disabled={nothing || make.isPending || !confirm.ready}
          onClick={() => (confirm.ok ? make.mutate() : confirm.ask(() => make.mutate()))}
        >
          {make.isPending ? "Starting…" : "Make the export"}
        </button>
        <button type="button" className="btn small" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </>
  );
}

function Running({ c, leaving, onStop, stopping }: { c: ExportItem; leaving: boolean; onStop: () => void; stopping: boolean }) {
  const p = c.progress;
  const pct = p?.total_files ? Math.round((100 * p.done_files) / p.total_files) : 0;
  return (
    <>
      <p className="small" style={{ margin: 0 }}>
        Putting it together. {leaving ? "You can close this page and come back for it later." : "You can leave this page; Today says when it is ready."}
      </p>
      <progress max={100} value={pct} aria-label="Export progress" style={{ width: "100%" }} />
      <p className="tiny muted" role="status" style={{ margin: 0 }}>
        {p?.total_files ? `${p.done_files} of ${p.total_files} steps` : "Starting…"}
      </p>
      <div className="row">
        <button type="button" className="btn small" onClick={onStop} disabled={stopping}>
          Stop
        </button>
      </div>
    </>
  );
}

function Ready({ c, keepHours, onNew, onRemove }: { c: ExportItem; keepHours: number; onNew: () => void; onRemove: () => void }) {
  const n = c.counts;
  const confirm = useConfirm("Before the copy of your data is downloaded.");
  const link = useRef<HTMLAnchorElement>(null);
  const passed = useRef(false); // confirmed a moment ago: the download goes ahead
  const missing = n?.missing_files ?? 0;
  const inside = n && [
    plural(n.files, "file"),
    plural(n.notes, "note"),
    plural(n.answers, "answer"),
    ...(n.simulations ? [plural(n.simulations, "simulation")] : []),
    ...(n.chats ? [plural(n.chats, "chat")] : []),
  ];
  return (
    <>
      <ul className="folder-checks">
        <li data-level="ok">
          <span aria-hidden="true">✓</span>
          <span>
            {c.file_name} · {bytes(c.byte_size ?? 0)}
          </span>
        </li>
        {inside && (
          <li data-level="ok">
            <span aria-hidden="true">✓</span>
            <span>{inside.join(", ")}</span>
          </li>
        )}
      </ul>
      {missing > 0 && (
        <p className="small warn-text" style={{ margin: 0 }}>
          {plural(missing, "file")} could not be found on the server and {missing === 1 ? "is" : "are"} not in it. README.txt names{" "}
          {missing === 1 ? "it" : "them"}; tell the operator.
        </p>
      )}
      {c.destination === "drive" && c.error && (
        <p className="small warn-text" style={{ margin: 0 }}>
          It could not go to your cloud folder: {DRIVE_FAILURES[c.error] ?? "It could not be reached."} Download it here instead.
        </p>
      )}
      <p className="notice small" style={{ margin: 0 }}>
        Kept here for {keepHours} hours, then deleted. It is not encrypted: store it where only you can open it.
      </p>
      {confirm.form}
      <div className="row" style={confirm.asking ? { display: "none" } : undefined}>
        <a
          ref={link}
          className="btn primary small"
          href={`${API}/exports/${c.id}/download`}
          download
          onClick={(e) => {
            if (confirm.ok || passed.current) {
              passed.current = false;
              return;
            }
            e.preventDefault();
            confirm.ask(() => {
              passed.current = true;
              link.current?.click();
            });
          }}
        >
          Download
        </a>
        <button type="button" className="btn small" onClick={onNew}>
          Make a new one
        </button>
        <button type="button" className="btn small" onClick={onRemove}>
          Delete it now
        </button>
      </div>
    </>
  );
}
