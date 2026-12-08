import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate } from "react-router";
import { request } from "../api";
import { BrandMark } from "../components/BrandMark";
import { ErrorNote, Loading } from "../components/ui";
import { keys } from "../queries";
import { leaveTyping } from "../typing";
import type { SessionInfo } from "../types";
import { TimeZoneSelect, browserZone } from "./Welcome";
import { OperatorNote } from "../components/Privacy";

/**
 * Invitations and sign-in links (ADR-016 §1, 2026-12-06). The operator sends a link such as `/join#inv=…` or
 * `/sign-in-link#code=…`; the code after `#` never reaches a server log. It is read once and taken out of the
 * address bar, then checked with the server before the form shows.
 */

export function takeHashCode(name: string): string | null {
  const match = new RegExp(`(?:^#|&)${name}=([A-Za-z0-9_-]{1,64})(?:&|$)`).exec(window.location.hash);
  if (!match?.[1]) return null;
  window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
  return match[1];
}

export function Frame({ title, sub, children, onSubmit }: { title: string; sub?: string; children: ReactNode; onSubmit?: (e: FormEvent) => void }) {
  const body = (
    <>
      <div className="row" style={{ gap: 12 }}>
        <BrandMark size={36} />
        <div>
          <h1 id="link-title" style={{ fontSize: "1.3rem" }}>
            {title}
          </h1>
          {sub && <p className="muted small">{sub}</p>}
        </div>
      </div>
      {children}
    </>
  );
  return (
    <main className="login">
      {onSubmit ? (
        <form className="card" onSubmit={onSubmit} aria-labelledby="link-title">
          {body}
        </form>
      ) : (
        <div className="card stack" role="status" aria-labelledby="link-title">
          {body}
        </div>
      )}
    </main>
  );
}

function PasswordFields({ password, setPassword, repeat, setRepeat, label = "Password" }: {
  password: string;
  setPassword: (v: string) => void;
  repeat: string;
  setRepeat: (v: string) => void;
  label?: string;
}) {
  const mismatch = repeat.length > 0 && repeat !== password;
  return (
    <>
      <label className="field">
        {label}
        <input type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={12} aria-describedby="link-password-hint" />
        <span id="link-password-hint" className="hint">
          At least 12 characters. Keep it in your password manager.
        </span>
      </label>
      <label className="field">
        Repeat password
        <input type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} required aria-invalid={mismatch} />
        {mismatch && <span className="hint chat-error">The passwords do not match.</span>}
      </label>
    </>
  );
}

function Unusable({ what }: { what: "invitation" | "link" }) {
  return (
    <Frame title={what === "invitation" ? "This invitation cannot be used" : "This sign-in link cannot be used"}>
      <p className="small">
        {what === "invitation"
          ? "It was already used, it expired, or it was withdrawn. Ask the person who sent it for a new one."
          : "It was already used, it expired, or a newer one replaced it. Ask the operator of this RecallSpring for a new one."}
      </p>
      <p className="tiny muted">
        {what === "invitation" ? "If you already have an account here, " : "Remember your password after all? "}
        <Link to="/login">sign in</Link>.
      </p>
    </Frame>
  );
}

function useSignedIn() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  return (session: SessionInfo, to: string) => {
    qc.setQueryData(keys.session, session);
    leaveTyping();
    navigate(to, { replace: true });
  };
}

