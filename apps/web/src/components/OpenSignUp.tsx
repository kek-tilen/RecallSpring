import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { get, request } from "../api";
import { dateLabel } from "../format";
import type { SignInView, SignUpState } from "../types";
import { ConfirmItIsYou, confirmedNow, signInKey } from "./SignInRows";
import { Async, ErrorNote } from "./ui";
import "./Terms.css";

/**
 * Settings › Server › Open sign-up (services/sign_up.py, 2026-12-19). Two locks: RS_OPEN_SIGN_UP on the server, then
 * opening it here after confirming it is the operator. Closing takes one click.
 */

const KEY = ["server", "sign-up"] as const;
const GUIDE = "https://github.com/kek-tilen/RecallSpring/blob/main/docs/open-sign-up.md";

export function OpenSignUp() {
  const q = useQuery({ queryKey: KEY, queryFn: () => get<SignUpState>("/server/sign-up") });
  return <Async q={q}>{(s) => (s.allowed ? <Allowed s={s} /> : <NotAllowed />)}</Async>;
}

function NotAllowed() {
  return (
    <p className="small muted" style={{ margin: 0 }}>
      Off. Accounts come from invitations only. To be able to open it, set <span className="mono">RS_OPEN_SIGN_UP=true</span> in{" "}
      <span className="mono">.env</span> on the server and restart.{" "}
      <a href={GUIDE} target="_blank" rel="noreferrer">
        What it needs
      </a>
    </p>
  );
}

const CHIP = { open: ["chip good", "Open"], paused: ["chip warn", "Paused"], closed: ["chip", "Closed"] } as const;

function Allowed({ s }: { s: SignUpState }) {
  const qc = useQueryClient();
  const signIn = useQuery({ queryKey: signInKey, queryFn: () => get<SignInView>("/auth/passkeys") });
  const isOpen = s.state !== "closed";
  const [editing, setEditing] = useState(false);
  const [asking, setAsking] = useState(false); // "Confirm it is you" comes first
  const [total, setTotal] = useState(String(s.total));
  const [daily, setDaily] = useState(String(s.daily));
  const save = (next: SignUpState) => {
    qc.setQueryData(KEY, next);
    void qc.invalidateQueries({ queryKey: ["auth-setup"] });
    setEditing(false);
  };
  const open = useMutation({
    mutationFn: () => request<SignUpState>("/server/sign-up/open", { method: "POST", json: { total: Number(total), daily: Number(daily) } }),
    onSuccess: save,
  });
  const close = useMutation({ mutationFn: () => request<SignUpState>("/server/sign-up/close", { method: "POST" }), onSuccess: save });
  const ready = s.checks.every((c) => c.ok);
  const [tone, label] = CHIP[s.state];

  function submit(e: FormEvent) {
    e.preventDefault();
    open.reset();
    if (confirmedNow(signIn.data)) open.mutate();
    else setAsking(true);
  }
  return (
    <div className="stack">
      <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
        <span className="small muted">Anybody can make an account after confirming their email address. Invitations work all the time.</span>
        <span className={tone}>{label}</span>
      </div>
      {s.state === "paused" && (
        <div className="notice warn small" role="status">
          Nobody can sign up right now. {s.text}
        </div>
      )}
      <dl className="server-facts small">
        {isOpen && s.opened_at && (
          <>
            <dt>Open since</dt>
            <dd>{dateLabel(s.opened_at)}</dd>
          </>
        )}
        <dt>Signed up</dt>
        <dd>
          {s.day} in the last 24 hours{isOpen && ` of at most ${s.daily}`}; {s.week} in 7 days
        </dd>
        <dt>Places taken</dt>
        <dd>
          {s.places_taken}
          {isOpen && ` of ${s.total}, ${s.places_left} left`} (accounts and open invitations)
        </dd>
      </dl>
      {(!isOpen || !ready) && (
        <ul className="sign-up-checks small" aria-label="What open sign-up needs">
          {s.checks.map((c) => (
            <li key={c.key}>
              <span className={c.ok ? "chip good" : "chip bad"}>{c.ok ? "Ready" : "Missing"}</span>
              <span>{c.label}</span>
            </li>
          ))}
        </ul>
      )}
      {(!isOpen || editing) && !asking && (
        <form className="stack" onSubmit={submit} aria-label="Limits of open sign-up">
          <div className="row" style={{ flexWrap: "wrap", alignItems: "end" }}>
            <label className="field">
              Accounts altogether
              <input type="number" min={1} max={100000} value={total} onChange={(e) => setTotal(e.target.value)} required style={{ maxWidth: 140 }} />
            </label>
            <label className="field">
              New ones in 24 hours
              <input type="number" min={1} max={100000} value={daily} onChange={(e) => setDaily(e.target.value)} required style={{ maxWidth: 140 }} />
            </label>
          </div>
          <div className="row">
            <button type="submit" className="btn primary small" disabled={open.isPending || (!isOpen && !ready)}>
              {open.isPending ? "Saving…" : isOpen ? "Save the limits" : "Open sign-up"}
            </button>
            {editing && (
              <button type="button" className="btn small" onClick={() => setEditing(false)}>
                Cancel
              </button>
            )}
            {!isOpen && !ready && <span className="tiny muted">It can open once nothing is missing.</span>}
          </div>
        </form>
      )}
      {asking && signIn.data && (
        <ConfirmItIsYou
          v={signIn.data}
          why={isOpen ? "Before the limits change." : "Before anybody can make an account here."}
          onCancel={() => setAsking(false)}
          onConfirmed={(next) => {
            qc.setQueryData(signInKey, next);
            setAsking(false);
            open.mutate();
          }}
        />
      )}
      {open.error && <ErrorNote error={open.error} />}
      {isOpen && !editing && (
        <div className="row">
          <button type="button" className="btn small danger" disabled={close.isPending} onClick={() => close.mutate()}>
            {close.isPending ? "Closing…" : "Close sign-up"}
          </button>
          <button
            type="button"
            className="btn small"
            onClick={() => {
              setTotal(String(s.total));
              setDaily(String(s.daily));
              setEditing(true);
            }}
          >
            Change the limits
          </button>
        </div>
      )}
      {close.error && <ErrorNote error={close.error} />}
    </div>
  );
}
