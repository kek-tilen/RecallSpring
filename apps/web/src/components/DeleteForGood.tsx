import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router";
import { get, request } from "../api";
import { bytes } from "../format";
import { useSession } from "../queries";
import type { SpaceUsage } from "../types";
import { ConfirmedForm, nameMatches } from "./ConfirmedForm";
import { ErrorNote, Modal } from "./ui";

/**
 * Removing for good and the space allowance (ADR-016 §2 and §3, 2026-12-07). Never offered to an assistant: these
 * dialogs are the only way in, and each asks for something typed.
 */

/** "36 days" (2026-12-31: exact, as on the retention page; before, rounded to weeks). */
function span(days: number): string {
  return days < 60 ? `${days} days` : `${Math.round(days / 30)} months`;
}

/** How long any copy the server makes (its backups and the off-site one) can still hold what was removed. */
export function backupNote(days: number | null | undefined): string | null {
  if (!days) return null;
  return `The server's backups keep a copy until they expire, normally within ${span(days)}. Copies you keep yourself stay.`;
}

/** Delete now (2026-12-08): the learner cannot undo it; only the operator can, from a backup, and only on request. */
export function deleteNowNote(days: number | null | undefined): string {
  if (!days) return "This server makes no backups, so it is gone everywhere.";
  return `Backups keep a copy, normally for up to ${span(days)}; the operator can restore from them only if you ask.`;
}

