import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useLocation } from "react-router";
import { request } from "../api";
import { dateLabel, plural } from "../format";
import { passkeyAddress, passkeysSupported } from "../passkey";
import { keys, useSession } from "../queries";
import type { SecondStepView, SignInView } from "../types";
import { CopyButton } from "./Copy";
import { OpensAccount } from "./OpensAccount";
import { ConfirmItIsYou, confirmedNow, passkeyHere, signInKey } from "./SignInRows";
import { ErrorNote } from "./ui";
import "./TwoStep.css";

type On = Extract<SecondStepView, { on: true }>;

interface AppStart {
  key: string;
  link: string;
  qr: string[];
}

type Screen =
  | { at: "start" }
  | { at: "app"; start: AppStart }
  | { at: "codes"; codes: string[]; first: boolean }
  | { at: "done"; signedOut: number }
  | { at: "off" };

type Action = "app" | "codes" | "remove-app" | "turn-off";

function summary(v: SignInView): string {
  const s = v.second_step;
  if (!s?.on) return s?.required ? "Off · needed before you can manage this server" : "Off · your password alone opens your account";
  const ways = [s.app_added_at && "authenticator app", v.passkeys.length > 0 && plural(v.passkeys.length, "passkey")].filter(Boolean).join(" and ");
  return `On${ways ? ` · ${ways}` : ""} · ${plural(s.codes_left, "recovery code")} left`;
}

/**
 * Settings › Sign-in › Two-step sign-in (ADR-016 §1, 2026-12-18). After the password RecallSpring asks for a code from an
 * authenticator app, a passkey or a recovery code. Turned on only once the learner says the recovery codes are saved.
 */
export function TwoStepRow({ v }: { v: SignInView }) {
  // A link from Today or Settings › Server (/settings#two-step) comes before this row has loaded.
  const linked = useLocation().hash === "#two-step";
  const [open, setOpen] = useState(linked);
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (linked) row.current?.scrollIntoView?.({ block: "start" });
  }, [linked]);
  const s = v.second_step;
  if (!s) return null;
  return (
    <div id="two-step" ref={row}>
      <div className="settings-row">
        <span>
          <h3 className="settings-row-title">Two-step sign-in</h3>
          <span className="small muted">{summary(v)}</span>
        </span>
        <button
          type="button"
          className="btn small"
          aria-expanded={open}
          aria-label={`${open ? "Close" : s.on ? "Manage" : "Turn on"} two-step sign-in`}
          onClick={() => setOpen(!open)}
        >
          {open ? "Close" : s.on ? "Manage" : "Turn on"}
        </button>
      </div>
      {!open && s.on && <Problem s={s} />}
      {open && <TwoStep v={v} onClose={() => setOpen(false)} />}
    </div>
  );
}

/** What needs the learner, also while the row is closed. */
function Problem({ s }: { s: On }) {
  const text = !s.app_readable
    ? "Codes from your authenticator app do not work here: the server was restored without the key they need. Set the app up again."
    : s.app_stopped
      ? "Codes from your authenticator app are stopped after too many wrong ones. Sign in with a passkey or a recovery code and they work again."
      : s.codes_restored
        ? "RecallSpring was restored from a backup, so recovery codes you used since then would work again. Make new ones."
        : s.few_codes
          ? `${s.codes_left === 0 ? "No recovery codes are" : `Only ${plural(s.codes_left, "recovery code")} ${s.codes_left === 1 ? "is" : "are"}`} left. Make ten new ones.`
          : null;
  if (!text) return null;
  return <div className="notice warn small">{text}</div>;
}

