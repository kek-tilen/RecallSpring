import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { request } from "../api";
import { dateTime, timeOnly } from "../format";
import type { ChangeProposal } from "../types";
import { ErrorNote } from "./ui";

/**
 * Changes an assistant proposed (archive, move, delete, merge, restore) wait here for the learner's OK for 24 hours
 * (2026-12-06). Apps that cannot show RecallSpring's confirmation form link here with ?proposal=<id>. Nothing changes
 * until the button is clicked; the server checks every item again first and does nothing when something changed.
 */
export function WaitingForOk() {
  const q = useQuery({ queryKey: ["proposals"], queryFn: () => request<ChangeProposal[]>("/proposals") });
  const [finished, setFinished] = useState<ChangeProposal[]>([]);
  const list = Array.isArray(q.data) ? q.data : [];
  const shown = [...finished, ...list.filter((p) => !finished.some((f) => f.id === p.id))];
  if (!shown.length) return null;
  return (
    <div className="proposals" aria-label="Waiting for your OK" role="region">
      {shown.map((p) => (
        <ProposalCard key={p.id} p={p} onFinished={(r) => setFinished((all) => [...all.filter((f) => f.id !== r.id), r])} />
      ))}
    </div>
  );
}

const MAX_ITEMS = 3;

function ProposalCard({ p, onFinished }: { p: ChangeProposal; onFinished: (p: ChangeProposal) => void }) {
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const [typed, setTyped] = useState("");
  const ref = useRef<HTMLElement>(null);
  const linked = params.get("proposal") === p.id;
  useEffect(() => {
    if (linked) ref.current?.scrollIntoView?.({ block: "center" });
  }, [linked]);
  const act = useMutation({
    mutationFn: (what: "confirm" | "decline" | "undo") =>
      request<ChangeProposal>(`/proposals/${p.id}/${what}`, {
        json: what === "confirm" ? (p.type_to_confirm ? { confirm_title: typed } : {}) : {},
      }),
    onSuccess: (r) => {
      onFinished(r);
      void qc.invalidateQueries({ queryKey: ["proposals"] });
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["courses"] });
    },
  });
  const nameOk = !p.type_to_confirm || typed === p.type_to_confirm;
  return (
    <section ref={ref} className={linked ? "card proposal linked" : "card proposal"} aria-labelledby={`proposal-${p.id}`}>
      <p className="small">
        <span className={p.state === "waiting" ? "chip warn" : "chip"}>{stateLabel(p)}</span>
      </p>
      <h3 id={`proposal-${p.id}`}>{p.title}</h3>
      <p className="small muted">
        Proposed by {p.proposed_by} · {timeOnly(p.created_at)}
        {p.state === "waiting" && <> · expires {dateTime(p.expires_at)}</>}
      </p>
      <ItemList p={p} />
      {p.state === "waiting" && p.notes.map((n) => (
        <p key={n.text} className={n.tone === "danger" ? "small danger-text" : "small muted"}>
          {n.text}
        </p>
      ))}
      {p.state === "stale" && (
        <p className="small" role="status">
          Something changed since it was proposed{p.changed?.length ? `: ${p.changed.join(", ")}` : ""}. Nothing was done; ask your
          assistant again if you still want it.
        </p>
      )}
      {p.state === "waiting" && p.type_to_confirm && (
        <label className="small proposal-name">
          Type <strong>{p.type_to_confirm}</strong> to confirm
          <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} />
        </label>
      )}
      {act.error != null && <ErrorNote error={act.error} />}
      <div className="row">
        {p.state === "waiting" && (
          <>
            <button
              type="button"
              className={p.danger ? "btn small danger" : "btn small primary"}
              disabled={act.isPending || !nameOk}
              onClick={() => act.mutate("confirm")}
            >
              {p.confirm_label}
            </button>
            <button type="button" className="btn small ghost" disabled={act.isPending} onClick={() => act.mutate("decline")}>
              Not now
            </button>
          </>
        )}
        {p.can_undo && (
          <button type="button" className="btn small" disabled={act.isPending} onClick={() => act.mutate("undo")}>
            Undo
          </button>
        )}
      </div>
    </section>
  );
}

function stateLabel(p: ChangeProposal): string {
  switch (p.state) {
    case "waiting":
      return "Waiting for your OK";
    case "done":
      return "Done";
    case "declined":
      return "Not done";
    case "stale":
      return "Not done: something changed";
    case "expired":
      return "Expired";
    case "undone":
      return "Undone";
  }
}

function ItemList({ p }: { p: ChangeProposal }) {
  const more = p.items.length - MAX_ITEMS;
  return (
    <ul className="small proposal-items">
      {p.items.slice(0, MAX_ITEMS).map((i) => (
        <li key={i.id}>
          {i.label}
          {p.kind === "move_files" && <> → {p.params.to || "the course's top level"}</>}
          {p.kind === "merge_exams" && p.params.into && <> → into {p.params.into}</>}
          {i.counts && <span className="muted"> · {countsText(i.counts)}</span>}
        </li>
      ))}
      {more > 0 && <li className="muted">… and {more} more</li>}
    </ul>
  );
}

const COUNT_WORDS: Record<string, [string, string]> = {
  materials: ["material", "materials"],
  folders: ["folder", "folders"],
  concepts: ["concept", "concepts"],
  notes: ["note", "notes"],
  exams: ["exam", "exams"],
  simulations: ["simulation", "simulations"],
  questions: ["question", "questions"],
  answers: ["answer", "answers"],
  conversations: ["conversation", "conversations"],
  focus_blocks: ["focus block", "focus blocks"],
  facts: ["fact", "facts"],
};

export function countsText(counts: Record<string, number>): string {
  return Object.entries(counts)
    .filter(([, n]) => n > 0)
    .map(([k, n]) => {
      const [one, many] = COUNT_WORDS[k] ?? [k, k];
      return `${n} ${n === 1 ? one : many}`;
    })
    .join(", ");
}

/** History: changes confirmed in the last 30 days, each with Undo (2026-12-06). */
export function RecentChanges() {
  const q = useQuery({ queryKey: ["proposals", "recent"], queryFn: () => request<ChangeProposal[]>("/proposals/recent") });
  const [finished, setFinished] = useState<ChangeProposal[]>([]);
  const list = Array.isArray(q.data) ? q.data : [];
  const rows = [
    ...list.map((p) => finished.find((f) => f.id === p.id) ?? p),
    ...finished.filter((f) => !list.some((p) => p.id === f.id)),
  ];
  if (!rows.length) return null;
  return (
    <div className="proposals" role="region" aria-label="Changes your assistant proposed">
      <h2 className="small muted">Changes your assistant proposed, confirmed by you (undo for 30 days)</h2>
      {rows.map((p) => (
        <ProposalCard key={p.id} p={p} onFinished={(r) => setFinished((all) => [...all.filter((f) => f.id !== r.id), r])} />
      ))}
    </div>
  );
}
