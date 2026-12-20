import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { request } from "../api";
import { dateLabel } from "../format";
import type { EmailView, SignInView } from "../types";
import { ConfirmItIsYou, confirmedNow, signInKey } from "./SignInRows";
import { ErrorNote } from "./ui";

/** A code as typed from a message: digits only, at most six. */
export function digits(raw: string): string {
  return raw.replace(/\D/g, "").slice(0, 6);
}

export function CodeField({ code, setCode, address, autoFocus = false }: { code: string; setCode: (v: string) => void; address: string; autoFocus?: boolean }) {
  return (
    <label className="field">
      Code from the message
      <input
        type="text"
        inputMode="numeric"
        autoComplete="one-time-code"
        className="mono"
        value={code}
        onChange={(e) => setCode(digits(e.target.value))}
        required
        minLength={6}
        autoFocus={autoFocus}
        style={{ maxWidth: 160 }}
      />
      <span className="hint" style={{ overflowWrap: "anywhere" }}>
        Sent to {address}. It works for 30 minutes; look in spam too.
      </span>
    </label>
  );
}

type Todo = { kind: "send"; address: string } | { kind: "remove" };

function summary(e: EmailView): string {
  if (e.address && e.put_back) return `${e.address} · waits for you to confirm it`;
  if (e.address) return `${e.address}${e.confirmed_at ? ` · confirmed ${dateLabel(e.confirmed_at)}` : ""}`;
  return e.required ? "None yet · needed to tell you about changes to your sign-in" : "None · optional, to tell you about changes to your sign-in";
}

/**
 * Settings › Sign-in › Email (ADR-016 §1, 2026-12-18). An address counts once the code sent to it was typed. Changing
 * or removing it needs the password or a passkey again; the old address is told and can undo it for 7 days.
 */
export function EmailRow({ v }: { v: SignInView }) {
  const e = v.email;
  const [open, setOpen] = useState(false);
  if (!e || (!e.offered && !e.address)) return null; // this RecallSpring sends no email
  return (
    <div id="email">
      <div className="settings-row">
        <span>
          <h3 className="settings-row-title">Email</h3>
          <span className="small muted" style={{ overflowWrap: "anywhere" }}>
            {summary(e)}
          </span>
        </span>
        <button type="button" className="btn small" aria-expanded={open} aria-label={open ? "Close email" : `${e.address ? "Change" : "Add"} email`} onClick={() => setOpen(!open)}>
          {open ? "Close" : e.address ? "Change" : "Add"}
        </button>
      </div>
      {e.put_back && !open && <PutBack v={v} />}
      {open && <ChangeEmail v={v} e={e} onDone={() => setOpen(false)} />}
    </div>
  );
}

/** The address came back from a message (2026-12-18): someone reading an old mailbox could have done it, so it gets no
 * link for a new password until a signed-in learner says it is theirs. */
