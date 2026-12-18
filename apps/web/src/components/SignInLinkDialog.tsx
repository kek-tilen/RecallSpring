import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { get, request } from "../api";
import { browserError } from "../passkey";
import type { ServerAccount, SignInView } from "../types";
import { SecondCode, secondCodeReady } from "./SecondCode";
import { confirmWithPasskey, confirmWithPassword, passkeyHere, signInKey } from "./SignInRows";
import { ErrorNote, Modal } from "./ui";

const CHECKS = [
  ["in_person", "In person"],
  ["known_channel", "Through a contact I already had for them"],
  ["other", "Another way"],
] as const;

/**
 * Before a sign-in link is made (ADR-016 §1, 2026-12-18): it gives control of the learner's account, so the operator
 * says how they know the request came from the learner and confirms it is them, like before deleting an account.
 */
export function SignInLinkDialog({ account, onClose, onMade }: { account: ServerAccount; onClose: () => void; onMade: (code: string) => void }) {
  const qc = useQueryClient();
  const signIn = useQuery({ queryKey: signInKey, queryFn: () => get<SignInView>("/auth/passkeys") });
  const [checked, setChecked] = useState<string | null>(null);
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
      const r = await request<{ code: string | null }>(`/server/accounts/${account.id}/sign-in-link`, { method: "POST", json: { checked } });
      if (r.code) onMade(r.code);
      else onClose();
    } catch (e) {
      setError(browserError(e));
    } finally {
      setBusy(false);
    }
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (checked && password) void run(() => confirmWithPassword(password, second ? code : ""));
  }
  return (
    <Modal open title={`Make a sign-in link for ${account.username}?`} onClose={onClose}>
      <form className="stack" style={{ gap: 12 }} onSubmit={submit}>
        <p className="small" style={{ margin: 0 }}>
          For when they forgot their password. Whoever opens the link can sign in as {account.username}, so first make sure the request came
          from them. They see in RecallSpring that you made it, and can cancel it.
        </p>
        <fieldset className="plain-fieldset">
          <legend>How did you check it is them?</legend>
          {CHECKS.map(([value, label]) => (
            <label key={value} className="row small" style={{ gap: 8 }}>
              <input type="radio" name="checked" value={value} checked={checked === value} onChange={() => setChecked(value)} />
              {label}
            </label>
          ))}
        </fieldset>
        <label className="field">
          Your password
          <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {second && <SecondCode ways={{ app: !!second.app_added_at }} code={code} setCode={setCode} />}
        {passkeyHere(signIn.data) && (
          <p className="small" style={{ margin: 0 }}>
            Or{" "}
            <button type="button" className="btn small" disabled={!checked || busy} onClick={() => void run(confirmWithPasskey)}>
              confirm with a passkey
            </button>
          </p>
        )}
        {error != null && <ErrorNote error={error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={!checked || !password || (!!second && !secondCodeReady(code)) || busy}>
            {busy ? "Making…" : "Make the link"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