function TwoStep({ v, onClose }: { v: SignInView; onClose: () => void }) {
  const qc = useQueryClient();
  const [screen, setScreen] = useState<Screen>({ at: "start" });
  const [waiting, setWaiting] = useState<Action | null>(null); // until "Confirm it is you" is done
  const setView = (next: SignInView) => {
    qc.setQueryData(signInKey, next);
    void qc.invalidateQueries({ queryKey: ["dashboard"] });
    // What was closed to the operator of a Cloud server opens now, without reloading the page.
    void qc.invalidateQueries({ queryKey: keys.backup });
    void qc.invalidateQueries({ queryKey: ["server"] });
  };
  const run = useMutation({
    mutationFn: async (what: Action) => {
      if (what === "app") setScreen({ at: "app", start: await request<AppStart>("/auth/second-step/app", { method: "POST" }) });
      else if (what === "codes") {
        const r = await request<{ recovery_codes: string[] }>("/auth/second-step/codes", { method: "POST" });
        setScreen({ at: "codes", codes: r.recovery_codes, first: !v.second_step?.on });
      } else {
        setView(await request<SignInView>(what === "turn-off" ? "/auth/second-step" : "/auth/second-step/app", { method: "DELETE" }));
        setScreen({ at: "start" });
      }
    },
  });
  function start(what: Action) {
    run.reset();
    if (confirmedNow(qc.getQueryData<SignInView>(signInKey))) run.mutate(what);
    else setWaiting(what);
  }

  if (waiting) {
    return (
      <ConfirmItIsYou
        v={v}
        why="Before two-step sign-in is changed."
        onCancel={() => setWaiting(null)}
        onConfirmed={(next) => {
          qc.setQueryData(signInKey, next);
          setWaiting(null);
          run.mutate(waiting);
        }}
      />
    );
  }
  if (screen.at === "app") {
    return (
      <AddApp
        start={screen.start}
        onCancel={() => setScreen({ at: "start" })}
        onAdded={(codes, next) => {
          setView(next);
          setScreen(codes ? { at: "codes", codes, first: true } : { at: "start" });
        }}
      />
    );
  }
  if (screen.at === "codes") {
    return (
      <SaveCodes
        codes={screen.codes}
        first={screen.first}
        onCancel={() => setScreen({ at: "start" })}
        onSaved={(signedOut, next) => {
          setView(next);
          setScreen(screen.first ? { at: "done", signedOut } : { at: "start" });
        }}
      />
    );
  }
  if (screen.at === "done") {
    return (
      <div className="assistant-steps stack" style={{ gap: 10 }}>
        <h4 className="backup-key-title" role="status">
          Two-step sign-in is on
        </h4>
        <p className="small" style={{ margin: 0 }}>
          {screen.signedOut > 0 ? `${plural(screen.signedOut, "other browser")} signed out. ` : ""}From now on your password needs a second step. A passkey alone still signs you in, since it
          already checks your device and you.
        </p>
        <OpensAccount lead="These also open your account. Remove what you do not know." none="No assistants' tokens open your account." />
        <div className="row">
          <button type="button" className="btn primary small" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    );
  }
  const s = v.second_step;
  return (
    <div className="assistant-steps stack" style={{ gap: 12 }}>
      {s?.on ? <Manage v={v} s={s} busy={run.isPending} start={start} screen={screen} setScreen={setScreen} /> : <Choose v={v} busy={run.isPending} start={start} />}
      {run.error && <ErrorNote error={run.error} />}
    </div>
  );
}

function Choose({ v, busy, start }: { v: SignInView; busy: boolean; start: (what: Action) => void }) {
  const here = passkeyHere(v);
  return (
    <>
      <p className="small" style={{ margin: 0 }}>
        After your password, RecallSpring asks for a second step that a stolen password does not give. Choose one; you can add the other later.
      </p>
      <div className="two-step-choice">
        <div>
          <h4 className="settings-row-title">A passkey</h4>
          <p className="small muted">
            {here
              ? "The one you already have. It also stops fake sign-in pages, and you need no app."
              : passkeysSupported() && passkeyAddress(v.remote_host)
                ? "The easiest and safest. Add one under Passkeys first, then come back here."
                : "Passkeys do not work in this browser or at this address."}
          </p>
          <button type="button" className="btn primary small" disabled={!here || busy} onClick={() => start("codes")}>
            Use my passkey
          </button>
        </div>
        <div>
          <h4 className="settings-row-title">An authenticator app</h4>
          <p className="small muted">A phone app or password manager that shows a new six-digit code every 30 seconds.</p>
          <button type="button" className="btn small" disabled={busy} onClick={() => start("app")}>
            Set up an app
          </button>
        </div>
      </div>
    </>
  );
}

