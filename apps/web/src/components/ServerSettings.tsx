import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { ApiError, get, request } from "../api";
import { bytes, dateLabel, dateTime, plural, relativeDay, timeOnly } from "../format";
import type { ServerAccount, ServerInvitation, ServerMail, ServerStatus } from "../types";
import { CopyButton } from "./Copy";
import { RemoveSecondStepDialog, SignInLinkDialog } from "./SignInLinkDialog";
import { DeleteLearnerDialog, GROUNDS, ResumeDialog, SuspendDialog } from "./SuspendDialogs";
import { OAuthApps } from "./OAuthApps";
import { OpenSignUp } from "./OpenSignUp";
import { MessageToLearners } from "./ServerMessage";
import { Async, Card, Confirm, ErrorNote, Modal } from "./ui";
import "./TwoStep.css";

/**
 * Settings › Server (ADR-016 §1 and §3a, 2026-12-06): only the operator sees it. How full the learners' disk is,
 * invitation links, the accounts (never their material) and the apps that sign in (OG6). Links are shown once: the server keeps only a hash.
 */

const KEY = ["server"] as const;
const INVITATIONS = ["server", "invitations"] as const;
const ACCOUNTS = ["server", "accounts"] as const;
const REQUESTS = ["server", "invitation-requests"] as const;

function linkTo(path: string, name: string, code: string): string {
  return `${window.location.origin}${path}#${name}=${code}`;
}

export function ServerSettings() {
  const status = useQuery({ queryKey: KEY, queryFn: () => get<ServerStatus>("/server") });
  const invitations = useQuery({ queryKey: INVITATIONS, queryFn: () => get<{ items: ServerInvitation[] }>("/server/invitations") });
  const accounts = useQuery({ queryKey: ACCOUNTS, queryFn: () => get<{ items: ServerAccount[] }>("/server/accounts") });
  const [inviting, setInviting] = useState<Invited | null>(null);
  const mail = !!status.data?.mail?.set;
  if (status.error instanceof ApiError && status.error.code === "second_step_required") {
    return (
      <Card title="First turn on two-step sign-in" id="server-space" level={3}>
        <p className="small" style={{ marginTop: 0 }}>
          From here you manage other people&apos;s accounts, so a stolen password must not be enough. You need a passkey or an authenticator app, and two minutes. Until then this page and the
          backups stay closed; your studying goes on as usual.
        </p>
        <div style={{ marginTop: 12 }}>
          <Link className="btn primary small" to="/settings#two-step">
            Set it up
          </Link>
        </div>
      </Card>
    );
  }
  return (
    <div className="stack">
      <Card title="Space and accounts" id="server-space" level={3}>
        <Async q={status}>{(s) => <Space s={s} />}</Async>
      </Card>
      <Card title="Invitations" id="invitations" level={3} action={
          status.data && (
            <button type="button" className="btn primary small" onClick={() => setInviting({})} disabled={!!status.data.invitations.stopped}>
              New invitation
            </button>
          )
        }
      >
        <Async q={invitations}>{(d) => <Invitations items={d.items} days={status.data?.invitations.days ?? 7} mail={mail} />}</Async>
      </Card>
      {inviting && status.data && <InvitationDialog s={status.data} to={inviting} onClose={() => setInviting(null)} />}
      {status.data?.deployment === "cloud" && (
        <InvitationRequests onInvite={mail && !status.data.invitations.stopped ? setInviting : undefined} />
      )}
      {status.data?.deployment === "cloud" && (
        <Card title="Open sign-up" id="sign-up" level={3}>
          <OpenSignUp />
        </Card>
      )}
      {status.data && (status.data.deployment === "cloud" || status.data.accounts.count > 1) && (
        <Card title="Message to learners" id="server-message" level={3}>
          <MessageToLearners />
        </Card>
      )}
      <Card title="Accounts" id="accounts" level={3}>
        <Async q={accounts}>{(d) => <Accounts items={d.items} />}</Async>
      </Card>
      {status.data?.mail && (
        <Card title="Email" id="server-mail" level={3}>
          <MailCard m={status.data.mail} />
        </Card>
      )}
      <Card title="Apps that sign in" id="oauth-apps" level={3}>
        <OAuthApps />
      </Card>
      {status.data?.background && (
        <Card title="Background work" id="background-work" level={3}>
          <BackgroundWork b={status.data.background} />
        </Card>
      )}
    </div>
  );
}

