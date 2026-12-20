import { useState, type ReactNode } from "react";
import { request } from "../api";
import type { ServerAccount } from "../types";
import { ConfirmedForm } from "./ConfirmedForm";

const CHECKS = [
  ["in_person", "In person"],
  ["known_channel", "Through a contact I already had for them"],
  ["other", "Another way"],
] as const;

/** Before a sign-in link is made (ADR-016 §1, 2026-12-18). */
export function SignInLinkDialog({ account, onClose, onMade }: { account: ServerAccount; onClose: () => void; onMade: (code: string) => void }) {
  return (
    <CheckedAction
      title={`Make a sign-in link for ${account.username}?`}
      path={`/server/accounts/${account.id}/sign-in-link`}
      button={["Make the link", "Making…"]}
      onClose={onClose}
      onDone={(r) => {
        const { code } = r as { code: string | null };
        if (code) onMade(code);
        else onClose();
      }}
    >
      For when they forgot their password. Whoever opens the link can sign in as {account.username}, so first make sure the request came from
      them. They see in RecallSpring that you made it, and can cancel it.
      {account.second_step && " Two-step sign-in is on for them, so the link also asks for their second step."}
    </CheckedAction>
  );
}

/** Taking two-step sign-in off a learner who lost everything: 72 hours, and the learner can stop it. */
export function RemoveSecondStepDialog({ account, onClose, onDone }: { account: ServerAccount; onClose: () => void; onDone: () => void }) {
  return (
    <CheckedAction
      title={`Turn off two-step sign-in for ${account.username}?`}
      path={`/server/accounts/${account.id}/second-step-removal`}
      button={["Start the 72 hours", "Starting…"]}
      onClose={onClose}
      onDone={onDone}
    >
      Only when they lost their app, passkeys and all recovery codes. It happens after 72 hours and cannot be made faster: they get a message
      and can stop it, in case someone only pretends to be them. Then they sign in with the password alone.
    </CheckedAction>
  );
}

/**
 * Something that gives control of a learner's account: the operator says how they know the request came from the
 * learner and confirms it is them, like before deleting an account.
 */
function CheckedAction({ title, path, button, children, onClose, onDone }: {
  title: string;
  path: string;
  button: [string, string];
  children: ReactNode;
  onClose: () => void;
  onDone: (answer: unknown) => void;
}) {
  const [checked, setChecked] = useState<string | null>(null);
  return (
    <ConfirmedForm
      title={title}
      ready={checked !== null}
      button={button}
      action={async () => onDone(await request(path, { method: "POST", json: { checked } }))}
      onClose={onClose}
    >
      <p className="small" style={{ margin: 0 }}>
        {children}
      </p>
      <fieldset className="plain-fieldset">
        <legend>How did you check it is them?</legend>
        {CHECKS.map(([value, label]) => (
          <label key={value} className="row small" style={{ gap: 8 }}>
            <input type="radio" name="checked" value={value} checked={checked === value} onChange={() => setChecked(value)} />
            {label}
          </label>
        ))}
      </fieldset>
    </ConfirmedForm>
  );
}
