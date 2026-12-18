import { useState } from "react";
import { request } from "../api";
import { getPasskey } from "../passkey";
import type { SecondStepWays } from "../types";

/** What the server takes as a passkey's answer. */
export interface PasskeyAnswer {
  challenge_id: string;
  credential: Record<string, unknown>;
}

/** Ask the browser for a passkey, with the options this path gives. */
export async function askPasskey(path: string, json?: unknown): Promise<PasskeyAnswer> {
  const opts = await request<{ challenge_id: string; options: Record<string, unknown> }>(path, { method: "POST", json });
  return { challenge_id: opts.challenge_id, credential: await getPasskey(opts.options) };
}

/** Six digits of the app, or all 16 characters of a recovery code (however it was typed). */
export function secondCodeReady(code: string): boolean {
  const plain = code.replace(/[\s\-–—]/g, "");
  return /^\d{6}$/.test(plain) || plain.length === 16;
}

/**
 * The second step as a code (ADR-016 §1, 2026-12-18): from the authenticator app, or a recovery code when the app is
 * not at hand. The server tells the two apart by their length.
 */
export function SecondCode({ ways, code, setCode, autoFocus = false }: { ways: Pick<SecondStepWays, "app">; code: string; setCode: (v: string) => void; autoFocus?: boolean }) {
  const [recovery, setRecovery] = useState(!ways.app);
  return (
    <div className="stack" style={{ gap: 6 }}>
      {recovery ? (
        <label className="field">
          Recovery code
          <input
            key="recovery"
            type="text"
            className="mono"
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            maxLength={40}
            placeholder="XXXX-XXXX-XXXX-XXXX"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            autoFocus={autoFocus}
          />
          <span className="hint">One of the ten you saved. Each works once.</span>
        </label>
      ) : (
        <label className="field">
          Code from your authenticator app
          <input
            key="app"
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            className="mono"
            maxLength={8}
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
            autoFocus={autoFocus}
            style={{ maxWidth: 160 }}
          />
        </label>
      )}
      {ways.app && (
        <div className="row">
          <button
            type="button"
            className="btn small ghost"
            onClick={() => {
              setCode("");
              setRecovery(!recovery);
            }}
          >
            {recovery ? "Use the app instead" : "Use a recovery code instead"}
          </button>
        </div>
      )}
    </div>
  );
}