function Manage({ v, s, busy, start, screen, setScreen }: {
  v: SignInView;
  s: On;
  busy: boolean;
  start: (what: Action) => void;
  screen: Screen;
  setScreen: (s: Screen) => void;
}) {
  return (
    <>
      <Problem s={s} />
      <ul className="passkey-list" aria-label="Your second steps">
        <li>
          <div className="settings-row">
            <span>
              <b className="small">Authenticator app</b>
              <span className="tiny muted">{s.app_added_at ? `Added ${dateLabel(s.app_added_at)}` : "None"}</span>
            </span>
            <span className="row" style={{ gap: 6, flexWrap: "nowrap" }}>
              <button type="button" className="btn small" disabled={busy} onClick={() => start("app")}>
                {s.app_added_at ? "Replace the app" : "Add an app"}
              </button>
              {s.app_added_at && v.passkeys.length > 0 && (
                <button type="button" className="btn small" disabled={busy} onClick={() => start("remove-app")}>
                  Remove the app
                </button>
              )}
            </span>
          </div>
        </li>
        <li>
          <div className="settings-row">
            <span>
              <b className="small">Passkeys</b>
              <span className="tiny muted">{v.passkeys.length ? `${plural(v.passkeys.length, "passkey")}, managed under Passkeys` : "None yet · add one under Passkeys"}</span>
            </span>
          </div>
        </li>
        <li>
          <div className="settings-row">
            <span>
              <b className="small">Recovery codes</b>
              <span className="tiny muted">
                {s.codes_left} of {s.codes_total} left · made {dateLabel(s.codes_made_at)}
              </span>
            </span>
            <button type="button" className="btn small" disabled={busy} onClick={() => start("codes")}>
              Make new codes
            </button>
          </div>
        </li>
      </ul>
      {s.required ? (
        <p className="tiny muted" style={{ margin: 0 }}>
          The operator of this server needs two-step sign-in, so it cannot be turned off here. If you lose everything, run <code>recallspring remove-second-step</code> on the server.
        </p>
      ) : screen.at === "off" ? (
        <div className="notice small stack" style={{ gap: 8 }} role="alertdialog" aria-label="Turn off two-step sign-in">
          <span>Turn it off? Your password alone then opens your account again. The app and the recovery codes stop working; passkeys stay.</span>
          <span className="row">
            <button type="button" className="btn small danger" disabled={busy} onClick={() => start("turn-off")}>
              Turn it off
            </button>
            <button type="button" className="btn small" onClick={() => setScreen({ at: "start" })}>
              Keep it on
            </button>
          </span>
        </div>
      ) : (
        <div className="row">
          <button type="button" className="btn small" onClick={() => setScreen({ at: "off" })}>
            Turn off…
          </button>
        </div>
      )}
    </>
  );
}

/** The QR code, drawn from rows of 0 and 1 (dark on white in every theme: cameras need it). */
export function Qr({ rows, label }: { rows: string[]; label: string }) {
  const size = rows.length + 8; // four empty modules around it, as the standard asks
  const d = rows.flatMap((row, y) => [...row].map((dot, x) => (dot === "1" ? `M${x + 4} ${y + 4}h1v1h-1z` : ""))).join("");
  return (
    <svg className="two-step-qr" viewBox={`0 0 ${size} ${size}`} role="img" aria-label={label} shapeRendering="crispEdges">
      <rect width={size} height={size} fill="#fff" />
      <path d={d} fill="#000" />
    </svg>
  );
}

