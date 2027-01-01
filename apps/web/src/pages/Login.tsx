import { BrandMark } from "../components/BrandMark";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { ApiError, get, request } from "../api";
import { askPasskey, SecondCode, secondCodeReady } from "../components/SecondCode";
import { ErrorNote, Loading } from "../components/ui";
import { autofillAvailable, browserError, getPasskey, localhostUrl, onIpAddress, passkeysSupported } from "../passkey";
import { keys } from "../queries";
import type { SecondStepWays, SessionInfo } from "../types";
import { FirstRunForm } from "./Welcome";
import { leaveTyping } from "../typing";
import { OperatorNote } from "../components/Privacy";

type Refusal = "disabled" | "not_local" | "needs_code";

export interface SetupStatus {
  needs_setup: boolean;
  refusal: Refusal | null;
  /** Cloud: a visitor without an account may ask for an invitation (2026-12-17). */
  invitation_requests?: boolean;
  /** This server sends email, so it can send a link to someone who forgot their password (2026-12-18). */
  password_by_email?: boolean;
  /** Anybody can make an account here right now (2026-12-19). */
  sign_up?: boolean;
  /** The public forms solve a browser check before they send (browserCheck.ts, 2026-12-21). */
  check?: boolean;
}

export function useSetupStatus() {
  return useQuery({ queryKey: ["auth-setup"], queryFn: () => get<SetupStatus>("/auth/setup"), retry: false, staleTime: 30_000 });
}

/** The code of a setup link (`/login#setup=K7QF-2MXD-91PA`, printed by the Docker install). It is read once and taken
 * out of the address bar; after `#` it never reached the server's log. */
export function takeSetupCode(): string | null {
  const match = /(?:^#|&)setup=([A-Za-z0-9 -]{1,32})(?:&|$)/.exec(window.location.hash);
  if (!match?.[1]) return null;
  window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
  return decodeURIComponent(match[1]);
}

export function safeNext(next: string | null): string {
  // Only same-app paths; never an absolute or protocol-relative URL (browsers read "/\host" like "//host").
  return next && /^\/(?![/\\])/.test(next) && !next.startsWith("/login") ? next : "/";
}

/** Where the visitor was going, kept between the sign-in and the request for an invitation. */
export function nextParam(params: URLSearchParams): string {
  const next = safeNext(params.get("next"));
  return next === "/" ? "" : `?next=${encodeURIComponent(next)}`;
}

export function LoginPage() {
  // A new install has no account yet: the first visit (on this computer, or with a setup link) creates it.
  const [setupCode] = useState(takeSetupCode);
  const [second, setSecond] = useState<SecondStepWays | null>(null); // the password was right; the second step is next
  const setup = useSetupStatus();
  if (setup.isPending) {
    return (
      <main className="login">
        <Loading />
      </main>
    );
  }
  if (setup.data?.needs_setup) {
    const refusal = setupCode && setup.data.refusal === "needs_code" ? null : setup.data.refusal;
    return <main className="login">{refusal ? <SetupElsewhere refusal={refusal} /> : <FirstRunForm setupCode={setupCode} />}</main>;
  }
  if (second) return <SecondStep ways={second} onBack={() => setSecond(null)} />;
  const noAccount = setup.data?.sign_up ? "sign-up" : setup.data?.invitation_requests ? "invitation" : null;
  return <SignIn noAccount={noAccount} forgot={setup.data?.password_by_email === true} onSecondStep={setSecond} />;
}

/** Where a finished sign-in goes: the page the visitor wanted. What its address had after `#` (a summary's title, a
 * search) waits after `#` here too, never in `next`, which the server's log would keep. */
function useSignedIn() {
  const [params] = useSearchParams();
  const { hash } = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  return (session: SessionInfo) => {
    qc.setQueryData(keys.session, session);
    leaveTyping();
    const next = safeNext(params.get("next"));
    navigate(next === "/" ? next : next + hash, { replace: true });
  };
}

/**
 * After the right password of an account with two-step sign-in (ADR-016 §1, 2026-12-18): there is no session yet. The
 * server remembers this browser for 5 minutes; after that, or after five wrong codes, the password comes first again.
 */
function SecondStep({ ways, onBack }: { ways: SecondStepWays; onBack: () => void }) {
  const signedIn = useSignedIn();
  const [code, setCode] = useState("");
  const withPasskey = ways.passkey && passkeysSupported();
  const send = useMutation({
    mutationFn: async (how: "code" | "passkey") =>
      how === "code"
        ? request<SessionInfo>("/auth/second-step", { method: "POST", json: { code } })
        : request<SessionInfo>("/auth/second-step/passkey", { method: "POST", json: await askPasskey("/auth/second-step/passkey/options") }),
    onSuccess: signedIn,
    onError: () => setCode(""),
  });
  const over = send.error instanceof ApiError && send.error.code === "second_step_expired";
  return (
    <main className="login">
      <form
        className="card"
        aria-labelledby="second-title"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          if (secondCodeReady(code) && !send.isPending) send.mutate("code");
        }}
      >
        <div className="row" style={{ gap: 12 }}>
          <BrandMark size={36} />
          <div>
            <h1 id="second-title" style={{ fontSize: "1.3rem" }}>
              One more step
            </h1>
            <p className="muted small">The password is right. Now show that it is you.</p>
          </div>
        </div>
        {!over && (
          <>
            {withPasskey && (
              <>
                <button type="button" className="btn primary" disabled={send.isPending} onClick={() => send.mutate("passkey")}>
                  {send.isPending && send.variables === "passkey" ? "Waiting for the passkey…" : "Use a passkey"}
                </button>
                <div className="or-line" aria-hidden="true">
                  or
                </div>
              </>
            )}
            <SecondCode ways={ways} code={code} setCode={setCode} autoFocus={!withPasskey} />
            {ways.passkey && !withPasskey && <p className="tiny muted">Your passkey does not work in this browser.</p>}
          </>
        )}
        {send.error && <ErrorNote error={browserError(send.error)} />}
        {!over && (
          <button type="submit" className={withPasskey ? "btn" : "btn primary"} disabled={send.isPending || !secondCodeReady(code)}>
            {send.isPending && send.variables === "code" ? "Checking…" : "Sign in"}
          </button>
        )}
        <div className="row">
          <button type="button" className={over ? "btn primary" : "btn small ghost"} onClick={onBack}>
            {over ? "Start again" : "Back to the password"}
          </button>
        </div>
        {!over && <p className="tiny muted">Lost everything, the recovery codes too? Write to the operator.</p>}
        <OperatorNote />
      </form>
    </main>
  );
}