/** Whom a new invitation is for: from a request, or nobody in particular yet. */
type Invited = { email?: string; request_id?: string };

/** Whether RecallSpring can send email (services/mail.py), in numbers. Set up in .env, so it only reads here. */
function MailCard({ m }: { m: ServerMail }) {
  const test = useMutation({ mutationFn: () => request("/server/mail/test", { method: "POST" }) });
  const guide = (
    <a href="https://github.com/kek-tilen/RecallSpring/blob/main/docs/email.md" target="_blank" rel="noreferrer">
      How to set it up
    </a>
  );
  if (!m.set) {
    return m.problem ? (
      <div className="notice warn small">
        Email is only half set up. {m.problem} {guide}
      </div>
    ) : (
      <p className="small muted" style={{ margin: 0 }}>
        This RecallSpring sends no email; everything else works without it. With a mail server it can send invitations and tell learners when their sign-in changes. {guide}
      </p>
    );
  }
  const chip = m.late > 0 ? <span className="chip bad">Messages are stuck</span> : <span className="chip good">On</span>;
  return (
    <div className="stack">
      <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
        <span className="small muted">Codes, invitations and messages about sign-in. Nothing else is ever sent.</span>
        {chip}
      </div>
      <dl className="server-facts small">
        <dt>Comes from</dt>
        <dd style={{ overflowWrap: "anywhere" }}>
          {m.from} through {m.host}
        </dd>
        <dt>Last 24 hours</dt>
        <dd>
          {plural(m.sent_today, "message")} sent of at most {m.limit}
          {m.failed_today > 0 && `; ${m.failed_today} not delivered`}
        </dd>
        {m.waiting > 0 && (
          <>
            <dt>Waiting</dt>
            <dd>
              {plural(m.waiting, "message")}
              {m.late > 0 && "; the mail server did not take them yet, RecallSpring tries again on its own"}
            </dd>
          </>
        )}
      </dl>
      <div className="row" style={{ flexWrap: "wrap" }}>
        <button type="button" className="btn small" disabled={!m.test_to_you || test.isPending} onClick={() => test.mutate()}>
          {test.isPending ? "Sending…" : "Send me a test"}
        </button>
        {!m.test_to_you && (
          <span className="small">
            <Link to="/settings#sign-in">Add your own address first</Link>, in Account &amp; system › Sign-in › Email.
          </span>
        )}
        {test.isSuccess && (
          <span className="small" role="status">
            Sent. Check your mailbox, and spam.
          </span>
        )}
      </div>
      {test.error && <ErrorNote error={test.error} />}
    </div>
  );
}

