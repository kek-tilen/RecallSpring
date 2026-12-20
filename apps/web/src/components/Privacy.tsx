import { useQuery } from "@tanstack/react-query";
import { get } from "../api";

/** Who runs this server and the two public pages (2026-12-08). The Privacy Notice and the Data Retention & Deletion
 * Policy on recallspring.org describe every server; each server names its operator (the controller under the GDPR)
 * with RS_OPERATOR_NAME and RS_OPERATOR_CONTACT. Public: the join and sign-in pages show it before an account. */

export interface Terms {
  url: string;
  version: number;
  min_age: number;
}

export interface OperatorInfo {
  name: string | null;
  contact: string | null;
  contact_kind: "email" | "web" | null;
  named: boolean;
  privacy_url: string;
  retention_url: string;
  /** The terms of use of this server (RS_TERMS_URL), where it has any. */
  terms?: Terms | null;
}

export function useOperatorInfo() {
  return useQuery({ queryKey: ["operator-info"], queryFn: () => get<OperatorInfo>("/auth/operator"), staleTime: 10 * 60_000, retry: false });
}

export function Contact({ o }: { o: OperatorInfo }) {
  if (!o.contact) return null;
  const href = o.contact_kind === "email" ? `mailto:${o.contact}` : o.contact;
  return (
    <a href={href} target={o.contact_kind === "web" ? "_blank" : undefined} rel="noreferrer">
      {o.contact}
    </a>
  );
}

export function PolicyLinks({ o }: { o: OperatorInfo }) {
  return (
    <>
      <a href={o.privacy_url} target="_blank" rel="noreferrer">
        Privacy Notice
      </a>{" "}
      ·{" "}
      <a href={o.retention_url} target="_blank" rel="noreferrer">
        Data retention
      </a>
      {o.terms && (
        <>
          {" "}
          ·{" "}
          <a href={o.terms.url} target="_blank" rel="noreferrer">
            Terms of use
          </a>
        </>
      )}
    </>
  );
}

/** Under the join and sign-in forms. */
export function OperatorNote() {
  const q = useOperatorInfo();
  const o = q.data;
  if (!o) return null;
  return (
    <p className="muted tiny operator-note" style={{ margin: 0 }}>
      {o.named ? (
        <>
          This RecallSpring is run by <strong>{o.name}</strong> · <Contact o={o} />
        </>
      ) : (
        "This server has not named its operator yet. Ask the person who invited you."
      )}
      <br />
      <PolicyLinks o={o} />
    </p>
  );
}

/** Settings › Data & backups › Privacy. */
export function PrivacyRow() {
  const q = useOperatorInfo();
  const o = q.data;
  return (
    <div className="settings-row" id="privacy">
      <span style={{ minWidth: 0 }}>
        <h3 className="settings-row-title">Privacy</h3>
        <span className="small muted">
          {!o ? (
            "Who runs this server, and what it keeps for how long"
          ) : o.named ? (
            <>
              Run by <strong>{o.name}</strong> · <Contact o={o} />
              <br />
              <PolicyLinks o={o} /> (on recallspring.org)
            </>
          ) : (
            <>
              This server has not named its operator yet.
              <br />
              <PolicyLinks o={o} /> (on recallspring.org)
            </>
          )}
        </span>
      </span>
    </div>
  );
}

/** Settings › Server: the operator is reminded to name themselves while either setting is empty. */
export function OperatorReminder() {
  const q = useOperatorInfo();
  const o = q.data;
  if (!o) return null;
  if (o.named)
    return (
      <p className="small muted" style={{ margin: 0 }}>
        Learners see this server as run by <strong>{o.name}</strong> · {o.contact}, next to the <PolicyLinks o={o} />.
      </p>
    );
  return (
    <div className="notice warn small" role="status">
      <strong>Name this server&apos;s operator.</strong> Learners are told who runs the server they use and how to reach them about their data. Set{" "}
      <code>RS_OPERATOR_NAME</code> and <code>RS_OPERATOR_CONTACT</code> (an e-mail or https address) in the server settings (<code>.env</code>) and restart.
      Until then the join page says the operator is not named.
    </div>
  );
}
