import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type FormEvent, type ReactNode, type RefObject } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { request } from "../api";
import { useBrowserCheck, type BrowserCheck } from "../browserCheck";
import { CheckLine, Trap, trapped } from "../components/PublicCheck";
import { RecallWarmUp } from "../components/RecallWarmUp";
import { BrandMark } from "../components/BrandMark";
import { CodeField } from "../components/EmailRow";
import { askPasskey, SecondCode, secondCodeReady } from "../components/SecondCode";
import { TermsBoxes } from "../components/Terms";
import { ErrorNote, Loading } from "../components/ui";
import { browserError, passkeysSupported } from "../passkey";
import { keys } from "../queries";
import { leaveTyping } from "../typing";
import type { SecondStepWays, SessionInfo } from "../types";
import { nextParam } from "./Login";
import { TimeZoneSelect, browserZone } from "./Welcome";
import { OperatorNote, useOperatorInfo } from "../components/Privacy";
import "./Join.css";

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

export function RequestInvitationPage() {
  const [email, setEmail] = useState("");
  const [params] = useSearchParams();
  const back = `/login${nextParam(params)}`;
  const check = useBrowserCheck();
  const trap = useRef<HTMLInputElement>(null);
  const info = useOperatorInfo();
  const send = useMutation({
    mutationFn: () => check.send((c) => request("/auth/invitation-request", { json: { email: email.trim(), check: c, ...trapped(trap) } })),
    onSuccess: () => setEmail(""),
  });
  if (send.isSuccess) {
    return (
      <Frame title="Invitation requested" sub="The operator will email you if a place is available.">
        <p className="small">
          <Link to={back}>Back to sign in</Link>
        </p>
      </Frame>
    );
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!send.isPending) send.mutate();
  }
  return (
    <Frame title="Request a Cloud invitation" sub="The RecallSpring Cloud beta is by invitation." onSubmit={submit}>
      <label className="field">
        Email address
        <input type="email" autoComplete="email" required maxLength={254} value={email} onChange={(e) => {
          setEmail(e.target.value);
          void check.prepare();
        }} onFocus={() => void check.prepare()} aria-describedby="request-email-hint" />
      </label>
      <p className="muted small" id="request-email-hint">
        For people who are at least {info.data?.terms?.min_age ?? 16}. The operator uses your email only to reply about an
        invitation. The request leaves the list after 60 days, or sooner if you ask the operator to remove it.
      </p>
      <Trap inputRef={trap} />
      {send.error && <ErrorNote error={send.error} />}
      <button type="submit" className="btn primary" disabled={send.isPending || check.state === "unsupported"}>
        {send.isPending ? "Sending…" : "Request invitation"}
      </button>
      <CheckLine check={check} />
      <p className="small" style={{ margin: 0 }}>
        Already have an account? <Link to={back}>Back to sign in</Link>
      </p>
      <OperatorNote />
    </Frame>
  );
}

function PasswordReveal({ field, name, shown, onToggle }: {
  field: string;
  name: string;
  shown: boolean;
  onToggle: () => void;
}) {
  const action = shown ? "Hide" : "Show";
  return (
    <button type="button" className="btn join-reveal" aria-controls={field} aria-label={`${action} ${name}`} onClick={onToggle}>
      {action}
    </button>
  );
}