function PutBack({ v }: { v: SignInView }) {
  const qc = useQueryClient();
  const [asking, setAsking] = useState(false);
  const keep = useMutation({
    mutationFn: () => request<SignInView>("/auth/email/keep", { method: "POST" }),
    onSuccess: (next) => {
      qc.setQueryData(signInKey, next);
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });
  if (asking) {
    return (
      <ConfirmItIsYou
        v={v}
        why="Before the address is confirmed as yours."
        onCancel={() => setAsking(false)}
        onConfirmed={(next) => {
          qc.setQueryData(signInKey, next);
          setAsking(false);
          keep.mutate();
        }}
      />
    );
  }
  return (
    <div className="assistant-steps stack" style={{ gap: 8 }}>
      <p className="small" style={{ margin: 0 }}>
        The account may have been in somebody else&apos;s hands. Is this address yours, and do only you read it? Until you confirm it, a forgotten password
        cannot be replaced by email.
      </p>
      {keep.error && <ErrorNote error={keep.error} />}
      <div className="row">
        <button
          type="button"
          className="btn primary small"
          disabled={keep.isPending}
          onClick={() => (confirmedNow(qc.getQueryData<SignInView>(signInKey)) ? keep.mutate() : setAsking(true))}
        >
          {keep.isPending ? "Saving…" : "It is mine, keep it"}
        </button>
      </div>
    </div>
  );
}

function ChangeEmail({ v, e, onDone }: { v: SignInView; e: EmailView; onDone: () => void }) {
  const qc = useQueryClient();
  const [address, setAddress] = useState("");
  const [sentTo, setSentTo] = useState<string | null>(e.pending?.address ?? null);
  const [code, setCode] = useState("");
  const [waiting, setWaiting] = useState<Todo | null>(null); // until "Confirm it is you" is done
  const run = useMutation({
    mutationFn: (todo: Todo) =>
      todo.kind === "send"
        ? request<SignInView>("/auth/email", { method: "POST", json: { email: todo.address } })
        : request<SignInView>("/auth/email", { method: "DELETE" }),
    onSuccess: (next, todo) => {
      qc.setQueryData(signInKey, next);
      setCode("");
      if (todo.kind === "send") setSentTo(todo.address);
      else onDone();
    },
  });
  const confirm = useMutation({
    mutationFn: () => request<SignInView>("/auth/email/confirm", { method: "POST", json: { code } }),
    onSuccess: (next) => {
      qc.setQueryData(signInKey, next);
      void qc.invalidateQueries({ queryKey: ["dashboard"] }); // Today stops asking for it
      onDone();
    },
  });

  function start(todo: Todo) {
    confirm.reset();
    if (confirmedNow(qc.getQueryData<SignInView>(signInKey))) run.mutate(todo);
    else setWaiting(todo);
  }

  if (waiting) {
    return (
      <ConfirmItIsYou
        v={v}
        why="Before your email address is changed."
        onCancel={() => setWaiting(null)}
        onConfirmed={(next) => {
          qc.setQueryData(signInKey, next);
          setWaiting(null);
          run.mutate(waiting);
        }}
      />
    );
  }

  if (sentTo) {
    return (
      <form
        className="assistant-steps stack"
        style={{ gap: 10 }}
        aria-label="Confirm your email address"
        onSubmit={(ev: FormEvent) => {
          ev.preventDefault();
          confirm.mutate();
        }}
      >
        <CodeField code={code} setCode={setCode} address={sentTo} autoFocus />
        {confirm.error && <ErrorNote error={confirm.error} />}
        {run.error && <ErrorNote error={run.error} />}
        <div className="row">
          <button type="submit" className="btn primary small" disabled={confirm.isPending || code.length < 6}>
            {confirm.isPending ? "Confirming…" : "Confirm"}
          </button>
          <button type="button" className="btn small" disabled={run.isPending} onClick={() => start({ kind: "send", address: sentTo })}>
            Send a new code
          </button>
          <button type="button" className="btn small" onClick={() => setSentTo(null)}>
            Use another address
          </button>
        </div>
      </form>
    );
  }

  return (
    <form
      className="assistant-steps stack"
      style={{ gap: 10 }}
      aria-label="Change your email address"
      onSubmit={(ev: FormEvent) => {
        ev.preventDefault();
        start({ kind: "send", address: address.trim() });
      }}
    >
      <label className="field">
        {e.address ? "New email address" : "Email address"}
        <input type="email" autoComplete="email" maxLength={254} value={address} onChange={(ev) => setAddress(ev.target.value)} required />
      </label>
      <p className="tiny muted" style={{ margin: 0 }}>
        Only for your account: codes, and a message when your password, a passkey or this address changes. No news and nothing about your studies.
        {e.address && " The address you have now is told about the change and can undo it for 7 days."}
      </p>
      {run.error && <ErrorNote error={run.error} />}
      <div className="row">
        <button type="submit" className="btn primary small" disabled={run.isPending || !address.trim()}>
          {run.isPending ? "Sending…" : "Send code"}
        </button>
        {e.address && !e.required && (
          <button type="button" className="btn small danger" disabled={run.isPending} onClick={() => start({ kind: "remove" })}>
            Remove the address
          </button>
        )}
        <button type="button" className="btn small" onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}
