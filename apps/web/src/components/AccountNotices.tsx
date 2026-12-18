import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { request } from "../api";
import { dateTime } from "../format";
import type { AccountNotice, SignInView } from "../types";
import { signInKey } from "./SignInRows";
import { ErrorNote } from "./ui";

/**
 * Settings › Sign-in: somebody else can set, or set, this account's password (ADR-016 §1, 2026-12-18). The learner can
 * stop the operator's link while it waits; closing a notice hides it here and on Today, History keeps it.
 */
export function AccountNotices({ notices }: { notices: AccountNotice[] }) {
  const [cancelled, setCancelled] = useState(false);
  if (notices.length === 0 && !cancelled) return null;
  return (
    <div className="stack" style={{ gap: 10, marginBottom: 12 }}>
      {cancelled && (
        <div className="notice small" role="status">
          The link no longer works and your password stays as it was. Tell the operator of this server that you did not ask for it.
        </div>
      )}
      {notices.map((n) => (
        <Notice key={n.id} n={n} onCancelled={() => setCancelled(true)} />
      ))}
    </div>
  );
}

const TITLE: Record<AccountNotice["state"], string> = {
  waiting: "The operator made a link that can set a new password for your account",
  used: "Your password was set with a link from the operator",
  reset: "Your password was reset on the server",
  emailed: "Your password was set with a link sent to your email address",
  put_back: "Your earlier email address was put back",
  second_step_on: "Two-step sign-in was turned on",
  second_step_off: "Two-step sign-in was turned off",
  second_step_app: "Your authenticator app was added, replaced or removed",
  second_step_codes: "New recovery codes were made",
  second_step_used: "A recovery code was used to open your account",
  second_step_guess: "Someone with your password typed wrong sign-in codes",
};

function Notice({ n, onCancelled }: { n: AccountNotice; onCancelled: () => void }) {
  const qc = useQueryClient();
  const act = useMutation({
    mutationFn: (what: "close" | "cancel-link") => request<SignInView>(`/auth/notices/${n.id}/${what}`, { method: "POST" }),
    onSuccess: (v, what) => {
      if (what === "cancel-link") onCancelled();
      qc.setQueryData(signInKey, v);
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
    },
    // Someone was quicker (the link was just used): show what is true now.
    onError: () => void qc.invalidateQueries({ queryKey: signInKey }),
  });
  const waiting = n.state === "waiting";
  return (
    <section className="notice warn small stack" style={{ gap: 8 }} aria-labelledby={`notice-${n.id}`}>
      <h3 id={`notice-${n.id}`} className="settings-row-title" style={{ fontWeight: 600 }}>
        {TITLE[n.state]}
      </h3>
      <p style={{ margin: 0 }}>
        {dateTime(n.at)}
        {waiting && n.expires_at && ` · works once, until ${dateTime(n.expires_at)}`}
        {n.checked && ` · the operator's check that it was you: ${n.checked}`}
      </p>
      {waiting ? (
        <p style={{ margin: 0 }}>Whoever opens the link can sign in as you. If you did not ask for it, cancel it.</p>
      ) : n.state === "put_back" ? (
        <p style={{ margin: 0 }}>
          Someone used the link in the message to that mailbox. If it was you, confirm the address below and change your password. If not, someone
          else may be reading the mailbox: set another address below. Until then a forgotten password cannot be replaced by email.
        </p>
      ) : n.state === "second_step_guess" ? (
        <p style={{ margin: 0 }}>
          They did not get in. If it was not you, they know your password: change it below. If it was you, check that your phone sets its time
          automatically.
        </p>
      ) : n.state.startsWith("second_step_") ? (
        <p style={{ margin: 0 }}>
          If that was not you, someone was in your account: change the password below, look through Two-step sign-in and your passkeys, make
          new recovery codes, and tell the operator. Their contact is in Data &amp; backups › Privacy.
        </p>
      ) : (
        <p style={{ margin: 0 }}>
          If that was not you, someone else may know your password: change it below, remove passkeys and connections you do not know, and
          tell the operator. Their contact is in Data &amp; backups › Privacy.
        </p>
      )}
      {act.error && <ErrorNote error={act.error} />}
      <div className="row">
        {waiting && (
          <button type="button" className="btn small danger" disabled={act.isPending} onClick={() => act.mutate("cancel-link")}>
            Cancel the link
          </button>
        )}
        <button type="button" className="btn small" disabled={act.isPending} onClick={() => act.mutate("close")}>
          {waiting ? "I asked for it" : n.state === "put_back" ? "Close" : "It was me"}
        </button>
      </div>
    </section>
  );
}
