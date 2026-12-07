import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { ApiError, request } from "../api";
import { ErrorNote, Loading } from "../components/ui";
import type { SignInRequest } from "../types";
import { Frame } from "./Join";

/**
 * RecallSpring's sign-in page for assistants (OAuth, ADR-016 §9, 2026-12-07). An assistant sends the learner to
 * `/oauth/authorize`; the server checks the app and its return address and sends the browser here with a request id
 * (`?request=…`), or with `?problem=…` when the request cannot be used. Signed out, the normal sign-in comes first and
 * returns here. Allow or Cancel sends the browser back to the app, at the address the server checked.
 */

const PROBLEMS: Record<string, string> = {
  redirect_uri: "The app asked to send you back to an address it did not register.",
  unknown_app: "RecallSpring does not know the app that sent you here.",
  metadata_address: "The app's description is not at an address RecallSpring may read.",
  metadata_unavailable: "RecallSpring could not read the app's description.",
  metadata_too_large: "The app's description is too large.",
  metadata_mismatch: "The app's description does not match the app.",
  metadata_confidential: "The app needs a secret; RecallSpring offers sign-in to apps without one.",
  metadata_redirects: "The app's description names a return address RecallSpring does not accept.",
  not_offered: "Assistants cannot sign in on this server.",
  busy: "Too many sign-in requests came from your address. Wait a minute.",
};

function Problem({ reason }: { reason: string }) {
  return (
    <Frame title="This sign-in request cannot be used">
      <p className="small">
        {PROBLEMS[reason] ?? "The app that sent you here asked in a way RecallSpring does not accept."} Nothing was shared. Go back to the app and try
        again; if it keeps happening, the app may not work with RecallSpring.
      </p>
      <p className="tiny muted" style={{ margin: 0 }}>
        For the app&apos;s developer: <code>{reason}</code>
      </p>
    </Frame>
  );
}

function title(r: SignInRequest): string {
  if (r.known) return `${r.name} wants to use your RecallSpring`;
  if (r.on_this_computer) return `An app on your computer calling itself “${r.client_name}” wants to use your RecallSpring`;
  return `An app calling itself “${r.client_name}” wants to use your RecallSpring`;
}

export function ConsentPage() {
  const [params] = useSearchParams();
  const problem = params.get("problem");
  const id = params.get("request");
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [leaving, setLeaving] = useState(false);
  const view = useQuery({
    queryKey: ["sign-in-request", id],
    queryFn: () => request<SignInRequest>("/oauth/request", { method: "POST", json: { request: id } }),
    enabled: !!id && !problem,
    retry: false,
    staleTime: Infinity,
  });
  const decide = useMutation({
    mutationFn: (allow: boolean) =>
      request<{ redirect_to: string }>(allow ? "/oauth/request/allow" : "/oauth/request/deny", { method: "POST", json: { request: id } }),
    onSuccess: (r) => {
      setLeaving(true);
      window.location.assign(r.redirect_to); // the app's return address, checked by the server
    },
  });
  const signOut = useMutation({
    mutationFn: () => request<void>("/auth/logout", { method: "POST" }),
    onSettled: () => {
      qc.clear();
      navigate(`/login?next=${encodeURIComponent(`/oauth/consent?request=${id ?? ""}`)}`, { replace: true });
    },
  });

  if (problem) return <Problem reason={problem} />;
  if (!id) return <Problem reason="missing_request" />;
  if (view.isPending) {
    return (
      <main className="login">
        <Loading />
      </main>
    );
  }
  if (view.error) {
    const gone = view.error instanceof ApiError && view.error.code === "sign_in_request_gone";
    return (
      <Frame title={gone ? "This sign-in request was already answered or expired" : "Sign in an assistant"}>
        {gone ? <p className="small">Start again from your assistant. Nothing was shared.</p> : <ErrorNote error={view.error} />}
      </Frame>
    );
  }
  const r = view.data;
  const busy = decide.isPending || leaving;
  return (
    <Frame title={title(r)}>
      <p className="small muted" style={{ margin: 0 }}>
        Signed in as <strong>{r.username}</strong> ·{" "}
        <button type="button" className="link-button" onClick={() => signOut.mutate()} disabled={signOut.isPending || busy}>
          Not you?
        </button>
      </p>
      {!r.known && !r.on_this_computer && (
        <p className="notice warn small" style={{ margin: 0 }}>
          RecallSpring does not know this app. It would return you to <strong>{r.return_host}</strong>. Allow it only if you added it yourself just
          now.
        </p>
      )}
      <div className="small">
        <strong>It will be able to</strong>
        <ul style={{ margin: "4px 0 8px", paddingLeft: 20 }}>
          <li>read your courses, material, notes, plans and progress</li>
          <li>save your answers word for word, its grades with evidence, questions and notes</li>
        </ul>
        <strong>It cannot</strong>
        <ul style={{ margin: "4px 0 0", paddingLeft: 20 }}>
          <li>delete anything, change your settings, or see your password or API keys</li>
        </ul>
      </div>
      <p className="tiny muted" style={{ margin: 0 }}>
        {r.on_this_computer
          ? `Returns you to an app on this computer. Allow only if you started the sign-in from ${r.known ? r.name : "it"} just now.`
          : `${r.known ? `Its grades are labelled ${r.name}. ` : ""}Returns you to ${r.return_host}.`}{" "}
        Disconnect any time in Settings › Assistants.
      </p>
      {decide.error && <ErrorNote error={decide.error} />}
      <div className="row" style={{ gap: 8, justifyContent: "flex-end", flexWrap: "wrap" }}>
        <button type="button" className="btn" disabled={busy} onClick={() => decide.mutate(false)}>
          Cancel
        </button>
        <button type="button" className="btn primary" disabled={busy} onClick={() => decide.mutate(true)} autoFocus>
          {leaving ? "Returning…" : "Allow"}
        </button>
      </div>
    </Frame>
  );
}
