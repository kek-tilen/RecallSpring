import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { get, request } from "../api";
import { ErrorNote, Loading } from "../components/ui";
import { signInKey } from "../components/SignInRows";
import { dateLabel, relativeDay } from "../format";
import { keys, useConnector } from "../queries";
import { leaveTyping } from "../typing";
import type { SessionInfo, SignInView } from "../types";
import { OperatorNote } from "../components/Privacy";
import { Frame, PasswordFields, takeHashCode } from "./Join";
import { nextParam } from "./Login";

/**
 * A forgotten password (ADR-016 §1, 2026-12-18). The page says the same whatever the address is, so it never tells
 * whether somebody has an account here.
 */
export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [params] = useSearchParams();
  const back = `/login${nextParam(params)}`;
  const send = useMutation({ mutationFn: () => request("/auth/forgot-password", { method: "POST", json: { email: email.trim() } }) });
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
        <input type="email" autoComplete="email" required maxLength={254} value={email} onChange={(e) => setEmail(e.target.value)} aria-describedby="forgot-hint" autoFocus />
        <span className="hint" id="forgot-hint">
          The one you confirmed for your account. The message also says your sign-in name.
        </span>
      </label>
      {send.error && <ErrorNote error={send.error} />}
      <button type="submit" className="btn primary" disabled={send.isPending || !email.trim()}>
        {send.isPending ? "Sending…" : "Send the link"}
      </button>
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
    queryFn: () => request<{ valid: boolean; username: string | null }>("/auth/new-password", { method: "POST", json: { code } }),
    enabled: !!code,
    retry: false,
    staleTime: Infinity,
  });
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const use = useMutation({
    mutationFn: () => request<SessionInfo>("/auth/new-password/use", { method: "POST", json: { code, new_password: password } }),
    onSuccess: (session) => {
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "new-password" }); // whoever was signed in here before
      qc.setQueryData(keys.session, session);
    },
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
  const ready = password.length >= 12 && password === repeat;
  function submit(e: FormEvent) {
    e.preventDefault();
    if (ready && !use.isPending) use.mutate();
  }
  return (
    <Frame title="Choose a new password" sub={`For ${check.data.username}. This link works once.`} onSubmit={submit}>
      <input type="text" autoComplete="username" value={check.data.username ?? ""} readOnly hidden />
      <PasswordFields password={password} setPassword={setPassword} repeat={repeat} setRepeat={setRepeat} label="New password" allowReveal />
      <p className="small muted" style={{ margin: 0 }}>
        You are signed out everywhere else, and assistants that signed in ask you to sign in again.
      </p>
      {use.error && <ErrorNote error={use.error} />}
      <button type="submit" className="btn primary" disabled={use.isPending || !ready}>
        {use.isPending ? "Saving…" : "Save and sign in"}
      </button>
    </Frame>
  );
}

/** After the new password: passkeys and connector tokens still work, so the learner looks through them once. */
function WhatElseCanSignIn() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const signIn = useQuery({ queryKey: signInKey, queryFn: () => get<SignInView>("/auth/passkeys") });
  const connector = useConnector();
  const [failed, setFailed] = useState<Error | null>(null);
  const remove = useMutation({
    mutationFn: async (what: { kind: "passkey" | "token"; id: string }) => {
      if (what.kind === "passkey") qc.setQueryData(signInKey, await request<SignInView>(`/auth/passkeys/${what.id}`, { method: "DELETE" }));
      else {
        await request(`/settings/connector/tokens/${what.id}/revoke`, { method: "POST", json: {} });
        await qc.invalidateQueries({ queryKey: keys.connector });
      }
    },
    onMutate: () => setFailed(null),
    onError: (e) => setFailed(e),
  });
  const go = () => {
    leaveTyping();
    navigate("/", { replace: true });
  };
  if (signIn.isPending || connector.isPending) {
    return (
      <main className="login">
        <Loading />
      </main>
    );
  }
  const items = [
    ...(signIn.data?.passkeys ?? []).map((p) => ({
      kind: "passkey" as const,
      id: p.id,
      name: p.name,
      about: `Passkey · added ${dateLabel(p.created_at)} · ${p.last_used_at ? `last used ${relativeDay(p.last_used_at)}` : "not used yet"}`,
    })),
    ...(connector.data?.tokens ?? [])
      .filter((t) => !t.revoked_at)
      .map((t) => ({
        kind: "token" as const,
        id: t.id,
        name: t.label,
        about: `Assistant's token · made ${dateLabel(t.created_at)} · ${t.last_used_at ? `last used ${relativeDay(t.last_used_at)}` : "not used yet"}`,
      })),
  ];
  const unread = signIn.error ?? connector.error;
  return (
    <Frame title="Your password is changed" sub="You are signed in. Everyone else was signed out.">
      {unread ? (
        <>
          <ErrorNote error={unread} />
          <p className="small">Look through your passkeys and tokens later, in Settings.</p>
        </>
      ) : items.length > 0 ? (
        <>
          <p className="small" style={{ margin: 0 }}>
            These still open your account. Remove what you do not know.
          </p>
          <ul className="passkey-list" aria-label="What still opens your account">
            {items.map((x) => (
              <li key={x.id}>
                <div className="settings-row">
                  <span>
                    <b className="small" style={{ fontWeight: 500, overflowWrap: "anywhere" }}>
                      {x.name}
                    </b>
                    <span className="tiny muted">{x.about}</span>
                  </span>
                  <button type="button" className="btn small" aria-label={`Remove ${x.name}`} disabled={remove.isPending} onClick={() => remove.mutate({ kind: x.kind, id: x.id })}>
                    Remove
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="small">No passkeys or assistants&apos; tokens are left: only the new password opens your account.</p>
      )}
      {failed && <ErrorNote error={failed} />}
      <button type="button" className="btn primary" onClick={go}>
        Continue
      </button>
    </Frame>
  );
}
