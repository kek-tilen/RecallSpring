import { useMutation } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { ApiError, request } from "../api";
import { useBrowserCheck } from "../browserCheck";
import { trapped } from "../components/PublicCheck";
import { ErrorNote, Loading } from "../components/ui";
import type { SessionInfo } from "../types";
import { AddressFields, Frame, JoinPanel, SentCode, useNewAccount, useSignedIn } from "./Join";
import { nextParam, safeNext, useSetupStatus } from "./Login";

const has = (error: Error | null, code: string) => error instanceof ApiError && error.code === code;

/**
 * `/sign-up`: an account without an invitation, while the operator has it open (ADR-016 §1, 2026-12-19). First the
 * address and the code sent to it, then the same form as with an invitation. Someone sent here by an assistant's
 * Connect goes back to its consent page; everyone else starts with the first steps.
 */
export function SignUpPage() {
  const setup = useSetupStatus();
  const [params] = useSearchParams();
  const signedIn = useSignedIn();
  const account = useNewAccount();
  const [address, setAddress] = useState("");
  const [started, setStarted] = useState<{ token: string; address: string } | null>(null);
  const [asking, setAsking] = useState(true); // which of the two steps shows; the token stays for another address
  const [code, setCode] = useState("");
  const next = safeNext(params.get("next"));
  const check = useBrowserCheck();
  const trap = useRef<HTMLInputElement>(null);
  const send = useMutation({
    mutationFn: (email: string) =>
      check.send((c) =>
        request<{ token: string }>("/auth/sign-up/email", { method: "POST", json: { email, token: started?.token ?? null, check: c, ...trapped(trap) } }),
      ),
    onSuccess: ({ token }, email) => {
      setStarted({ token, address: email });
      setAsking(false);
      setCode("");
      finish.reset();
    },
  });
  const finish = useMutation({
    mutationFn: () =>
      request<SessionInfo>("/auth/sign-up", { method: "POST", json: { token: started?.token, email_code: code, ...account.body } }),
    onSuccess: (s) => signedIn(s, next.startsWith("/oauth/consent") ? next : "/welcome"),
    onError: (e) => {
      if (!has(e, "sign_up_expired")) return;
      setStarted(null); // too late: the address comes first again; what was typed into the form stays
      setAsking(true);
    },
  });
  const back = nextParam(params);
  if (setup.isPending) {
    return (
      <main className="login">
        <Loading />
      </main>
    );
  }
  if (has(send.error, "sign_up_closed") || has(finish.error, "sign_up_closed") || (!started && !finish.error && setup.data?.sign_up !== true)) {
    const invitations = setup.data?.invitation_requests === true;
    return (
      <Frame title="New accounts are closed right now" sub={invitations ? "You can still ask for an invitation." : undefined}>
        {invitations && (
          <Link className="btn primary" to={`/request-invitation${back}`}>
            Request an invitation
          </Link>
        )}
        <p className="small" style={{ margin: 0 }}>
          Already have an account? <Link to={`/login${back}`}>Back to sign in</Link>
        </p>
      </Frame>
    );
  }
  const sent = asking ? null : started;
  const ready = account.filled && code.length === 6;
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!sent) {
      if (!send.isPending) send.mutate(address.trim());
    } else if (ready && !finish.isPending) finish.mutate();
  }
  return (
    <JoinPanel
      title="Create your account"
      sub="RecallSpring keeps your material, plans your reviews and works with your own AI assistant."
      heading={sent ? "Your new account" : "Your email address"}
      withAi
      onSubmit={submit}
    >
      {sent ? (
        <>
          <SentCode
            code={code}
            setCode={setCode}
            address={sent.address}
            busy={send.isPending}
            error={send.error}
            onResend={() => send.mutate(sent.address)}
            onOther={() => setAsking(true)}
            check={check}
          />
          {account.fields}
          {finish.error && <ErrorNote error={finish.error} />}
          <button type="submit" className="btn primary" disabled={finish.isPending || !ready}>
            {finish.isPending ? "Creating your account…" : "Create account"}
          </button>
        </>
      ) : (
        <AddressFields address={address} setAddress={setAddress} busy={send.isPending} error={send.error ?? finish.error} check={check} trap={trap} />
      )}
      <p className="small" style={{ margin: 0 }}>
        Already have an account? <Link to={`/login${back}`}>Back to sign in</Link>
      </p>
    </JoinPanel>
  );
}
