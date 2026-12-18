import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router";
import { get, request } from "../api";
import { bytes } from "../format";
import { browserError } from "../passkey";
import { useSession } from "../queries";
import type { SignInView, SpaceUsage } from "../types";
import { SecondCode, secondCodeReady } from "./SecondCode";
import { confirmWithPasskey, confirmWithPassword, passkeyHere, signInKey } from "./SignInRows";
import { ErrorNote, Modal } from "./ui";

/**
 * Removing for good and the space allowance (ADR-016 §2 and §3, 2026-12-07). Never offered to an assistant: these
 * dialogs are the only way in, and each asks for something typed.
 */

/** "up to 5 weeks": how long the server's backups keep a copy. */
export function backupNote(days: number | null | undefined): string | null {
  if (!days) return null;
  const span = days <= 13 ? `${days} days` : days < 60 ? `${Math.round(days / 7)} weeks` : `${Math.round(days / 30)} months`;
  return `The server's backups keep a copy until they expire (up to ${span}), then it is gone everywhere.`;
}

/** Delete now (2026-12-08): the learner cannot undo it; only the operator can, from a backup, and only on request. */
export function deleteNowNote(days: number | null | undefined): string {
  if (!days) return "This server makes no backups, so it is gone everywhere.";
  const span = days <= 13 ? `${days} days` : days < 60 ? `${Math.round(days / 7)} weeks` : `${Math.round(days / 30)} months`;
  return `Backups keep a copy for up to ${span}; the operator can restore from them only if you ask.`;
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
          <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} data-autofocus />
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

/**
 * Delete an account: the learner's own (Account & system) or, for the operator, a learner's (Settings › Server).
 * Asks for the account's sign-in name and for the password (or a passkey) of whoever is signed in.
 */
export function DeleteAccountDialog({
  open,
  account,
  own,
  onClose,
  onDeleted,
}: {
  open: boolean;
  account: { id?: string; username: string };
  own: boolean;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const signIn = useQuery({ queryKey: signInKey, queryFn: () => get<SignInView>("/auth/passkeys"), enabled: open });
  const [typed, setTyped] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const second = signIn.data?.second_step?.on ? signIn.data.second_step : null;
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const nameOk = typed.trim().toLowerCase() === account.username.toLowerCase();
  const close = () => {
    setTyped("");
    setPassword("");
    setCode("");
    setError(null);
    onClose();
  };
  async function run(confirm: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await confirm();
      const path = own ? "/settings/account/delete" : `/server/accounts/${account.id}/delete`;
      await request<void>(path, { method: "POST", json: { username: typed.trim() } });
      setTyped("");
      setPassword("");
      onDeleted();
    } catch (e) {
      setError(browserError(e));
    } finally {
      setBusy(false);
    }
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (nameOk && password) void run(() => confirmWithPassword(password, second ? code : ""));
  }
  return (
    <Modal open={open} title={own ? "Delete your account?" : `Delete the account ${account.username}?`} onClose={close}>
      <form className="stack" style={{ gap: 12 }} onSubmit={submit}>
        <div className="small stack" style={{ gap: 8 }}>
          {own ? (
            <>
              <p style={{ margin: 0 }}>
                <strong>This cannot be undone.</strong> At once you are signed out everywhere and your assistants are disconnected. Within 24
                hours everything of yours is removed: courses, files, notes, answers, grades, chats, exams and history.
              </p>
              <p style={{ margin: 0 }}>
                Want a copy first? <Link to="/settings#export" onClick={close}>Export my data</Link> (one ZIP with everything).
              </p>
            </>
          ) : (
            <p style={{ margin: 0 }}>
              <strong>This cannot be undone.</strong> They are signed out at once and their assistants are disconnected. Within 24 hours
              everything of theirs is removed: courses, files, notes, answers, grades, chats, exams and history.
            </p>
          )}
        </div>
        <label className="field">
          Type {own ? "your" : "their"} sign-in name <strong>{account.username}</strong>
          <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} data-autofocus />
        </label>
        <label className="field">
          {own ? "Password" : "Your password"}
          <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {second && <SecondCode ways={{ app: !!second.app_added_at }} code={code} setCode={setCode} />}
        {passkeyHere(signIn.data) && (
          <p className="small" style={{ margin: 0 }}>
            Or{" "}
            <button type="button" className="btn small" disabled={!nameOk || busy} onClick={() => void run(confirmWithPasskey)}>
              confirm with a passkey
            </button>
          </p>
        )}
        <p className="tiny muted" style={{ margin: 0 }}>
          The server's backups keep a copy until they expire. The audit keeps only that an account was deleted, and when.
        </p>
        {error != null && <ErrorNote error={error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="btn danger" disabled={!nameOk || !password || (!!second && !secondCodeReady(code)) || busy}>
            {busy ? "Deleting…" : own ? "Delete my account" : "Delete account"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export function DeleteMyAccountRow() {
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
      <DeleteAccountDialog
        open={open}
        account={{ username: user.username }}
        own
        onClose={() => setOpen(false)}
        onDeleted={() => {
          // A full load: nothing of the deleted account stays in this tab's memory.
          qc.clear();
          window.location.replace("/login?account=deleted");
        }}
      />
    </div>
  );
}