interface PasskeyOptions {
  challenge_id: string;
  options: Record<string, unknown>;
}

/** The passkey button and, where the browser offers it, passkeys in the username field (autofill). */
function usePasskeySignIn(done: (s: SessionInfo) => void) {
  const where: "here" | "ip" | "none" = !passkeysSupported() ? "none" : onIpAddress() ? "ip" : "here";
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  const [autofill, setAutofill] = useState(false);
  const pending = useRef<AbortController | null>(null);

  async function finish(opts: PasskeyOptions, credential: Record<string, unknown>) {
    done(await request<SessionInfo>("/auth/passkey/login", { method: "POST", json: { challenge_id: opts.challenge_id, credential } }));
  }

  useEffect(() => {
    if (where !== "here") return;
    let stopped = false;
    void (async () => {
      if (!(await autofillAvailable()) || stopped) return;
      setAutofill(true);
      try {
        const opts = await request<PasskeyOptions>("/auth/passkey/login/options", { method: "POST" });
        if (stopped) return;
        const ctrl = new AbortController();
        pending.current = ctrl;
        const credential = await getPasskey(opts.options, ctrl.signal);
        await finish(opts, credential);
      } catch (e) {
        // A cancelled autofill is silent; the button and the password stay.
        if (!stopped && !(e instanceof DOMException)) setError(browserError(e));
      }
    })();
    return () => {
      stopped = true;
      pending.current?.abort();
    };
  }, [where]);

  async function start() {
    pending.current?.abort(); // the browser allows one prompt at a time
    pending.current = null;
    setBusy(true);
    setError(null);
    try {
      const opts = await request<PasskeyOptions>("/auth/passkey/login/options", { method: "POST" });
      await finish(opts, await getPasskey(opts.options));
    } catch (e) {
      setError(browserError(e));
    } finally {
      setBusy(false);
    }
  }

  return { where, busy, error, autofill, start };
}