/** A dialog that removes something for good once the learner types ``word``. */
export function TypedDeleteDialog({
  open,
  title,
  word,
  label,
  busy,
  error,
  confirmLabel = "Delete for good",
  children,
  onConfirm,
  onClose,
}: {
  open: boolean;
  title: string;
  /** What must be typed (case and outer spaces do not matter). */
  word: string;
  label: string;
  busy?: boolean;
  error?: unknown;
  confirmLabel?: string;
  children: ReactNode;
  onConfirm: (typed: string) => void;
  onClose: () => void;
}) {
  const [typed, setTyped] = useState("");
  const ok = typed.trim().toLowerCase() === word.toLowerCase();
  const close = () => {
    setTyped("");
    onClose();
  };
  function submit(e: FormEvent) {
    e.preventDefault();
    if (ok) onConfirm(typed.trim());
  }
  return (
    <Modal open={open} title={title} onClose={close}>
      <form className="stack" style={{ gap: 12 }} onSubmit={submit}>
        <div className="small stack" style={{ gap: 8 }}>
          {children}
        </div>
        <label className="field">
          {label}
          <input type="text" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} data-autofocus />
        </label>
        {error != null && <ErrorNote error={error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="btn danger" disabled={!ok || busy}>
            {busy ? "Deleting…" : confirmLabel}
          </button>
        </div>
      </form>
    </Modal>
  );
}

// ---------------------------------------------------------------- Your space

const KIND_LABEL: [keyof SpaceUsage["kinds"], string][] = [
  ["library", "Library"],
  ["deleted", "Recently deleted"],
  ["imports", "Imports waiting"],
  ["exports", "Exports to download"],
  ["derived", "Pages, waveforms, transcription"],
];

export const spaceKey = ["space"] as const;

export function YourSpaceRow() {
  const q = useQuery({ queryKey: spaceKey, queryFn: () => get<SpaceUsage>("/settings/space") });
  const [open, setOpen] = useState(false);
  const s = q.data;
  const share = s && s.allowance_bytes > 0 ? Math.min(1, s.used_bytes / s.allowance_bytes) : 0;
  const full = share >= 1;
  return (
    <div id="space">
      <div className="settings-row">
        <span>
          <h3 className="settings-row-title">Your space</h3>
          <span className={full ? "small warn-text" : "small muted"}>
            {q.isLoading
              ? "Loading…"
              : q.isError || !s
                ? "Could not load your space"
                : `${bytes(s.used_bytes)} of ${bytes(s.allowance_bytes)}${full ? " · full: new uploads wait until you free some" : ""}`}
          </span>
        </span>
        {s ? (
          <button type="button" className="btn small" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Close" : "Details"}
          </button>
        ) : (
          <span />
        )}
      </div>
      {s && (
        <div
          className="space-bar"
          role="meter"
          aria-label="Your space"
          aria-valuemin={0}
          aria-valuemax={s.allowance_bytes}
          aria-valuenow={Math.min(s.used_bytes, s.allowance_bytes)}
          aria-valuetext={`${bytes(s.used_bytes)} of ${bytes(s.allowance_bytes)}`}
        >
          {KIND_LABEL.map(([k]) =>
            s.kinds[k] > 0 ? (
              <span key={k} className={`space-seg space-${k}`} style={{ width: `${Math.min(100, (s.kinds[k] / Math.max(s.allowance_bytes, 1)) * 100)}%` }} />
            ) : null,
          )}
        </div>
      )}
      {s && open && (
        <div className="assistant-steps stack" style={{ gap: 8 }}>
          <ul className="space-legend small" aria-label="What takes your space">
            {KIND_LABEL.map(([k, label]) => (
              <li key={k}>
                <span className={`space-dot space-${k}`} aria-hidden="true" /> {label}: {bytes(s.kinds[k])}
              </li>
            ))}
          </ul>
          <p className="tiny muted" style={{ margin: 0 }}>
            Recently deleted counts until it is removed. To free space now: Delete now in Recently deleted, or delete or archive files you no
            longer need (archived files still count). Identical files count once. Over the allowance only new uploads, imports and
            transcriptions wait; studying, reviews and grading go on.
          </p>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- deleting an account

/** Delete my account: asks for the sign-in name, and for the password or a passkey. */
function DeleteMyAccountDialog({ username, leaving, onClose, onDeleted }: { username: string; leaving: boolean; onClose: () => void; onDeleted: () => void }) {
  const [typed, setTyped] = useState("");
  return (
    <ConfirmedForm
      title="Delete your account?"
      ready={nameMatches(typed, username)}
      button={["Delete my account", "Deleting…"]}
      danger
      passwordLabel="Password"
      note="The server's backups keep a copy until they expire. The audit keeps only that an account was deleted, and when."
      action={async () => {
        await request<void>("/settings/account/delete", { method: "POST", json: { username: typed.trim() } });
        onDeleted();
      }}
      onClose={onClose}
    >
      <div className="small stack" style={{ gap: 8 }}>
        <p style={{ margin: 0 }}>
          <strong>This cannot be undone.</strong> At once you are signed out everywhere and your assistants are disconnected. Within 24 hours
          everything of yours is removed: courses, files, notes, answers, grades, chats, exams and history.
        </p>
        <p style={{ margin: 0 }}>
          Want a copy first?{" "}
          {leaving ? (
            "Make an export and download it before you delete the account."
          ) : (
            <>
              <Link to="/settings#export" onClick={onClose}>
                Export my data
              </Link>{" "}
              (one ZIP with everything).
            </>
          )}
        </p>
      </div>
      <label className="field">
        <span>
          Type your sign-in name <strong>{username}</strong>
        </span>
        <input type="text" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} data-autofocus />
      </label>
    </ConfirmedForm>
  );
}

/** `leaving`: on the page of a suspended learner. */
export function DeleteMyAccountRow({ leaving = false }: { leaving?: boolean }) {
  const session = useSession();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const user = session.data?.user;
  if (!user) return null;
  if (user.operator) {
    return (
      <div className="settings-row" id="delete-account">
        <span>
          <h3 className="settings-row-title">Delete my account</h3>
          <span className="small muted">
            The operator's account runs this server and cannot be deleted here; its data goes with the server itself. Learners' accounts
            are deleted in Settings › Server.
          </span>
        </span>
        <span />
      </div>
    );
  }
  return (
    <div className="settings-row" id="delete-account">
      <span>
        <h3 className="settings-row-title">Delete my account</h3>
        <span className="small muted">Removes everything of yours from this RecallSpring.</span>
      </span>
      <button type="button" className="btn small danger" onClick={() => setOpen(true)}>
        Delete my account…
      </button>
      {open && (
        <DeleteMyAccountDialog
          username={user.username}
          leaving={leaving}
          onClose={() => setOpen(false)}
          onDeleted={() => {
            // A full load: nothing of the deleted account stays in this tab's memory.
            qc.clear();
            window.location.replace("/login?account=deleted");
          }}
        />
      )}
    </div>
  );
}
