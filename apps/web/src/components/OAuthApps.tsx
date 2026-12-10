import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useState, type FormEvent } from "react";
import { get, request } from "../api";
import { dateLabel, plural, relativeDay, timeOnly } from "../format";
import type {
  OAuthAppClient,
  OAuthAppGroup,
  OAuthApps as Apps,
} from "../types";
import { Async, Confirm, ErrorNote, Modal } from "./ui";

/**
 * Settings › Server › Apps that sign in (OG6, 2026-12-10): which apps sign learners in with OAuth, how many learners
 * each has (never who), and the operator's three tools: end an app's sign-ins, block an app, block a return address.
 * Known assistants are never blocked as a whole; their single registrations can be. Every action is audited.
 */

const KEY = ["server", "oauth-apps"] as const;
const SHOWN = 5;
const ASSISTANT_NAMES: Record<string, string> = {
  codex: "Codex",
  antigravity: "Antigravity",
  claude: "Claude",
  chatgpt: "ChatGPT",
  other: "other",
};

type Ask =
  | { kind: "end_group"; group: OAuthAppGroup }
  | { kind: "end_client"; client: OAuthAppClient }
  | { kind: "block_group"; group: OAuthAppGroup }
  | { kind: "block_client"; client: OAuthAppClient; host: string }
  | { kind: "block_host" };

function when(iso: string | null): string {
  if (!iso) return "never";
  const day = relativeDay(iso);
  return day === "today" ? `today ${timeOnly(iso)}` : day;
}

function returnsTo(g: OAuthAppGroup): string {
  return g.on_learners_computers ? "the learner's computer" : g.host;
}

function learnersLine(g: OAuthAppGroup): string {
  const parts = [`${g.learners}`];
  if (!g.on_learners_computers || g.key === "claude_code") {
    if (g.registrations > 1)
      parts.push(plural(g.registrations, "registration"));
  } else {
    const by = Object.entries(g.assistants)
      .filter(([, n]) => n > 0)
      .map(([a, n]) => `${ASSISTANT_NAMES[a] ?? a} ${n}`);
    if (by.length > 0) parts.push(by.join(", "));
  }
  return parts.join(" · ");
}

