import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { request } from "../api";
import { dateTime } from "../format";
import type { AccountNotice, SignInView } from "../types";
import { OpensAccount } from "./OpensAccount";
import { signInKey } from "./SignInRows";
import { ErrorNote } from "./ui";

/**
 * Settings › Sign-in: somebody else can set, or set, this account's password (ADR-016 §1, 2026-12-18). The learner can
 * stop the operator's link while it waits; closing a notice hides it here and on Today, History keeps it.
 */
export function AccountNotices({ notices }: { notices: AccountNotice[] }) {
  const [cancelled, setCancelled] = useState<"link" | "removal" | null>(null);
  if (notices.length === 0 && !cancelled) return null;
  return (
    <div className="stack" style={{ gap: 10, marginBottom: 12 }}>
      {cancelled && (
        <div className="notice small" role="status">
          {cancelled === "link" ? "The link no longer works and your password stays as it was." : "Two-step sign-in stays on."} Tell the operator of this server that you did not
          ask for it.
        </div>
      )}
      {notices.map((n) => (
        <Notice key={n.id} n={n} onCancelled={setCancelled} />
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
  removal_waiting: "The operator is turning off two-step sign-in for your account",
  removal_done: "Two-step sign-in was turned off by the operator",
};

function Notice({ n, onCancelled }: { n: AccountNotice; onCancelled: (what: "link" | "removal") => void }) {
  const qc = useQueryClient();
  const act = useMutation({
    mutationFn: (what: "close" | "cancel-link" | "stop-removal") => request<SignInView>(`/auth/notices/${n.id}/${what}`, { method: "POST" }),
    onSuccess: (v, what) => {
      if (what !== "close") onCancelled(what === "cancel-link" ? "link" : "removal");
      qc.setQueryData(signInKey, v);
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
    },
    // Someone was quicker (the link was just used): show what is true now.
    onError: () => void qc.invalidateQueries({ queryKey: signInKey }),
  });
  const waiting = n.state === "waiting";
  const removing = n.state === "removal_waiting";
  return (
    <section className="notice warn small stack" style={{ gap: 8 }} aria-labelledby={`notice-${n.id}`}>
      <h3 id={`notice-${n.id}`} className="settings-row-title" style={{ fontWeight: 600 }}>
        {TITLE[n.state]}
      </h3>
      <p style={{ margin: 0 }}>
        {dateTime(n.at)}
        {waiting && n.expires_at && ` · works once, until ${dateTime(n.expires_at)}`}
        {removing && n.expires_at && ` · happens on ${dateTime(n.expires_at)}`}
        {n.checked && ` · the operator's check that it was you: ${n.checked}`}
      </p>
      {waiting ? (
        <p style={{ margin: 0 }}>Whoever opens the link can sign in as you. If you did not ask for it, cancel it.</p>
      ) : removing ? (
        <p style={{ margin: 0 }}>
          They were told that you lost your app, passkeys and recovery codes. After that your password alone opens your account and everyone is
          signed out. If you did not ask for it, or you found a recovery code, stop it.
        </p>
      ) : n.state === "removal_done" ? (
        <>
          <p style={{ margin: 0 }}>Your password alone opens your account now. Turn two-step sign-in on again below.</p>
          <OpensAccount lead="These also open your account. Remove what you lost or do not know." none="No passkeys or assistants' tokens open your account." />
        </>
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
        {removing && (
          <button type="button" className="btn small danger" disabled={act.isPending} onClick={() => act.mutate("stop-removal")}>
            Stop it
          </button>
        )}
        <button type="button" className="btn small" disabled={act.isPending} onClick={() => act.mutate("close")}>
          {waiting || removing ? "I asked for it" : n.state === "put_back" || n.state === "removal_done" ? "Close" : "It was me"}
        </button>
      </div>
    </section>
  );
}