function InvitationRequests({ onInvite }: { onInvite?: (to: Invited) => void }) {
  const key = REQUESTS;
  const qc = useQueryClient();
  const [removing, setRemoving] = useState<{ id: string; email: string } | null>(null);
  const inbox = useQuery({
    queryKey: key,
    queryFn: () => get<{ items: { id: string; email: string; created_at: string }[] }>("/server/invitation-requests"),
  });
  const remove = useMutation({
    mutationFn: (id: string) => request(`/server/invitation-requests/${id}`, { method: "DELETE" }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: key });
      setRemoving(null);
    },
  });
  return (
    <Card title="Invitation requests" id="invitation-requests" level={3}>
      <Async q={inbox}>
        {({ items }) => items.length === 0 ? <p className="small muted">No requests waiting.</p> : (
          <div className="stack">
            <p className="small muted">
              {onInvite
                ? "Invite sends the link to the address and removes the request."
                : "Make a link under Invitations, email it to the person and remove the request when handled."}
            </p>
            {items.map(({ id, email, created_at }) => (
              <div className="row" key={id} style={{ flexWrap: "wrap" }}>
                <span className="small" style={{ overflowWrap: "anywhere" }}>{email}</span>
                <span className="tiny muted">{dateLabel(created_at)}</span>
                {onInvite ? (
                  <button type="button" className="btn small primary" onClick={() => onInvite({ email, request_id: id })} aria-label={`Invite ${email}`}>
                    Invite…
                  </button>
                ) : (
                  <CopyButton text={email} label="Copy email" className="btn small" />
                )}
                <button type="button" className="btn small" onClick={() => setRemoving({ id, email })} aria-label={`Remove request for ${email}`}>
                  Remove
                </button>
              </div>
            ))}
          </div>
        )}
      </Async>
      <Confirm
        open={removing !== null}
        title="Remove invitation request?"
        confirmLabel="Remove request"
        danger
        busy={remove.isPending}
        onConfirm={() => removing && remove.mutate(removing.id)}
        onClose={() => {
          setRemoving(null);
          remove.reset();
        }}
      >
        <p>Remove the request for {removing?.email} from the inbox.</p>
        {remove.error && <ErrorNote error={remove.error} />}
      </Confirm>
    </Card>
  );
}

function waitLabel(seconds: number): string {
  if (seconds < 60) return "under a minute";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  return `${Math.round(seconds / 360) / 10} h`;
}

/** The worker's queue in numbers (ADR-016 §7): no names, no file titles. */
function BackgroundWork({ b }: { b: NonNullable<ServerStatus["background"]> }) {
  const chip =
    b.worker === "running" ? <span className="chip good">Running</span> : b.worker === "stopped" ? <span className="chip bad">Stopped</span> : <span className="chip">Not seen yet</span>;
  return (
    <div className="stack">
      <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
        <span className="small muted">Files, pages, waveforms and exports are prepared one at a time for each learner, in turns.</span>
        {chip}
      </div>
      <dl className="server-facts small">
        <dt>Waiting now</dt>
        <dd>{b.waiting === 0 ? "nothing" : `${plural(b.waiting, "job")} from ${plural(b.learners, "learner")}`}</dd>
        {b.waiting > 0 && (
          <>
            <dt>Longest wait</dt>
            <dd>{waitLabel(b.longest_wait_seconds)}</dd>
          </>
        )}
        <dt>Backups and clean-up</dt>
        <dd>on their own{b.last_backup_at ? `; last backup ${relativeDay(b.last_backup_at)} ${timeOnly(b.last_backup_at)}` : "; no backup yet"}</dd>
        <dt>Requests limited today</dt>
        <dd>
          {b.requests_per_minute === 0
            ? "the limit is off"
            : b.limited_today.times === 0
              ? `never (limit ${b.requests_per_minute} a minute per learner)`
              : `${plural(b.limited_today.times, "time")} (${plural(b.limited_today.learners, "learner")})`}
        </dd>
      </dl>
    </div>
  );
}