export function OAuthApps() {
  const qc = useQueryClient();
  const apps = useQuery({
    queryKey: KEY,
    queryFn: () => get<Apps>("/server/oauth-apps"),
  });
  const [ask, setAsk] = useState<Ask | null>(null);
  const [alsoHost, setAlsoHost] = useState(false);
  const [host, setHost] = useState("");
  const [done, setDone] = useState<string | null>(null);
  const act = useMutation({
    mutationFn: ({
      path,
      body,
    }: {
      path: string;
      body?: unknown;
      note?: (r: Apps) => string;
    }) => request<Apps>(path, { method: "POST", json: body ?? {} }),
    onSuccess: (r, v) => {
      qc.setQueryData(KEY, r);
      setDone(v.note ? v.note(r) : null);
      close();
    },
  });
  const unblock = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: unknown }) =>
      request<Apps>(path, { method: "POST", json: body ?? {} }),
    onSuccess: (r) => qc.setQueryData(KEY, r),
  });
  const unblockHost = useMutation({
    mutationFn: (h: string) =>
      request<Apps>("/server/oauth-apps/blocked-hosts/unblock", {
        method: "POST",
        json: { host: h },
      }),
    onSuccess: (r) => qc.setQueryData(KEY, r),
  });
  function close() {
    setAsk(null);
    setAlsoHost(false);
    setHost("");
  }
  const ended = (r: Apps) =>
    r.ended
      ? `${plural(r.ended, "sign-in")} ended.`
      : "No sign-in was running.";
  function confirm() {
    if (!ask) return;
    if (ask.kind === "end_group")
      act.mutate({
        path: "/server/oauth-apps/end",
        body: { group: ask.group.key },
        note: ended,
      });
    else if (ask.kind === "end_client")
      act.mutate({
        path: `/server/oauth-apps/clients/${ask.client.id}/end`,
        note: ended,
      });
    else if (ask.kind === "block_group")
      act.mutate({
        path: "/server/oauth-apps/block",
        body: { group: ask.group.key, also_host: alsoHost },
        note: ended,
      });
    else if (ask.kind === "block_client")
      act.mutate({
        path: `/server/oauth-apps/clients/${ask.client.id}/block`,
        body: { also_host: alsoHost },
        note: ended,
      });
  }
  function submitHost(e: FormEvent) {
    e.preventDefault();
    act.mutate({
      path: "/server/oauth-apps/blocked-hosts",
      body: { host },
      note: ended,
    });
  }
  return (
    <Async q={apps}>
      {(d) => (
        <div className="stack">
          <p className="small muted" style={{ margin: 0 }}>
            Assistants that connect with &ldquo;Connect&rdquo; instead of a
            copied token.
            {!d.offered &&
              " Sign-in is not offered on this server now (no https address in RS_REMOTE_URL), so nobody can sign in; blocks still hold."}
          </p>
          {d.groups.length === 0 ? (
            <p className="small muted" style={{ margin: 0 }}>
              No app has signed in here yet.
            </p>
          ) : (
            <Groups
              groups={d.groups}
              busy={unblock.isPending}
              onAsk={setAsk}
              onUnblock={(path, body) => unblock.mutate({ path, body })}
            />
          )}
          <p className="tiny muted" style={{ margin: 0 }}>
            Grouped by the assistant behind a known return address, otherwise by
            return address. A registration is one app&apos;s record (Claude
            registers once per learner who adds the connector). Apps
            RecallSpring does not know can sign in only on a self-hosted server;
            on Cloud they are refused before this list.
          </p>
          {done && (
            <div className="notice small" role="status">
              {done}
            </div>
          )}
          {(unblock.error || unblockHost.error) && (
            <ErrorNote error={unblock.error ?? unblockHost.error} />
          )}

          <div
            className="row"
            style={{
              justifyContent: "space-between",
              flexWrap: "wrap",
              marginTop: 8,
            }}
          >
            <h4 className="small" style={{ margin: 0 }}>
              Blocked return addresses
            </h4>
            <button
              type="button"
              className="btn small"
              onClick={() => setAsk({ kind: "block_host" })}
            >
              Block an address…
            </button>
          </div>
          {d.blocked_hosts.length === 0 ? (
            <p className="small muted" style={{ margin: 0 }}>
              None.
            </p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Host</th>
                    <th>Blocked</th>
                    <th>By</th>
                    <th>
                      <span className="sr-only">Unblock</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {d.blocked_hosts.map((h) => (
                    <tr key={h.host}>
                      <td className="mono">{h.host}</td>
                      <td>{h.created_at ? dateLabel(h.created_at) : "–"}</td>
                      <td>{h.by === "operator" ? "you" : "command line"}</td>
                      <td style={{ textAlign: "right" }}>
                        <button
                          type="button"
                          className="btn small"
                          disabled={unblockHost.isPending}
                          onClick={() => unblockHost.mutate(h.host)}
                          aria-label={`Unblock ${h.host}`}
                        >
                          Unblock
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="tiny muted" style={{ margin: 0 }}>
            No app may register or sign in with a return address on a blocked
            host (or below it). {d.protected_hosts.join(", ")} cannot be blocked
            here: block their single registrations instead.
          </p>

          <Confirm
            open={!!ask && ask.kind !== "block_host"}
            title={title(ask)}
            confirmLabel={
              ask?.kind === "end_group"
                ? `End ${plural(ask.group.learners, "sign-in")}`
                : ask?.kind === "end_client"
                  ? "End sign-ins"
                  : "Block"
            }
            danger
            busy={act.isPending}
            onConfirm={confirm}
            onClose={() => {
              close();
              act.reset();
            }}
          >
            <AskBody
              ask={ask}
              alsoHost={alsoHost}
              setAlsoHost={setAlsoHost}
              protectedHosts={d.protected_hosts}
            />
            {act.error && <ErrorNote error={act.error} />}
          </Confirm>
          <Modal
            open={ask?.kind === "block_host"}
            title="Block a return address"
            onClose={() => {
              close();
              act.reset();
            }}
          >
            <form className="stack" onSubmit={submitHost}>
              <label className="field">
                <span>Host</span>
                <input
                  value={host}
                  onChange={(e) => setHost(e.target.value)}
                  placeholder="example.org"
                  autoComplete="off"
                  spellCheck={false}
                  required
                  maxLength={255}
                />
              </label>
              <p className="tiny muted" style={{ margin: 0 }}>
                A host name only, e.g. <span className="mono">example.org</span>
                . Apps already registered with it are blocked too, and their
                learners lose access now.
              </p>
              {act.error && <ErrorNote error={act.error} />}
              <div
                className="row"
                style={{ justifyContent: "flex-end", gap: 8 }}
              >
                <button type="button" className="btn" onClick={close}>
                  Cancel
                </button>
                <button
                  type="submit"
                  className="btn danger"
                  disabled={act.isPending || !host.trim()}
                >
                  Block
                </button>
              </div>
            </form>
          </Modal>
        </div>
      )}
    </Async>
  );
}

function title(ask: Ask | null): string {
  if (!ask) return "";
  if (ask.kind === "end_group")
    return `End all sign-ins of ${ask.group.title}?`;
  if (ask.kind === "end_client")
    return `End the sign-ins of “${ask.client.name}”?`;
  if (ask.kind === "block_group")
    return `Block “${ask.group.clients[0]?.name ?? ask.group.host}”?`;
  if (ask.kind === "block_client") return `Block “${ask.client.name}”?`;
  return "";
}

function AskBody({
  ask,
  alsoHost,
  setAlsoHost,
  protectedHosts,
}: {
  ask: Ask | null;
  alsoHost: boolean;
  setAlsoHost: (v: boolean) => void;
  protectedHosts: string[];
}) {
  if (!ask || ask.kind === "block_host") return null;
  if (ask.kind === "end_group" || ask.kind === "end_client") {
    const n =
      ask.kind === "end_group" ? ask.group.learners : ask.client.learners;
    return (
      <p style={{ marginTop: 0 }}>
        {plural(n, "learner")} {n === 1 ? "is" : "are"} signed in with it. Each
        connection stops now; a learner connects again with
        &ldquo;Connect&rdquo; in their assistant. Nothing they studied is lost.
      </p>
    );
  }
  const n =
    ask.kind === "block_group" ? ask.group.learners : ask.client.learners;
  const host = ask.kind === "block_group" ? ask.group.host : ask.host;
  const canHost =
    !!host && !protectedHosts.some((p) => host === p || host.endsWith(`.${p}`));
  return (
    <>
      <p style={{ marginTop: 0 }}>
        It can no longer sign anyone in, and{" "}
        {n === 1 ? "the 1 learner" : `the ${plural(n, "learner")}`} signed in
        with it {n === 1 ? "loses" : "lose"} access now. You can unblock it
        later; they then connect again.
      </p>
      {canHost && (
        <label className="row small" style={{ gap: 8 }}>
          <input
            type="checkbox"
            checked={alsoHost}
            onChange={(e) => setAlsoHost(e.target.checked)}
          />
          <span>
            Also block its return address <span className="mono">{host}</span>
          </span>
        </label>
      )}
    </>
  );
}

function Groups({
  groups,
  busy,
  onAsk,
  onUnblock,
}: {
  groups: OAuthAppGroup[];
  busy: boolean;
  onAsk: (a: Ask) => void;
  onUnblock: (path: string, body?: unknown) => void;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const [all, setAll] = useState<string | null>(null);
  return (
    <div className="table-wrap">
      <table className="oauth-apps">
        <thead>
          <tr>
            <th>App</th>
            <th>Returns to</th>
            <th>Learners signed in</th>
            <th>Last sign-in</th>
          </tr>
        </thead>
        <tbody>
          {groups.map((g) => {
            const expanded = open === g.key;
            const shown = all === g.key ? g.clients : g.clients.slice(0, SHOWN);
            const hidden = g.clients.length - shown.length + g.more;
            return (
              <Fragment key={g.key}>
                <tr className="oauth-group">
                  <td>
                    <button
                      type="button"
                      className="oauth-toggle"
                      aria-expanded={expanded}
                      onClick={() => setOpen(expanded ? null : g.key)}
                    >
                      <span aria-hidden="true">{expanded ? "▾" : "▸"}</span>
                      <b>{g.title}</b>
                    </button>{" "}
                    {g.blocked ? (
                      <span className="chip bad">Blocked</span>
                    ) : g.known ? (
                      <span className="chip good">Known</span>
                    ) : g.key.startsWith("host:") ? (
                      <span className="chip warn">Not known</span>
                    ) : null}
                    <div className="oauth-actions">
                      {g.blocked && !g.known ? (
                        <button
                          type="button"
                          className="btn small"
                          disabled={busy}
                          onClick={() =>
                            onUnblock("/server/oauth-apps/unblock", {
                              group: g.key,
                            })
                          }
                          aria-label={`Unblock ${g.title}`}
                        >
                          Unblock
                        </button>
                      ) : (
                        <>
                          <button
                            type="button"
                            className="btn small"
                            disabled={g.learners === 0}
                            onClick={() =>
                              onAsk({ kind: "end_group", group: g })
                            }
                            aria-label={`End all sign-ins of ${g.title}`}
                          >
                            End all sign-ins…
                          </button>
                          {g.key.startsWith("host:") && (
                            <>
                              <button
                                type="button"
                                className="btn small danger"
                                onClick={() =>
                                  onAsk({ kind: "block_group", group: g })
                                }
                                aria-label={`Block ${g.title}`}
                              >
                                Block…
                              </button>
                            </>
                          )}
                        </>
                      )}
                    </div>
                  </td>
                  <td
                    className={g.on_learners_computers ? "" : "mono oauth-host"}
                  >
                    {returnsTo(g)}
                  </td>
                  <td>{learnersLine(g)}</td>
                  <td>{when(g.last_sign_in_at)}</td>
                </tr>
                {expanded &&
                  shown.map((c) => (
                    <tr key={c.id} className="oauth-client">
                      <td>
                        <span className="mono small">{c.client_id}</span>{" "}
                        <span className="small">&ldquo;{c.name}&rdquo;</span>{" "}
                        {c.blocked && <span className="chip bad">Blocked</span>}
                        <div className="oauth-actions">
                          {c.blocked ? (
                            <button
                              type="button"
                              className="btn small"
                              disabled={busy}
                              onClick={() =>
                                onUnblock(
                                  `/server/oauth-apps/clients/${c.id}/unblock`,
                                )
                              }
                              aria-label={`Unblock ${c.client_id}`}
                            >
                              Unblock
                            </button>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="btn small"
                                disabled={c.learners === 0}
                                onClick={() =>
                                  onAsk({ kind: "end_client", client: c })
                                }
                                aria-label={`End the sign-ins of ${c.client_id}`}
                              >
                                End sign-ins
                              </button>
                              <button
                                type="button"
                                className="btn small danger"
                                onClick={() =>
                                  onAsk({
                                    kind: "block_client",
                                    client: c,
                                    host: g.host,
                                  })
                                }
                                aria-label={`Block ${c.client_id}`}
                              >
                                Block…
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                      <td
                        className={
                          g.on_learners_computers ? "" : "mono oauth-host"
                        }
                      >
                        {returnsTo(g)}
                      </td>
                      <td>{c.learners}</td>
                      <td>{when(c.last_sign_in_at)}</td>
                    </tr>
                  ))}
                {expanded && hidden > 0 && (
                  <tr className="oauth-client">
                    <td colSpan={4} className="small muted">
                      … {hidden} more
                      {all !== g.key && g.clients.length > SHOWN && (
                        <>
                          {" · "}
                          <button
                            type="button"
                            className="link-button"
                            onClick={() => setAll(g.key)}
                          >
                            Show all
                          </button>
                        </>
                      )}
                      {g.more > 0 &&
                        all === g.key &&
                        " (the most recent are shown; recallspring oauth-apps on the server lists every one)"}
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
