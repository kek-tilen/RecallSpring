import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { get } from "../api";
import { browserError } from "../passkey";
import type { SignInView } from "../types";
import { SecondCode, secondCodeReady } from "./SecondCode";
import { confirmWithPasskey, confirmWithPassword, passkeyHere, signInKey } from "./SignInRows";
import { ErrorNote, Modal } from "./ui";

/**
 * A dialog for something that needs "Confirm it is you" every time (deleting an account, giving control of one): the
 * password, with a code when two-step sign-in is on, or a passkey. The action runs only after that went through.
 */
export function ConfirmedForm({ title, ready, button, danger, passwordLabel = "Your password", note, children, action, onClose }: {
  title: string;
  /** Everything above the password is filled in. */
  ready: boolean;
  /** The button, and what it says while the action runs. */
  button: [string, string];
  danger?: boolean;
  passwordLabel?: string;
  /** A small line under the password. */
  note?: string;
  children: ReactNode;
  action: () => Promise<void>;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const signIn = useQuery({ queryKey: signInKey, queryFn: () => get<SignInView>("/auth/passkeys") });
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const second = signIn.data?.second_step?.on ? signIn.data.second_step : null;
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function run(confirm: () => Promise<SignInView>) {
    setBusy(true);
    setError(null);
    try {
      qc.setQueryData(signInKey, await confirm());
      await action();
    } catch (e) {
      setError(browserError(e));
    } finally {
      setBusy(false);
    }
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (ready && password) void run(() => confirmWithPassword(password, second ? code : ""));
  }
  return (
    <Modal open title={title} onClose={onClose}>
      <form className="stack" style={{ gap: 12 }} onSubmit={submit}>
        {children}
        <label className="field">
          {passwordLabel}
          <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {second && <SecondCode ways={{ app: !!second.app_added_at }} code={code} setCode={setCode} />}
        {passkeyHere(signIn.data) && (
          <p className="small" style={{ margin: 0 }}>
            Or{" "}
            <button type="button" className="btn small" disabled={!ready || busy} onClick={() => void run(confirmWithPasskey)}>
              confirm with a passkey
            </button>
          </p>
        )}
        {note && (
          <p className="tiny muted" style={{ margin: 0 }}>
            {note}
          </p>
        )}
        {error != null && <ErrorNote error={error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className={danger ? "btn danger" : "btn primary"} disabled={!ready || !password || (!!second && !secondCodeReady(code)) || busy}>
            {busy ? button[1] : button[0]}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Whether what was typed is the account's sign-in name (case and outer spaces do not matter). */
export function nameMatches(typed: string, username: string): boolean {
  return typed.trim().toLowerCase() === username.toLowerCase();
}