function Space({ s }: { s: ServerStatus }) {
  const percent = Math.round(s.disk.share * 100);
  const chip =
    s.disk.state === "full" ? <span className="chip bad">Invitations stopped</span> : s.disk.state === "told" ? <span className="chip warn">Plan more room</span> : <span className="chip good">Room for more</span>;
  return (
    <div className="stack">
      <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
        <span className="small">
          Learners&apos; disk: <b>{bytes(s.disk.used_bytes)}</b> of {bytes(s.disk.total_bytes)} used ({percent} %)
        </span>
        {chip}
      </div>
      <div
        className="server-gauge"
        role="meter"
        aria-label="Learners' disk used"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-valuetext={`${percent} % used`}
      >
        <i style={{ width: `${Math.min(100, percent)}%` }} data-state={s.disk.state} />
        <span className="mark" style={{ left: `${s.disk.tell_at * 100}%` }} />
        <span className="mark" style={{ left: `${s.disk.stop_at * 100}%` }} />
      </div>
      <p className="tiny muted" style={{ margin: 0 }}>
        At {Math.round(s.disk.tell_at * 100)} % you are told on Today. At {Math.round(s.disk.stop_at * 100)} % new invitations stop; everyone already here carries on.
      </p>
      <p className="small" style={{ margin: 0 }}>
        Accounts: <b>{s.accounts.count}</b>
        {s.accounts.max !== null && <> of {s.accounts.max}</>} · average {bytes(s.accounts.average_bytes)} of {bytes(s.accounts.allowance_bytes)} each
      </p>
      {s.proxy_warning && (
        <div className="notice warn small" role="status">
          <b>The limits cannot see your learners&apos; addresses.</b> Requests reach RecallSpring from <span className="mono">{s.proxy_warning.address}</span>, a private address that is not in{" "}
          <span className="mono">RS_TRUSTED_PROXIES</span>, so every learner counts as that one address: one busy learner can slow sign-ins for all. Add the proxy&apos;s address to{" "}
          <span className="mono">RS_TRUSTED_PROXIES</span> in <span className="mono">.env</span>, then <span className="mono">recallspring start</span>.
        </div>
      )}
      {s.invitations.stopped === "accounts_full" && (
        <div className="notice warn small">This server has as many accounts and open invitations as RS_MAX_ACCOUNTS allows. Withdraw an open invitation or raise the limit.</div>
      )}
    </div>
  );
}

/** A new invitation: RecallSpring emails the link, or the operator copies it and sends it. */
function InvitationDialog({ s, to, onClose }: { s: ServerStatus; to: Invited; onClose: () => void }) {
  const qc = useQueryClient();
  const canMail = !!s.mail?.set;
  const [byMail, setByMail] = useState(canMail);
  const [email, setEmail] = useState(to.email ?? "");
  const [note, setNote] = useState("");
  const [made, setMade] = useState<{ note: string | null; link: string } | null>(null);
  const create = useMutation({
    mutationFn: () =>
      request<ServerInvitation & { code: string | null }>("/server/invitations", {
        method: "POST",
        json: { note: note.trim() || null, ...(byMail ? { email: email.trim() } : {}), ...(to.request_id ? { request_id: to.request_id } : {}) },
      }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: KEY });
      if (r.code) setMade({ note: r.note, link: linkTo("/join", "inv", r.code) });
      else onClose(); // sent by email: the list shows how it went
    },
  });
  const close = onClose;
  function submit(e: FormEvent) {
    e.preventDefault();
    create.mutate();
  }
  return (
    <Modal open title={made ? `Invitation${made.note ? ` for ${made.note}` : ""}` : "New invitation"} onClose={close}>
      {made ? (
        <>
          <div className="server-link">
            <span className="mono small">{made.link}</span>
            <CopyButton text={made.link} className="btn small primary" />
          </div>
          <div className="notice small">Send it yourself, any way you like. The link is shown only now. If it gets lost, withdraw it and make a new one.</div>
          <div className="row" style={{ justifyContent: "flex-end" }}>
            <button type="button" className="btn" onClick={close}>
              Done
            </button>
          </div>
        </>
      ) : (
        <form className="stack" onSubmit={submit}>
          {canMail && !to.request_id && (
            <fieldset className="plain-fieldset">
              <legend>How do they get it?</legend>
              <label className="row small" style={{ gap: 8 }}>
                <input type="radio" name="how" checked={byMail} onChange={() => setByMail(true)} />
                RecallSpring emails it to them
              </label>
              <label className="row small" style={{ gap: 8 }}>
                <input type="radio" name="how" checked={!byMail} onChange={() => setByMail(false)} />
                I copy the link and send it myself
              </label>
            </fieldset>
          )}
          {byMail && (
            <label className="field">
              Their email address
              <input type="email" maxLength={254} value={email} onChange={(e) => setEmail(e.target.value)} readOnly={!!to.request_id} required />
            </label>
          )}
          <label className="field">
            Who is it for? <span className="muted small">(only you see this)</span>
            <input type="text" value={note} onChange={(e) => setNote(e.target.value)} maxLength={120} autoFocus={!byMail} />
          </label>
          <p className="small muted" style={{ margin: 0 }}>
            The link works once, for {s.invitations.days} days. The person chooses their own sign-in name and password.
          </p>
          {create.error && <ErrorNote error={create.error} />}
          <div className="row" style={{ justifyContent: "flex-end" }}>
            <button type="button" className="btn" onClick={close}>
              Cancel
            </button>
            <button type="submit" className="btn primary" disabled={create.isPending}>
              {byMail ? (create.isPending ? "Sending…" : "Send invitation") : create.isPending ? "Making…" : "Make link"}
            </button>
          </div>
        </form>
      )}
    </Modal>
  );
}