function SetupElsewhere({ refusal }: { refusal: Refusal }) {
  return (
    <div className="card stack" role="status">
      <h1 style={{ fontSize: "1.3rem" }}>RecallSpring has no account yet</h1>
      {refusal === "needs_code" ? (
        <p className="small">
          Open the setup link the install printed. Lost it? On the computer RecallSpring runs on, run{" "}
          <span className="mono">recallspring setup-link</span> (in Docker: <span className="mono">~/RecallSpring/recallspring setup-link</span>).
        </p>
      ) : refusal === "not_local" ? (
        <p className="small">
          For safety, the first account can only be created on the computer RecallSpring runs on. Open{" "}
          <span className="mono">http://127.0.0.1:4318/</span> there.
        </p>
      ) : (
        <p className="small">
          Create the account on the server with <span className="mono">recallspring create-owner --username &lt;name&gt;</span>.
        </p>
      )}
    </div>
  );
}

/** ``noAccount``: what someone without an account can do here, if anything. */
function SignIn({ noAccount, forgot, onSecondStep }: {
  noAccount: "sign-up" | "invitation" | null;
  forgot: boolean;
  onSecondStep: (ways: SecondStepWays) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [params] = useSearchParams();
  // Sent here by an assistant's Connect (Claude, ChatGPT): its consent page waits behind the sign-in.
  const fromAssistant = safeNext(params.get("next")).startsWith("/oauth/consent");
  const signedIn = useSignedIn();
  const login = useMutation({
    mutationFn: () => request<SessionInfo | { second_step: SecondStepWays }>("/auth/login", { method: "POST", json: { username, password } }),
    onSuccess: (r) => ("second_step" in r ? onSecondStep(r.second_step) : signedIn(r)),
  });
  const passkey = usePasskeySignIn(signedIn);

  function submit(e: FormEvent) {
    e.preventDefault();
    login.mutate();
  }

  return (
    <main className="login">
      <form className="card" onSubmit={submit} aria-labelledby="login-title">
        <div className="row" style={{ gap: 12 }}>
          <BrandMark size={36} />
          <div>
            <h1 id="login-title" style={{ fontSize: "1.3rem" }}>
              RecallSpring
            </h1>
            <p className="muted small">Sign in to your study records.</p>
          </div>
        </div>
        {params.get("account") === "deleted" && (
          <p className="notice small" role="status" style={{ margin: 0 }}>
            Your account was deleted. Everything of yours is removed within 24 hours.
          </p>
        )}
        <label className="field">
          Username
          <input type="text" autoComplete={passkey.autofill ? "username webauthn" : "username"} value={username} onChange={(e) => setUsername(e.target.value)} required autoFocus />
        </label>
        <label className="field">
          Password
          <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        </label>
        {login.error && <ErrorNote error={login.error} />}
        <button type="submit" className="btn primary" disabled={login.isPending}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </button>
        {forgot && (
          <p className="small" style={{ margin: 0 }}>
            <Link to={`/forgot-password${nextParam(params)}`}>Forgot your password?</Link>
          </p>
        )}
        {passkey.where === "here" && (
          <>
            <div className="or-line" aria-hidden="true">
              or
            </div>
            <button type="button" className="btn" onClick={() => passkey.start()} disabled={passkey.busy}>
              {passkey.busy ? "Waiting for the passkey…" : "Sign in with a passkey"}
            </button>
            {passkey.error && <ErrorNote error={passkey.error} />}
          </>
        )}
        {passkey.where === "ip" && (
          <p className="notice small" style={{ margin: 0 }}>
            Passkeys work at <span className="mono">localhost{window.location.port ? `:${window.location.port}` : ""}</span>, not at{" "}
            {window.location.hostname}. <a href={localhostUrl()}>Open there</a>
          </p>
        )}
        <p className="muted tiny">This sign-in is RecallSpring's own. It is separate from any AI assistant or provider.</p>
        {noAccount === "sign-up" && (
          <p className="small no-account" style={{ margin: 0 }}>
            No account yet? <Link to={`/sign-up${nextParam(params)}`}>Create an account</Link>
            {fromAssistant ? ". Then you go on connecting your assistant." : "."}
          </p>
        )}
        {noAccount === "invitation" && (
          <p className="small no-account" style={{ margin: 0 }}>
            No account yet? <Link to={`/request-invitation${nextParam(params)}`}>Request an invitation</Link>
            {fromAssistant ? ". Once you have an account, connect your assistant again." : "."}
          </p>
        )}
        <OperatorNote />
      </form>
    </main>
  );
}
