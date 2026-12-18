import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { request } from "../api";
import { ErrorNote, Loading } from "../components/ui";
import { Frame, takeHashCode } from "./Join";

interface MailLink {
  valid: boolean;
  purpose: "undo" | "cancel_link" | "cancel_removal" | null;
  username: string | null;
  address: string | null;
}

/**
 * `/from-email#code=…` (ADR-016 §1, 2026-12-18): a link from a message about the account. Opening it changes nothing,
 * since mail programs open links on their own; the button does. No sign-in is needed: the message is the proof.
 */
export function FromEmailPage() {
  const [code] = useState(() => takeHashCode("code"));
  const qc = useQueryClient();
  const check = useQuery({
    queryKey: ["mail-link", code],
    queryFn: () => request<MailLink>("/auth/mail-link", { method: "POST", json: { code } }),
    enabled: !!code,
    retry: false,
    staleTime: Infinity,
  });
  const use = useMutation({
    mutationFn: () => request<{ purpose: string; done: boolean }>("/auth/mail-link/use", { method: "POST", json: { code } }),
    onSuccess: (r) => {
      if (r.purpose === "undo") qc.removeQueries({ queryKey: ["session"] }); // this browser may have been signed out too
    },
  });
  if (code && check.isPending) {
    return (
      <main className="login">
        <Loading />
      </main>
    );
  }
  if (check.error) {
    return (
      <Frame title="A link from a message">
        <ErrorNote error={check.error} />
      </Frame>
    );
  }
  const link = check.data;
  if (!code || !link?.valid) {
    return (
      <Frame title="This link no longer works">
        <p className="small">It was already used or it expired. If something about your account worries you, sign in and change your password.</p>
        <p className="small">
          <Link to="/login">Sign in</Link>
        </p>
      </Frame>
    );
  }
  if (link.purpose === "cancel_removal") {
    if (use.data) {
      return use.data.done ? (
        <Frame title="Two-step sign-in stays on">
          <p className="small">Nobody turns it off for {link.username}. The operator is told.</p>
        </Frame>
      ) : (
        <Frame title="It was already turned off">
          <p className="small">
            The password alone opens the account {link.username} now. If you did not ask for this, sign in, change the password and turn two-step sign-in on again in Settings, and write
            to the operator of this RecallSpring.
          </p>
          <p className="small">
            <Link to="/login">Sign in</Link>
          </p>
        </Frame>
      );
    }
    return (
      <Frame title="Keep two-step sign-in on?" sub={`For ${link.username}.`}>
        <p className="small">
          The operator is turning it off because they were told that the app, passkeys and recovery codes are lost. Stop it if you did not ask for it, or if you found a recovery code.
        </p>
        {use.error && <ErrorNote error={use.error} />}
        <button type="button" className="btn danger" disabled={use.isPending} onClick={() => use.mutate()}>
          {use.isPending ? "Stopping…" : "Stop it"}
        </button>
        <p className="tiny muted">If you asked for it, close this page.</p>
      </Frame>
    );
  }
  if (link.purpose === "cancel_link") {
    if (use.data) {
      return use.data.done ? (
        <Frame title="The link is cancelled">
          <p className="small">Nobody can set a new password for {link.username} with it. The operator is told.</p>
        </Frame>
      ) : (
        <Frame title="The link was already used">
          <p className="small">
            Someone has set a new password for {link.username} with it. If it was not you, write to the operator of this RecallSpring at once.
          </p>
        </Frame>
      );
    }
    return (
      <Frame title="Cancel the sign-in link?" sub={`For ${link.username}.`}>
        <p className="small">The operator made a link that can set a new password for your account. Cancel it if you did not ask for it.</p>
        {use.error && <ErrorNote error={use.error} />}
        <button type="button" className="btn danger" disabled={use.isPending} onClick={() => use.mutate()}>
          {use.isPending ? "Cancelling…" : "Cancel the link"}
        </button>
        <p className="tiny muted">If you asked for it, close this page.</p>
      </Frame>
    );
  }
  if (use.data) {
    return (
      <Frame title="Your address is back">
        <p className="small">
          Messages about {link.username} go to {link.address} again, and everyone was signed out. Now sign in, change your password, and confirm the address in Settings ›
          Account &amp; system › Sign-in. Until then a forgotten password cannot be replaced by email; if you cannot sign in, write to the operator of this RecallSpring.
        </p>
        <p className="small">
          <Link to="/login">Sign in</Link>
        </p>
      </Frame>
    );
  }
  return (
    <Frame title="Put your address back?" sub={`For ${link.username}.`}>
      <p className="small" style={{ overflowWrap: "anywhere" }}>
        Messages about the account go to {link.address} again, and everyone is signed out of it. Do this if you did not change the address yourself.
      </p>
      {use.error && <ErrorNote error={use.error} />}
      <button type="button" className="btn primary" disabled={use.isPending} onClick={() => use.mutate()}>
        {use.isPending ? "Putting it back…" : "Put it back"}
      </button>
      <p className="tiny muted">If you changed it yourself, close this page.</p>
    </Frame>
  );
}
