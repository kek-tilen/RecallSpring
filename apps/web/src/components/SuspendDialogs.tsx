import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { request } from "../api";
import { dateLabel } from "../format";
import type { ServerAccount, SuspensionGround } from "../types";
import { ConfirmedForm, nameMatches } from "./ConfirmedForm";
import { ErrorNote, Modal } from "./ui";
import "./SuspendDialogs.css";

/**
 * Settings › Server › Accounts: suspending a learner, resuming them and deleting their account (2026-12-20). The
 * learner always reads why. Deleting takes 14 days, in which they can take a copy of their data.
 */

export const GROUNDS: [SuspensionGround, string][] = [
  ["not_allowed", "Something the terms of use do not allow"],
  ["content", "Material that may not be kept here"],
  ["safety", "The safety of the server or of other people"],
  ["other", "Another reason"],
];
const MIN_REASON = 10;
const NOTICE_DAYS = 14;

interface Why {
  ground: SuspensionGround | null;
  reason: string;
  closed: boolean;
}
const NO_REASON: Why = { ground: null, reason: "", closed: false };
const given = (w: Why) => w.ground !== null && w.reason.trim().length >= MIN_REASON;
const whyBody = (w: Why) => ({ ground: w.ground, reason: w.reason.trim(), closed: w.closed });

function Reason({ value, onChange, label = "What happened" }: { value: string; onChange: (v: string) => void; label?: string }) {
  return (
    <label className="field">
      {label}
      <textarea rows={4} maxLength={2000} value={value} onChange={(e) => onChange(e.target.value)} />
      <span className="tiny muted dialog-hint">The learner reads this on their page and in the message. Say what it was and when, and do not name who told you.</span>
    </label>
  );
}

function WhyFields({ why, set }: { why: Why; set: (w: Why) => void }) {
  return (
    <>
      <fieldset className="plain-fieldset">
        <legend>Why?</legend>
        {GROUNDS.map(([value, label]) => (
          <label key={value} className="row small dialog-choice">
            <input type="radio" name="ground" value={value} checked={why.ground === value} onChange={() => set({ ...why, ground: value })} />
            {label}
          </label>
        ))}
      </fieldset>
      <Reason value={why.reason} onChange={(reason) => set({ ...why, reason })} />
      <label className="row small dialog-choice">
        <input type="checkbox" checked={why.closed} onChange={(e) => set({ ...why, closed: e.target.checked })} />
        <span>
          Somebody else got into this account: close it completely
          <span className="tiny muted" style={{ display: "block" }}>
            Then nobody signs in, also not the learner for a copy of their data.
          </span>
        </span>
      </label>
    </>
  );
}