export function PasswordFields({ password, setPassword, repeat, setRepeat, label = "Password", allowReveal = false }: {
  password: string;
  setPassword: (v: string) => void;
  repeat: string;
  setRepeat: (v: string) => void;
  label?: string;
  allowReveal?: boolean;
}) {
  const [showPassword, setShowPassword] = useState(false);
  const [showRepeat, setShowRepeat] = useState(false);
  const mismatch = repeat.length > 0 && repeat !== password;
  return (
    <>
      <div className="field">
        <label htmlFor="link-password">{label}</label>
        <div className={allowReveal ? "join-password-row" : undefined}>
          <input id="link-password" type={showPassword ? "text" : "password"} autoComplete="new-password" spellCheck={false} autoCapitalize="none" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={12} maxLength={256} aria-describedby="link-password-hint" />
          {allowReveal && <PasswordReveal field="link-password" name="password" shown={showPassword} onToggle={() => setShowPassword((shown) => !shown)} />}
        </div>
        <span id="link-password-hint" className="hint">
          At least 12 characters. Keep it in your password manager.
        </span>
      </div>
      <div className="field">
        <label htmlFor="link-password-repeat">Repeat password</label>
        <div className={allowReveal ? "join-password-row" : undefined}>
          <input id="link-password-repeat" type={showRepeat ? "text" : "password"} autoComplete="new-password" spellCheck={false} autoCapitalize="none" value={repeat} onChange={(e) => setRepeat(e.target.value)} required maxLength={256} aria-invalid={mismatch} aria-describedby={mismatch ? "link-password-mismatch" : undefined} />
          {allowReveal && <PasswordReveal field="link-password-repeat" name="repeated password" shown={showRepeat} onToggle={() => setShowRepeat((shown) => !shown)} />}
        </div>
        {mismatch && <span id="link-password-mismatch" className="hint chat-error">The passwords do not match.</span>}
      </div>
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

export function useSignedIn() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  return (session: SessionInfo, to: string) => {
    qc.setQueryData(keys.session, session);
    leaveTyping();
    navigate(to, { replace: true });
  };
}

/** The form of a new account, the same with an invitation and without one (pages/SignUp.tsx). Where the server has
 * terms of use (services/terms.py) it asks for both boxes; RecallSpring never asks for a date of birth. */
export function useNewAccount() {
  const info = useOperatorInfo();
  const terms = info.data?.terms ?? null;
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [suggestedZone] = useState(browserZone);
  const [timezone, setTimezone] = useState(suggestedZone);
  const [adult, setAdult] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const chosen = username.length >= 3 && password.length >= 12 && password === repeat;
  const filled = chosen && !info.isPending && (!terms || (adult && accepted));
  const body = { username, password, timezone, ...(terms ? { adult, terms_version: terms.version } : {}) };
  const fields = (
    <>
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
          pattern={"[A-Za-z0-9._@\\-]+"}
          aria-describedby="join-username-hint"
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
      <PasswordFields password={password} setPassword={setPassword} repeat={repeat} setRepeat={setRepeat} allowReveal />
      <div className="field">
        <label htmlFor="join-timezone">Time zone</label>
        <TimeZoneSelect id="join-timezone" value={timezone} onChange={setTimezone} suggested={suggestedZone} describedBy="join-timezone-hint" />
        <span className="hint" id="join-timezone-hint">Used for your review schedule and dates.</span>
      </div>
      {terms && <TermsBoxes terms={terms} adult={adult} setAdult={setAdult} accepted={accepted} setAccepted={setAccepted} />}
    </>
  );
  return { filled, body, fields };
}

/** An address is confirmed before the account is made: type it, then the code from the message (SentCode). */
export function AddressFields({ address, setAddress, busy, error, check, trap }: {
  address: string;
  setAddress: (v: string) => void;
  busy: boolean;
  error: Error | null;
  check: BrowserCheck;
  trap: RefObject<HTMLInputElement | null>;
}) {
  return (
    <>
      <label className="field">
        Email address
        <input type="email" autoComplete="email" maxLength={254} value={address} onChange={(e) => {
          setAddress(e.target.value);
          void check.prepare();
        }} onFocus={() => void check.prepare()} required aria-describedby="join-email-hint" />
        <span id="join-email-hint" className="hint">
          You get a code to confirm it. Later it is used only for your account: no news and nothing about your studies.
        </span>
      </label>
      <Trap inputRef={trap} />
      {error && <ErrorNote error={error} />}
      <button type="submit" className="btn primary" disabled={busy || !address.trim() || check.state === "unsupported"}>
        {busy ? "Sending…" : "Send code"}
      </button>
      <CheckLine check={check} />
    </>
  );
}

export function SentCode({ code, setCode, address, busy, error, onResend, onOther, check }: {
  code: string;
  setCode: (v: string) => void;
  address: string;
  busy: boolean;
  error: Error | null;
  onResend: () => void;
  onOther: () => void;
  check: BrowserCheck;
}) {
  return (
    <div className="stack" style={{ gap: 8 }}>
      <CodeField code={code} setCode={setCode} address={address} autoFocus />
      <div className="row" style={{ flexWrap: "wrap" }}>
        <button type="button" className="btn small" disabled={busy} onClick={onResend}>
          {busy ? "Sending…" : "Send a new code"}
        </button>
        <button type="button" className="btn small" onClick={onOther}>
          Use another address
        </button>
      </div>
      <CheckLine check={check} />
      {error && <ErrorNote error={error} />}
      <RecallWarmUp />
    </div>
  );
}

/** The page of a new account: what it is on one side, the form on the other. */
export function JoinPanel({ title, sub, heading, withAi, onSubmit, children }: {
  title: string;
  sub: string;
  heading: string;
  withAi: boolean;
  onSubmit: (e: FormEvent) => void;
  children: ReactNode;
}) {
  return (
    <main className="join-page">
      <article className="join-panel" aria-labelledby="join-title">
        <header className="join-intro">
          <div className="join-brand"><BrandMark size={32} /> RecallSpring</div>
          <h1 id="join-title">{title}</h1>
          <p>{sub}</p>
        </header>
        <form className="join-form" onSubmit={onSubmit} aria-labelledby="join-form-title">
          <h2 id="join-form-title">{heading}</h2>
          {withAi && (
            // Said before the account is made (ADR-016 §8): no AI comes with a shared server.
            <p className="notice small" style={{ margin: 0 }}>
              RecallSpring works with an AI: your own assistant (Claude, ChatGPT, Codex …) through the connector, or your own API key.
            </p>
          )}
          {children}
          <p className="muted tiny">This account is RecallSpring&apos;s own. It is separate from Claude, ChatGPT and any AI provider.</p>
          <OperatorNote />
        </form>
      </article>
    </main>
  );
}

interface InvitationStatus {
  valid: boolean;
  cloud?: boolean;
  /** "code": confirm an address first; "known": the invitation came by email, so `address` is confirmed already. */
  email?: "none" | "code" | "known";
  address?: string | null;
}

/** `/join#inv=…`: make an account with an invitation, then the first-run steps (/welcome). */
export function JoinPage() {
  const [code] = useState(() => takeHashCode("inv"));
  const check = useQuery({
    queryKey: ["invitation", code],
    queryFn: () => request<InvitationStatus>("/auth/invitation", { method: "POST", json: { code } }),
    enabled: !!code,
    retry: false,
    staleTime: Infinity,
  });
  const signedIn = useSignedIn();
  const account = useNewAccount();
  const [address, setAddress] = useState("");
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [emailCode, setEmailCode] = useState("");
  const browser = useBrowserCheck();
  const trap = useRef<HTMLInputElement>(null);
  const send = useMutation({
    mutationFn: (email: string) => browser.send((c) => request("/auth/join/email", { method: "POST", json: { code, email, check: c, ...trapped(trap) } })),
    onSuccess: (_, email) => {
      setSentTo(email);
      setEmailCode("");
      join.reset();
    },
  });
  const join = useMutation({
    mutationFn: () =>
      request<SessionInfo>("/auth/join", { method: "POST", json: { code, ...account.body, ...(sentTo ? { email_code: emailCode } : {}) } }),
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
  const askAddress = check.data.email === "code" && !sentTo;
  const ready = account.filled && (!sentTo || emailCode.length === 6);
  function submit(e: FormEvent) {
    e.preventDefault();
    if (askAddress) send.mutate(address.trim());
    else if (ready) join.mutate();
  }
  return (
    <JoinPanel
      title="You are invited"
      sub="Set up your study account to accept your invitation."
      heading={askAddress ? "Your email address" : "Create your account"}
      withAi={!!check.data.cloud}
      onSubmit={submit}
    >
      {askAddress ? (
        <AddressFields address={address} setAddress={setAddress} busy={send.isPending} error={send.error} check={browser} trap={trap} />
      ) : (
        <>
          {check.data.email === "known" && (
            <p className="small" style={{ margin: 0, overflowWrap: "anywhere" }}>
              Your email address is <strong>{check.data.address}</strong>, confirmed by this invitation. You can change it later.
            </p>
          )}
          {sentTo && (
            <SentCode
              code={emailCode}
              setCode={setEmailCode}
              address={sentTo}
              busy={send.isPending}
              error={send.error}
              onResend={() => send.mutate(sentTo)}
              onOther={() => setSentTo(null)}
              check={browser}
            />
          )}
          {account.fields}
          {join.error && <ErrorNote error={join.error} />}
          <button type="submit" className="btn primary" disabled={join.isPending || !ready}>
            {join.isPending ? "Creating your account…" : "Create account"}
          </button>
        </>
      )}
    </JoinPanel>
  );
}

/** What a page of a link for a new password learns about the link. */
export interface PasswordLink {
  valid: boolean;
  username: string | null;
  /** The account has two-step sign-in on: the link also needs this. */
  second_step?: SecondStepWays | null;
}

/**
 * Choosing a new password with a link (from the operator or a message). With two-step sign-in on, the same step also
 * takes a code or a passkey; the link is used up only when everything was right.
 */
export function useNewPassword(path: "/auth/sign-in-link" | "/auth/new-password", code: string | null, link: PasswordLink | undefined, onDone: (s: SessionInfo) => void) {
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [second, setSecond] = useState("");
  const ways = link?.second_step ?? null;
  const use = useMutation({
    mutationFn: async (how: "code" | "passkey") => {
      const proof = !ways ? {} : how === "passkey" ? { passkey: await askPasskey(`${path}/passkey/options`, { code }) } : { second_code: second };
      return request<SessionInfo>(`${path}/use`, { method: "POST", json: { code, new_password: password, ...proof } });
    },
    onSuccess: onDone,
    onError: () => setSecond(""),
  });
  const chosen = password.length >= 12 && password === repeat;
  const ready = chosen && (!ways || secondCodeReady(second));
  const form = (label: string, allowReveal: boolean, note: string) => (
    <>
      <input type="text" autoComplete="username" value={link?.username ?? ""} readOnly hidden />
      <PasswordFields password={password} setPassword={setPassword} repeat={repeat} setRepeat={setRepeat} label={label} allowReveal={allowReveal} />
      <p className="small muted" style={{ margin: 0 }}>
        {note}
      </p>
      {ways && (
        <div className="stack" style={{ gap: 8 }}>
          <p className="small" style={{ margin: 0 }}>
            This account has two-step sign-in on, so the link alone is not enough.
          </p>
          {ways.passkey && passkeysSupported() && (
            <button type="button" className="btn" disabled={!chosen || use.isPending} onClick={() => use.mutate("passkey")}>
              Save with a passkey
            </button>
          )}
          <SecondCode ways={ways} code={second} setCode={setSecond} />
        </div>
      )}
      {use.error && <ErrorNote error={browserError(use.error)} />}
      <button type="submit" className="btn primary" disabled={use.isPending || !ready}>
        {use.isPending ? "Saving…" : "Save and sign in"}
      </button>
    </>
  );
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ready && !use.isPending) use.mutate("code");
  };
  return { use, form, submit };
}

/** `/sign-in-link#code=…`: the operator's one-time link for a learner who forgot their password. */
export function SignInLinkPage() {
  const [code] = useState(() => takeHashCode("code"));
  const check = useQuery({
    queryKey: ["sign-in-link", code],
    queryFn: () => request<PasswordLink>("/auth/sign-in-link", { method: "POST", json: { code } }),
    enabled: !!code,
    retry: false,
    staleTime: Infinity,
  });
  const signedIn = useSignedIn();
  const { form, submit } = useNewPassword("/auth/sign-in-link", code, check.data, (s) => signedIn(s, "/"));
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
  return (
    <Frame title="Choose a new password" sub={`For ${check.data.username}. This link works once.`} onSubmit={submit}>
      {form(
        "New password",
        false,
        "You are signed out everywhere else, and assistants that signed in ask you to sign in again. Your passkeys and connector tokens stay.",
      )}
    </Frame>
  );
}
