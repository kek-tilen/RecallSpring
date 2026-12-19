import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useLocation } from "react-router";
import { get, request } from "../api";
import { dateLabel } from "../format";
import type { Terms } from "./Privacy";
import { Card, ErrorNote } from "./ui";
import "./Terms.css";

/** The operator's terms of use (services/terms.py, 2026-12-19): accepted with a new account, or here afterwards. A
 * server without RS_TERMS_URL has none, and nothing of this shows. */

interface TermsView {
  terms: Terms | null;
  due: boolean;
  accepted_version: number | null;
  accepted_at: string | null;
}

export function TermsBoxes({ terms, adult, setAdult, accepted, setAccepted }: {
  terms: Terms;
  adult: boolean;
  setAdult: (v: boolean) => void;
  accepted: boolean;
  setAccepted: (v: boolean) => void;
}) {
  return (
    <div className="stack terms-boxes">
      <label className="small">
        <input type="checkbox" checked={adult} onChange={(e) => setAdult(e.target.checked)} required />
        <span>I am at least {terms.min_age} years old.</span>
      </label>
      <label className="small">
        <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} required />
        <span>
          I accept the{" "}
          <a href={terms.url} target="_blank" rel="noreferrer">
            terms of use
          </a>
          .
        </span>
      </label>
    </div>
  );
}

/** Settings › Account & system. */
export function TermsCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["terms"], queryFn: () => get<TermsView>("/settings/terms"), retry: false });
  const [adult, setAdult] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const terms = q.data?.terms ?? null;
  const accept = useMutation({
    mutationFn: () => request<TermsView>("/settings/terms", { method: "POST", json: { adult, version: terms?.version } }),
    onSuccess: (view) => {
      qc.setQueryData(["terms"], view);
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });
  const linked = useLocation().hash === "#terms"; // from Today, before this has loaded
  const here = useRef<HTMLDivElement>(null);
  const shown = !!terms;
  useEffect(() => {
    if (linked && shown) here.current?.scrollIntoView?.({ block: "start" });
  }, [linked, shown]);
  if (!q.data || !terms) return null;
  const { due, accepted_version, accepted_at } = q.data;
  return (
    <div ref={here}>
      <Card title="Terms of use" id="terms" level={3}>
        {due ? (
          <form
            className="stack"
            onSubmit={(e: FormEvent) => {
              e.preventDefault();
              if (adult && accepted && !accept.isPending) accept.mutate();
            }}
          >
            <p className="small" style={{ margin: 0 }}>
              {accepted_version === null ? "This server has terms of use." : "The terms of use changed since you accepted them."} You can go on
              studying; please read and accept them when you have a moment.
            </p>
            <TermsBoxes terms={terms} adult={adult} setAdult={setAdult} accepted={accepted} setAccepted={setAccepted} />
            {accept.error && <ErrorNote error={accept.error} />}
            <div className="row">
              <button type="submit" className="btn primary small" disabled={!adult || !accepted || accept.isPending}>
                {accept.isPending ? "Saving…" : "Accept"}
              </button>
            </div>
          </form>
        ) : (
          <p className="small" style={{ margin: 0 }} role={accept.isSuccess ? "status" : undefined}>
            {accepted_at ? `You accepted them on ${dateLabel(accepted_at)}. ` : "These are the terms of your own server; learners accept them. "}
            <a href={terms.url} target="_blank" rel="noreferrer">
              Read the terms of use
            </a>
          </p>
        )}
      </Card>
    </div>
  );
}