const MAIL_STATE = { waiting: "email on its way", sent: "emailed", failed: "email not delivered" } as const;

function invitationState(i: ServerInvitation) {
  if (i.state === "used") return <span className="chip good">Used by {i.used_by ?? "a deleted account"}{i.used_at ? ` · ${dateLabel(i.used_at)}` : ""}</span>;
  if (i.state === "waiting") return <span className="chip warn">Waiting · until {dateLabel(i.expires_at)}</span>;
  return <span className="chip">{i.state === "withdrawn" ? "Withdrawn" : "Expired"}</span>;
}

function Invitations({ items, days, mail }: { items: ServerInvitation[]; days: number; mail: boolean }) {
  const qc = useQueryClient();
  const withdraw = useMutation({
    mutationFn: (id: string) => request(`/server/invitations/${id}/withdraw`, { method: "POST" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
  if (items.length === 0) {
    return (
      <p className="small muted" style={{ margin: 0 }}>
        No invitations yet. A link works once, for {days} days; {mail ? "RecallSpring can email it, or you send it yourself." : "send it any way you like (RecallSpring sends no email)."}
      </p>
    );
  }
  return (
    <div className="stack">
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>For</th>
              <th>Made</th>
              <th>State</th>
              <th>
                <span className="sr-only">Withdraw</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((i) => (
              <tr key={i.id}>
                <td style={{ overflowWrap: "anywhere", minWidth: 150 }}>
                  {i.note ?? i.email ?? <span className="muted">(no note)</span>}
                  {i.note && i.email && <div className="tiny muted">{i.email}</div>}
                </td>
                <td>{i.created_at ? dateTime(i.created_at) : "–"}</td>
                <td>
                  {invitationState(i)}
                  {i.state === "waiting" && i.mail && <div className={i.mail === "failed" ? "tiny chat-error" : "tiny muted"}>{MAIL_STATE[i.mail]}</div>}
                </td>
                <td style={{ textAlign: "right" }}>
                  {i.state === "waiting" && (
                    <button type="button" className="btn small danger" disabled={withdraw.isPending} onClick={() => withdraw.mutate(i.id)} aria-label={`Withdraw the invitation${i.note ? ` for ${i.note}` : ""}`}>
                      Withdraw
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {withdraw.error && <ErrorNote error={withdraw.error} />}
    </div>
  );
}

function Accounts({ items }: { items: ServerAccount[] }) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [suspending, setSuspending] = useState<ServerAccount | null>(null);
  const [deleting, setDeleting] = useState<ServerAccount | null>(null);
  const [deleted, setDeleted] = useState<string | null>(null);
  const [linking, setLinking] = useState<ServerAccount | null>(null);
  const [removing, setRemoving] = useState<ServerAccount | null>(null);
  const [link, setLink] = useState<{ account: ServerAccount; url: string } | null>(null);
  const refresh = () => void qc.invalidateQueries({ queryKey: KEY });
  const [resuming, setResuming] = useState<ServerAccount | null>(null);
  const resume = useMutation({ mutationFn: (id: string) => request(`/server/accounts/${id}/resume`, { method: "POST" }), onSuccess: refresh });
  const undelete = useMutation({ mutationFn: (id: string) => request(`/server/accounts/${id}/keep`, { method: "POST" }), onSettled: refresh });
  const keep = useMutation({ mutationFn: (id: string) => request(`/server/accounts/${id}/second-step-removal/withdraw`, { method: "POST" }), onSettled: refresh });
  const [onlyEmpty, setOnlyEmpty] = useState(false);
  const empty = items.filter((a) => a.empty_unused).length;
  const shown = items.filter((a) => (!onlyEmpty || a.empty_unused) && a.username.toLowerCase().includes(search.trim().toLowerCase()));
  return (
    <div className="stack">
      {items.length > 8 && (
        <label className="field" style={{ maxWidth: 260 }}>
          <span className="sr-only">Search accounts by name</span>
          <input type="search" placeholder="Search by name" value={search} onChange={(e) => setSearch(e.target.value)} />
        </label>
      )}
      {(empty > 0 || onlyEmpty) && (
        <label className="row small" style={{ gap: 8 }}>
          <input type="checkbox" checked={onlyEmpty} onChange={(e) => setOnlyEmpty(e.target.checked)} />
          Only empty accounts, unused for 60 days ({empty})
        </label>
      )}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Since</th>
              <th>Last active</th>
              <th>Space</th>
              <th>State</th>
              <th>
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {shown.map((a) => (
              <tr key={a.id}>
                <td>
                  <b>{a.username}</b> {a.operator && <span className="chip">operator</span>}
                  {a.invitation_note && <div className="tiny muted">From the invitation for {a.invitation_note}</div>}
                  {a.joined_by === "sign_up" && <div className="tiny muted">Signed up</div>}
                </td>
                <td>{a.created_at ? dateLabel(a.created_at) : "–"}</td>
                <td>{a.last_active_at ? relativeDay(a.last_active_at) : "never"}</td>
                <td>
                  {bytes(a.bytes)} {a.near_limit && <span className="chip warn">near limit</span>}
                </td>
                <td>{a.suspended_at ? <span className="chip bad">Suspended</span> : <span className="chip good">Active</span>}
                  {a.suspension && (
                    <div className="tiny muted account-why">
                      {a.suspension.closed && <div>Closed completely</div>}
                      {a.suspension.delete_at && <div className="warn-text">Will be deleted on {dateLabel(a.suspension.delete_at)}</div>}
                      <details>
                        <summary>Why</summary>
                        <p>
                          {GROUNDS.find(([g]) => g === a.suspension?.ground)?.[1]}. {a.suspension.reason}
                        </p>
                      </details>
                    </div>
                  )}
                  {a.second_step && (
                    <div className="tiny muted" style={{ whiteSpace: "nowrap" }}>
                      Two-step sign-in
                      {a.second_step_removal_at && (
                        <>
                          <br />
                          off on {dateTime(a.second_step_removal_at)}
                        </>
                      )}
                    </div>
                  )}
                </td>
                <td>
                  <div className="account-actions">
                  {!a.operator &&
                    (a.suspended_at ? (
                      <>
                        <button
                          type="button"
                          className="btn small"
                          disabled={resume.isPending}
                          onClick={() => (a.suspension?.closed ? setResuming(a) : resume.mutate(a.id))}
                          aria-label={`Resume ${a.username}`}
                        >
                          {a.suspension?.closed ? "Resume…" : "Resume"}
                        </button>{" "}
                        {a.suspension?.delete_at && (
                          <button type="button" className="btn small" disabled={undelete.isPending} onClick={() => undelete.mutate(a.id)} aria-label={`Do not delete ${a.username}`}>
                            Do not delete
                          </button>
                        )}
                      </>
                    ) : (
                      <>
                        <button type="button" className="btn small" onClick={() => setLinking(a)} aria-label={`Sign-in link for ${a.username}`}>
                          Sign-in link…
                        </button>{" "}
                        {a.second_step && !a.second_step_removal_at && (
                          <>
                            <button type="button" className="btn small" onClick={() => setRemoving(a)} aria-label={`Turn off two-step sign-in for ${a.username}`}>
                              Lost second step…
                            </button>{" "}
                          </>
                        )}
                        {a.second_step_removal_at && (
                          <>
                            <button type="button" className="btn small" disabled={keep.isPending} onClick={() => keep.mutate(a.id)} aria-label={`Keep two-step sign-in on for ${a.username}`}>
                              Keep second step
                            </button>{" "}
                          </>
                        )}
                        <button type="button" className="btn small danger" onClick={() => setSuspending(a)} aria-label={`Suspend ${a.username}`}>
                          Suspend…
                        </button>
                      </>
                    ))}
                  {!a.operator && (
                    <>
                      {" "}
                      <button type="button" className="btn small ghost" onClick={() => setDeleting(a)} aria-label={`Delete the account ${a.username}`}>
                        {a.suspension?.delete_at ? "Delete now…" : "Delete…"}
                      </button>
                    </>
                  )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="tiny muted" style={{ margin: 0 }}>
        Space is everything the learner&apos;s files take, the same total they see in Your space (Recently deleted, imports and exports included). What is in them stays private: this list never shows file names, courses or notes.
      </p>
      {deleted && (
        <div className="notice small" role="status">
          Deleted the account {deleted}: they are signed out, and everything of theirs is removed within 24 hours.
        </div>
      )}
      {resume.error && <ErrorNote error={resume.error} />}
      {keep.error && <ErrorNote error={keep.error} />}
      {undelete.error && <ErrorNote error={undelete.error} />}
      {removing && (
        <RemoveSecondStepDialog
          account={removing}
          onClose={() => setRemoving(null)}
          onDone={() => {
            setRemoving(null);
            refresh();
          }}
        />
      )}
      {linking && (
        <SignInLinkDialog
          account={linking}
          onClose={() => setLinking(null)}
          onMade={(code) => {
            setLink({ account: linking, url: linkTo("/sign-in-link", "code", code) });
            setLinking(null);
          }}
        />
      )}
      {deleting && (
        <DeleteLearnerDialog
          account={deleting}
          onClose={() => setDeleting(null)}
          onDone={(how) => {
            setDeleted(how === "deleted" ? deleting.username : null); // a planned one shows its day in the table
            setDeleting(null);
            refresh();
          }}
        />
      )}
      {suspending && (
        <SuspendDialog
          account={suspending}
          onClose={() => setSuspending(null)}
          onDone={() => {
            setSuspending(null);
            refresh();
          }}
        />
      )}
      {resuming && (
        <ResumeDialog
          account={resuming}
          onClose={() => setResuming(null)}
          onDone={() => {
            setResuming(null);
            refresh();
          }}
        />
      )}
      <Modal open={!!link} title={`A sign-in link for ${link?.account.username ?? ""}`} onClose={() => setLink(null)}>
        {link && (
          <>
            <p className="small" style={{ margin: 0 }}>
              The link lets them choose a new password, once, within 24 hours. Their passkeys and connector tokens stay; their other sessions end, and assistants that signed in ask them to sign in again. A new link replaces this one. They see that you made it, and can cancel it.
            </p>
            <div className="server-link">
              <span className="mono small">{link.url}</span>
              <CopyButton text={link.url} className="btn small primary" />
            </div>
            <div className="notice warn small">Send it only to them, in a way you trust. Anyone with the link can sign in as {link.account.username} until it is used. It is shown only now.</div>
            <div className="row" style={{ justifyContent: "flex-end" }}>
              <button type="button" className="btn" onClick={() => setLink(null)}>
                Done
              </button>
            </div>
          </>
        )}
      </Modal>
    </div>
  );
}