/** `/join#inv=…`: make an account with an invitation, then the first-run steps (/welcome). */
export function JoinPage() {
  const [code] = useState(() => takeHashCode("inv"));
  const check = useQuery({
    queryKey: ["invitation", code],
    queryFn: () => request<{ valid: boolean; cloud?: boolean }>("/auth/invitation", { method: "POST", json: { code } }),
    enabled: !!code,
    retry: false,
    staleTime: Infinity,
  });
  const signedIn = useSignedIn();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [timezone, setTimezone] = useState(browserZone);
  const join = useMutation({
    mutationFn: () => request<SessionInfo>("/auth/join", { method: "POST", json: { code, username, password, timezone } }),
    onSuccess: (s) => signedIn(s, "/welcome"),
  });
  if (!code) return <Unusable what="invitation" />;
  if (check.isPending) {
    return (
      <main className="login">
        <Loading />
      </main>
    );
  }
  if (check.error) {
    return (
      <Frame title="You are invited">
        <ErrorNote error={check.error} />
      </Frame>
    );
  }
  if (!check.data?.valid) return <Unusable what="invitation" />;
  const ready = username.length >= 3 && password.length >= 12 && password === repeat;
  function submit(e: FormEvent) {
    e.preventDefault();
    if (ready) join.mutate();
  }
  return (
    <Frame title="You are invited" sub="Make your account on this RecallSpring." onSubmit={submit}>
      {check.data.cloud && (
        // Said before the account is made (ADR-016 §8): no AI comes with a shared server.
        <p className="notice small" style={{ margin: 0 }}>
          RecallSpring works with an AI: your own assistant (Claude, ChatGPT, Codex …) through the connector, or your own API key.
        </p>
      )}
      <label className="field">
        Sign-in name
        <input
          type="text"
          autoComplete="username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          required
          minLength={3}
          maxLength={64}
          pattern="[A-Za-z0-9._@\-]+"
          aria-describedby="join-username-hint"
          autoFocus
        />
        <span id="join-username-hint" className="hint">
          Letters, digits and . _ @ - (at least 3).{" "}
          {username.trim() !== username.trim().toLowerCase() ? (
            <>
              Saved in small letters: you sign in as <strong>{username.trim().toLowerCase()}</strong>.
            </>
          ) : (
            "Capitals do not make a different name."
          )}
        </span>
      </label>
      <PasswordFields password={password} setPassword={setPassword} repeat={repeat} setRepeat={setRepeat} />
      <label className="field">
        Time zone
        <TimeZoneSelect value={timezone} onChange={setTimezone} />
        <span className="hint">Used for “today”, plans and dates. Taken from this device; change it if it is wrong.</span>
      </label>
      {join.error && <ErrorNote error={join.error} />}
      <button type="submit" className="btn primary" disabled={join.isPending || !ready}>
        {join.isPending ? "Making your account…" : "Make my account"}
      </button>
      <p className="muted tiny">This account is RecallSpring&apos;s own. It is separate from Claude, ChatGPT and any AI provider.</p>
      <OperatorNote />
    </Frame>
  );
}

/** `/sign-in-link#code=…`: the operator's one-time link for a learner who forgot their password. */
export function SignInLinkPage() {
  const [code] = useState(() => takeHashCode("code"));
  const check = useQuery({
    queryKey: ["sign-in-link", code],
    queryFn: () => request<{ valid: boolean; username: string | null }>("/auth/sign-in-link", { method: "POST", json: { code } }),
    enabled: !!code,
    retry: false,
    staleTime: Infinity,
  });
  const signedIn = useSignedIn();
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const use = useMutation({
    mutationFn: () => request<SessionInfo>("/auth/sign-in-link/use", { method: "POST", json: { code, new_password: password } }),
    onSuccess: (s) => signedIn(s, "/"),
  });
  if (!code) return <Unusable what="link" />;
  if (check.isPending) {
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
  if (!check.data?.valid) return <Unusable what="link" />;
  const ready = password.length >= 12 && password === repeat;
  function submit(e: FormEvent) {
    e.preventDefault();
    if (ready) use.mutate();
  }
  return (
    <Frame title="Choose a new password" sub={`For ${check.data.username}. This link works once.`} onSubmit={submit}>
      <input type="text" autoComplete="username" value={check.data.username ?? ""} readOnly hidden />
      <PasswordFields password={password} setPassword={setPassword} repeat={repeat} setRepeat={setRepeat} label="New password" />
      <p className="small muted" style={{ margin: 0 }}>
        You are signed out everywhere else, and assistants that signed in ask you to sign in again. Your passkeys and connector tokens stay.
      </p>
      {use.error && <ErrorNote error={use.error} />}
      <button type="submit" className="btn primary" disabled={use.isPending || !ready}>
        {use.isPending ? "Saving…" : "Save and sign in"}
      </button>
    </Frame>
  );
}