export function SuspendDialog({ account, onClose, onDone }: { account: ServerAccount; onClose: () => void; onDone: () => void }) {
  const [why, setWhy] = useState(NO_REASON);
  const suspend = useMutation({
    mutationFn: () => request(`/server/accounts/${account.id}/suspend`, { method: "POST", json: whyBody(why) }),
    onSuccess: onDone,
  });
  return (
    <Modal open title={`Suspend ${account.username}?`} onClose={onClose}>
      <form
        className="stack"
        style={{ gap: 12 }}
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          if (given(why)) suspend.mutate();
        }}
      >
        <p className="small" style={{ margin: 0 }}>
          They are signed out and their assistants are disconnected at once. Nothing is deleted. They can still sign in to read why, export their
          data or delete the account, and nothing else until you resume it.
        </p>
        <WhyFields why={why} set={setWhy} />
        {suspend.error && <ErrorNote error={suspend.error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn danger" disabled={!given(why) || suspend.isPending}>
            {suspend.isPending ? "Suspending…" : "Suspend"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Only for an account that was closed completely: the old password may be in somebody else's hands. */
export function ResumeDialog({ account, onClose, onDone }: { account: ServerAccount; onClose: () => void; onDone: () => void }) {
  const [fresh, setFresh] = useState(true);
  const resume = useMutation({
    mutationFn: () => request(`/server/accounts/${account.id}/resume`, { method: "POST", json: { new_password: fresh } }),
    onSuccess: onDone,
  });
  return (
    <Modal open title={`Resume ${account.username}?`} onClose={onClose}>
      <p className="small" style={{ margin: 0 }}>
        This account was closed completely. After this everything in it works again
        {account.suspension?.delete_at ? ", and it will not be deleted." : "."}
      </p>
      <label className="row small dialog-choice">
        <input type="checkbox" checked={fresh} onChange={(e) => setFresh(e.target.checked)} />
        <span>
          The old password and passkeys stop working
          <span className="tiny muted" style={{ display: "block" }}>
            Keep this on when somebody else got in. Then make a sign-in link and give it to the learner in person or through a contact you already had:
            nothing else opens the account.
          </span>
        </span>
      </label>
      {resume.error && <ErrorNote error={resume.error} />}
      <div className="row" style={{ justifyContent: "flex-end" }}>
        <button type="button" className="btn" onClick={onClose}>
          Cancel
        </button>
        <button type="button" className="btn primary" disabled={resume.isPending} onClick={() => resume.mutate()}>
          {resume.isPending ? "Resuming…" : "Resume"}
        </button>
      </div>
    </Modal>
  );
}

const AT_ONCE = [
  ["asked", "They asked me to"],
  ["law", "The law does not let it wait"],
  ["safety", "Somebody would be in danger"],
] as const;
type AtOnce = (typeof AT_ONCE)[number][0];

/** Deleting a learner's account: in 14 days, or at once for one of three reasons. */
export function DeleteLearnerDialog({ account, onClose, onDone }: {
  account: ServerAccount;
  onClose: () => void;
  onDone: (how: "planned" | "deleted") => void;
}) {
  const planned = account.suspension?.delete_at ?? null;
  const [now, setNow] = useState(!!planned);
  const [atOnce, setAtOnce] = useState<AtOnce | null>(null);
  const [reason, setReason] = useState("");
  const [why, setWhy] = useState(NO_REASON);
  const [typed, setTyped] = useState("");
  const needsWhy = !account.suspension; // suspended already: the reason they were given stays
  const tell = atOnce === "law" || atOnce === "safety";
  const filled = now ? atOnce !== null && (!tell || reason.trim().length >= MIN_REASON) : !needsWhy || given(why);
  const day = dateLabel(new Date(Date.now() + NOTICE_DAYS * 86_400_000).toISOString());

  async function remove() {
    const username = typed.trim();
    if (now) {
      const json = { username, why: atOnce, ...(tell ? { reason: reason.trim() } : {}) };
      await request<void>(`/server/accounts/${account.id}/delete`, { method: "POST", json });
      onDone("deleted");
    } else {
      const json = { username, ...(needsWhy ? { suspend: whyBody(why) } : {}) };
      await request(`/server/accounts/${account.id}/plan-deletion`, { method: "POST", json });
      onDone("planned");
    }
  }
  return (
    <ConfirmedForm
      title={`Delete the account ${account.username}?`}
      ready={filled && nameMatches(typed, account.username)}
      button={now ? ["Delete now", "Deleting…"] : [`Delete on ${day}`, "Saving…"]}
      danger
      note="The server's backups keep a copy until they expire. The audit keeps only that an account was deleted, and when."
      action={remove}
      onClose={onClose}
    >
      {planned ? (
        <p className="small" style={{ margin: 0 }}>
          It will be deleted on {dateLabel(planned)}. Here you can delete it now instead.
        </p>
      ) : (
        <fieldset className="plain-fieldset">
          <legend>When?</legend>
          <label className="row small dialog-choice">
            <input type="radio" name="when" checked={!now} onChange={() => setNow(false)} />
            <span>
              In {NOTICE_DAYS} days, on {day}
              <span className="tiny muted" style={{ display: "block" }}>
                Suspended until then. They are told now and 3 days before, and can take a copy of their data. You can take it back.
              </span>
            </span>
          </label>
          <label className="row small dialog-choice">
            <input type="radio" name="when" checked={now} onChange={() => setNow(true)} /> Now
          </label>
        </fieldset>
      )}
      {now ? (
        <>
          <p className="small" style={{ margin: 0 }}>
            <strong>This cannot be undone.</strong> They are signed out at once. Within 24 hours everything of theirs is removed: courses, files,
            notes, answers, grades, chats, exams and history.
          </p>
          <fieldset className="plain-fieldset">
            <legend>Why now?</legend>
            {AT_ONCE.map(([value, label]) => (
              <label key={value} className="row small dialog-choice">
                <input type="radio" name="at-once" checked={atOnce === value} onChange={() => setAtOnce(value)} />
                {label}
              </label>
            ))}
          </fieldset>
          {tell && <Reason value={reason} onChange={setReason} label="Why it cannot wait" />}
        </>
      ) : (
        needsWhy && <WhyFields why={why} set={setWhy} />
      )}
      <label className="field">
        <span>
          Type their sign-in name <strong>{account.username}</strong>
        </span>
        <input type="text" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} />
      </label>
    </ConfirmedForm>
  );
}