function AddApp({ start, onCancel, onAdded }: { start: AppStart; onCancel: () => void; onAdded: (codes: string[] | null, v: SignInView) => void }) {
  const [code, setCode] = useState("");
  const check = useMutation({
    mutationFn: () => request<{ recovery_codes: string[] | null; sign_in: SignInView }>("/auth/second-step/app/check", { method: "POST", json: { code } }),
    onSuccess: (r) => onAdded(r.recovery_codes, r.sign_in),
    onError: () => setCode(""),
  });
  return (
    <form
      className="assistant-steps stack"
      style={{ gap: 10 }}
      aria-labelledby="two-step-app-h"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        if (code.length === 6) check.mutate();
      }}
    >
      <h4 id="two-step-app-h" className="backup-key-title">
        Set up your authenticator app
      </h4>
      <div className="two-step-app">
        <Qr rows={start.qr} label="QR code for your authenticator app" />
        <div className="stack" style={{ gap: 8, minWidth: 0 }}>
          <p className="small" style={{ margin: 0 }}>
            Add an account in the app and scan this. On this phone, <a href={start.link}>open the app</a> instead, or type the key:
          </p>
          <div className="server-link">
            <span className="mono small two-step-key">{start.key.replace(/(.{4})(?=.)/g, "$1 ")}</span>
            <CopyButton text={start.key} label="Copy the key" className="btn small" />
          </div>
          <p className="tiny muted" style={{ margin: 0 }}>
            Show it to nobody: whoever has it can make your codes. It is not shown again.
          </p>
          <label className="field">
            The code the app shows now
            <input
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              className="mono"
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
              required
              style={{ maxWidth: 160 }}
            />
          </label>
        </div>
      </div>
      {check.error && <ErrorNote error={check.error} />}
      <div className="row">
        <button type="submit" className="btn primary small" disabled={check.isPending || code.length < 6}>
          {check.isPending ? "Checking…" : "Continue"}
        </button>
        <button type="button" className="btn small" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** The file holds what the learner needs to use the codes, and nothing about what RecallSpring keeps. */
export function codesFile(codes: string[], username: string, where: string): string {
  return [
    `RecallSpring recovery codes for ${username} at ${where}`,
    "",
    ...codes,
    "",
    "Each code works once, in place of the authenticator app or passkey, after your password.",
    "Keep them apart from your password, somewhere you can reach without this device.",
    "New codes replace these.",
    "",
  ].join("\r\n");
}

function SaveCodes({ codes, first, onCancel, onSaved }: { codes: string[]; first: boolean; onCancel: () => void; onSaved: (signedOut: number, v: SignInView) => void }) {
  const session = useSession();
  const [sure, setSure] = useState(false);
  const save = useMutation({
    mutationFn: () => request<{ signed_out: number; sign_in: SignInView }>("/auth/second-step/saved", { method: "POST" }),
    onSuccess: (r) => onSaved(r.signed_out, r.sign_in),
  });
  function download() {
    const text = codesFile(codes, session.data?.user.username ?? "", window.location.host);
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "recallspring-recovery-codes.txt";
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    title.current?.scrollIntoView?.({ block: "nearest" }); // the QR code before it was taller
  }, []);
  return (
    <div className="assistant-steps stack" style={{ gap: 10 }} role="group" aria-labelledby="two-step-codes-h">
      <h4 id="two-step-codes-h" className="backup-key-title" ref={title}>
        Save your recovery codes
      </h4>
      <p className="small" style={{ margin: 0 }}>
        Each one works once when your app or passkey is not at hand. They are shown only now. If you lose them together with your app and passkeys,{" "}
        {session.data?.user.operator ? "only a command on the server helps." : "only the operator can help, and that takes three days."}
      </p>
      <ul className="two-step-codes mono" aria-label="Recovery codes">
        {codes.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ul>
      <div className="row">
        <CopyButton text={codes.join("\n")} label="Copy all" className="btn small" />
        <button type="button" className="btn small" onClick={download}>
          Download
        </button>
      </div>
      <label className="row small" style={{ gap: 8 }}>
        <input type="checkbox" checked={sure} onChange={(e) => setSure(e.target.checked)} />
        I saved them where I can reach them without this device
      </label>
      {save.error && <ErrorNote error={save.error} />}
      <div className="row">
        <button type="button" className="btn primary small" disabled={!sure || save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? "Saving…" : first ? "Turn on two-step sign-in" : "Use the new codes"}
        </button>
        <button type="button" className="btn small" onClick={onCancel}>
          Cancel
        </button>
      </div>
      <p className="tiny muted" style={{ margin: 0 }}>
        {first ? "Nothing is on yet. Turning it on signs out every other browser and device." : "Your earlier codes work until you press the button, and never after."}
      </p>
    </div>
  );
}
