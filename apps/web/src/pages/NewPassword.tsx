import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { request } from "../api";
import { useBrowserCheck } from "../browserCheck";
import { CheckLine, Trap, trapped } from "../components/PublicCheck";
import { ErrorNote, Loading } from "../components/ui";
import { OpensAccount } from "../components/OpensAccount";
import { keys } from "../queries";
import { leaveTyping } from "../typing";
import { OperatorNote } from "../components/Privacy";
import { Frame, takeHashCode, useNewPassword, type PasswordLink } from "./Join";
import { nextParam } from "./Login";

/**
 * A forgotten password (ADR-016 §1, 2026-12-18). The page says the same whatever the address is, so it never tells
 * whether somebody has an account here.
 */
export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [params] = useSearchParams();
  const back = `/login${nextParam(params)}`;
  const check = useBrowserCheck();
  const trap = useRef<HTMLInputElement>(null);
  const send = useMutation({
    mutationFn: () => check.send((c) => request("/auth/forgot-password", { method: "POST", json: { email: email.trim(), check: c, ...trapped(trap) } })),
  });
  if (send.isSuccess) {
    return (
      <Frame title="Check your mailbox">
        <p className="small" style={{ overflowWrap: "anywhere" }}>
          If an account here uses <strong>{email.trim()}</strong>, a message with a link is on its way. The link works once, for 1 hour.
        </p>
        <p className="small">Nothing after a few minutes? Look in spam, then try another address you may have used, or write to the operator.</p>
        <p className="small">
          <Link to={back}>Back to sign in</Link>
        </p>
        <OperatorNote />
      </Frame>
    );
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!send.isPending) send.mutate();
  }
  return (
    <Frame title="Forgot your password?" sub="You get a link to choose a new one." onSubmit={submit}>
      <label className="field">
        Email address
        <input type="email" autoComplete="email" required maxLength={254} value={email} onChange={(e) => {
          setEmail(e.target.value);
          void check.prepare();
        }} onFocus={() => void check.prepare()} aria-describedby="forgot-hint" autoFocus />
        <span className="hint" id="forgot-hint">
          The one you confirmed for your account. The message also says your sign-in name.
        </span>
      </label>
      <Trap inputRef={trap} />
      {send.error && <ErrorNote error={send.error} />}
      <button type="submit" className="btn primary" disabled={send.isPending || !email.trim() || check.state === "unsupported"}>
        {send.isPending ? "Sending…" : "Send the link"}
      </button>
      <CheckLine check={check} />
      <p className="small" style={{ margin: 0 }}>
        Have a passkey? Sign in with it, then change the password in Settings. <Link to={back}>Back to sign in</Link>
      </p>
      <OperatorNote />
    </Frame>
  );
}

/** `/new-password#code=…`: the link from the message. Opening it changes nothing; saving the password does. */
export function NewPasswordPage() {
  const [code] = useState(() => takeHashCode("code"));
  const qc = useQueryClient();
  const check = useQuery({
    queryKey: ["new-password", code],
    queryFn: () => request<PasswordLink>("/auth/new-password", { method: "POST", json: { code } }),
    enabled: !!code,
    retry: false,
    staleTime: Infinity,
  });
  const { use, form, submit } = useNewPassword("/auth/new-password", code, check.data, (session) => {
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "new-password" }); // whoever was signed in here before
    qc.setQueryData(keys.session, session);
  });
  if (use.isSuccess) return <WhatElseCanSignIn />;
  if (code && check.isPending) {
    return (
      <main className="login">
        <Loading />
      </main>
    );
  }
  if (check.error) {
    return (
      <Frame title="Choose a new password">
        <ErrorNote error={check.error} />
      </Frame>
    );
  }
  if (!code || !check.data?.valid) {
    return (
      <Frame title="This link no longer works">
        <p className="small">It was already used, it expired, or a newer one replaced it. Your password was not changed by opening it.</p>
        <p className="small">
          <Link to="/forgot-password">Ask for a new link</Link> or <Link to="/login">sign in</Link>.
        </p>
      </Frame>
    );
  }
  return (
    <Frame title="Choose a new password" sub={`For ${check.data.username}. This link works once.`} onSubmit={submit}>
      {form("New password", true, "You are signed out everywhere else, and assistants that signed in ask you to sign in again.")}
    </Frame>
  );
}

/** After the new password: passkeys and connector tokens still work, so the learner looks through them once. */
function WhatElseCanSignIn() {
  const navigate = useNavigate();
  const go = () => {
    leaveTyping();
    navigate("/", { replace: true });
  };
  return (
    <Frame title="Your password is changed" sub="You are signed in. Everyone else was signed out.">
      <OpensAccount lead="These still open your account. Remove what you do not know." none="No passkeys or assistants' tokens are left: only the new password opens your account." />
      <button type="button" className="btn primary" onClick={go}>
        Continue
      </button>
    </Frame>
  );
}
