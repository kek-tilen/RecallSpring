import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import { get, request } from "../api";
import { ASSISTANTS } from "../assistant";
import { dateLabel, dateTime } from "../format";
import { useTouch } from "../media";
import { AssistantNextSteps, choiceBody, TILE, useSaveProfile } from "../pages/Welcome";
import { keys, useSession } from "../queries";
import type { AssistantClient, AssistantKey, AssistantsStatus, ConnectorSettings, ConnectorSignIn, ConnectorToken } from "../types";
import { ChatGptPanel, STATUS_KEY } from "./ChatGpt";
import { CopyButton } from "./Copy";
import { Confirm, ErrorNote, Modal } from "./ui";

/**
 * Settings › Assistants as rows (2026-11-27): the welcome page's tick boxes on top, one row per ticked (or still
 * connected) assistant with Set up / Manage / Sign in opening in place, and the daily request limit. Unticking a
 * connected one asks whether to disconnect it too. Set up can also connect an assistant on another computer to this
 * RecallSpring's address (the remote connector at /mcp), when the server settings give one.
 */

const NEEDS: Record<AssistantKey, string> = {
  claude: "Needs Claude Desktop and a paid Claude plan",
  codex: "Needs Codex, signed in with your ChatGPT plan",
  antigravity: "Needs Google Antigravity, signed in with your Google account",
  chatgpt: "Chat inside RecallSpring · your ChatGPT plan, not a paid API",
};

const isClient = (k: AssistantKey): k is AssistantClient => k !== "chatgpt";

function pickedOf(s: AssistantsStatus): AssistantKey[] {
  if (s.chosen === "mix") return s.mix ?? [];
  return s.chosen ? [s.chosen] : [];
}

function lastUsed(at: string | null, connected: boolean): string {
  if (at) return `last used ${dateTime(at)}`;
  return connected ? "not used yet" : "";
}

/** The connector settings, polled while Check connection waits for the assistant's first request. */
export function useConnectorPoll(polling: boolean) {
  return useQuery({
    queryKey: keys.connector,
    queryFn: () => get<ConnectorSettings>("/settings/connector"),
    refetchInterval: polling ? 3000 : false,
  });
}

function TokenRow({ t, onRevoke }: { t: ConnectorToken; onRevoke: (t: ConnectorToken) => void }) {
  return (
    <li className="token-item">
      <div className="token-main">
        <strong className="small">{t.label}</strong>
        <span className="tiny muted">
          Made {dateTime(t.created_at)} · {t.last_used_at ? `used ${dateTime(t.last_used_at)}` : "not used yet"}
        </span>
      </div>
      <button type="button" className="btn small danger" onClick={() => onRevoke(t)} aria-label={`Revoke ${t.label}`}>
        Revoke
      </button>
    </li>
  );
}

/** A token made here is shown once, with Copy. */
function ShownToken({ token, onHide }: { token: string; onHide: () => void }) {
  return (
    <div className="notice warn stack" role="status" style={{ gap: 6 }}>
      <strong className="small">Copy this token now. It is shown only once.</strong>
      <div className="token-box">{token}</div>
      <div className="row" style={{ gap: 8 }}>
        <CopyButton text={token} label="Copy token" />
        <button type="button" className="btn small ghost" onClick={onHide}>
          Hide
        </button>
      </div>
      <span className="tiny">Never paste it into a chat.</span>
    </div>
  );
}

function useNewToken(client: AssistantClient) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (label?: string) =>
      request<ConnectorToken & { token: string | null }>("/settings/connector/tokens", { json: { client, ...(label ? { label } : {}) } }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: keys.connector }),
  });
}

/**
 * Whether an assistant has reached RecallSpring: compares the last use of its connector tokens and sign-ins (server
 * times, not this device's clock) with the moment the check started. Settings: the learner presses Check connection
 * and waits 2 minutes. The first steps (``auto``, 2026-12-10): any use or sign-in counts, the check starts by itself and
 * waits 5 minutes, then offers Check again. No model call either way.
 */
export function ConnectionCheck({
  assistant,
  c,
  signIn,
  auto = false,
  as: Tag = "li",
  name = TILE[assistant].name,
}: {
  assistant: AssistantKey;
  c: ConnectorSettings;
  signIn: boolean;
  auto?: boolean;
  as?: "li" | "div";
  /** "Claude" when it connects from claude.ai rather than as Claude Desktop. */
  name?: string;
}) {
  const [since, setSince] = useState<string | null>(auto ? "" : null);
  const [timedOut, setTimedOut] = useState(false);
  const poll = useConnectorPoll(since !== null && !timedOut);
  const now = poll.data ?? c;
  const uses = [
    ...now.tokens.filter((t) => t.client === assistant && !t.revoked_at).map((t) => t.last_used_at),
    ...(now.sign_ins ?? [])
      .filter((g) => g.assistant === assistant || (assistant === "chatgpt" && g.openai_app)) // the ChatGPT app signs in as Codex
      .map((g) => (auto ? (g.last_used_at ?? g.created_at) : g.last_used_at)),
  ].filter((at): at is string => Boolean(at));
  const reachedAt = since !== null ? uses.filter((at) => at > since).sort().at(-1) : undefined;
  useEffect(() => {
    if (since === null || reachedAt) return;
    const timer = window.setTimeout(() => setTimedOut(true), auto ? 300_000 : 120_000);
    return () => window.clearTimeout(timer);
  }, [since, reachedAt, auto]);
  const waiting = since !== null && !reachedAt && !timedOut;
  return (
    <Tag className="stack connection-check" style={{ gap: 4 }}>
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        {(!auto || timedOut) && (
          <button
            type="button"
            className="btn small"
            disabled={waiting}
            onClick={() => {
              setTimedOut(false);
              setSince(auto ? "" : uses.reduce((m, at) => (at > m ? at : m), ""));
            }}
          >
            {auto ? "Check again" : "Check connection"}
          </button>
        )}
        <span className={reachedAt && auto ? "small connection-ok" : "small"} role="status">
          {reachedAt
            ? `Connected: ${name} reached RecallSpring at ${dateTime(reachedAt)}.`
            : timedOut
              ? signIn
                ? `No request from ${name} yet. Check the address, and that you pressed Allow on RecallSpring's sign-in page.`
                : `No request from ${name} yet. Check the address and the token, and that ${name} was restarted.`
              : since !== null
                ? auto
                  ? `Waiting for ${name}… this page notices it by itself.`
                  : `Waiting for ${name}… Start it or open a new session.`
                : ""}
        </span>
      </div>
      {since === null && <span className="tiny muted">Check connection waits for {name}&apos;s first request and then says Connected.</span>}
    </Tag>
  );
}

/**
 * claude.ai's link to its "Add custom connector" window with the name and address filled in. The learner still checks
 * and confirms there; nothing is added by the link (claude.com/docs/connectors/building/directory-vs-custom, read
 * 2026-12-10).
 */
export function claudeInstallLink(url: string): string {
  return `https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=RecallSpring&connectorUrl=${encodeURIComponent(url)}`;
}

/**
 * Steps for an assistant on another computer. Claude (claude.ai, Desktop, phone), ChatGPT (its connectors) and Codex
 * sign in to RecallSpring at its address (OAuth, ADR-016 §9): no token to copy. Antigravity, and Codex if preferred,
 * use a token. ``auto``: the first steps' check that starts by itself.
 */
export function RemoteSteps({ client, c, auto = false }: { client: AssistantClient | "chatgpt"; c: ConnectorSettings; auto?: boolean }) {
  const name = client === "claude" ? "Claude" : TILE[client].name; // from another computer: claude.ai, Desktop or phone
  const make = useNewToken(client === "chatgpt" ? "codex" : client);
  const [token, setToken] = useState<string | null>(null);
  const url = c.remote_url ?? "";
  const signIn = Boolean(c.sign_in_offered) && client !== "antigravity";
  const check = <ConnectionCheck assistant={client} c={c} signIn={signIn} auto={auto} name={name} />;

  if (client === "chatgpt") {
    if (!c.sign_in_offered) {
      return (
        <div className="notice small">
          ChatGPT signs in to RecallSpring, and this server does not offer sign-in at this address (a server setting,
          docs/remote-connector.md).
        </div>
      );
    }
    // 2026-12-10: the ChatGPT app on a computer includes Codex and signs in as Codex; chatgpt.com adds custom MCP
    // servers under Plugins on Business, Enterprise and Edu plans (help.openai.com 12584461, read 2026-12-10).
    return (
      <ol className="stack small remote-steps" style={{ gap: 8, paddingLeft: 20, margin: 0 }}>
        <li className="stack" style={{ gap: 4 }}>
          <span>Copy RecallSpring&apos;s address.</span>
          <code className="welcome-command">{url}</code>
          <div>
            <CopyButton text={url} label="Copy address" />
          </div>
        </li>
        <li className="stack" style={{ gap: 4 }}>
          <span>
            In the <strong>ChatGPT app on your computer</strong>: <strong>Settings › Plugins › MCPs › Add server</strong>, name it RecallSpring,
            type Streamable HTTP, paste the address and leave the header empty. The app includes Codex, so RecallSpring&apos;s sign-in names{" "}
            <strong>Codex</strong> and says it runs on this computer. Press <strong>Allow</strong> if you started it.
          </span>
          {c.remote_from_internet ? (
            <span>
              Or on <strong>chatgpt.com</strong> (Business, Enterprise and Edu plans): <strong>Plugins › + › Add custom MCP server</strong>,
              paste the address and choose <strong>OAuth</strong>. Check that the sign-in returns you to <strong>chatgpt.com</strong>, then
              press <strong>Allow</strong>.
            </span>
          ) : (
            <span className="tiny muted">chatgpt.com reaches RecallSpring from OpenAI&apos;s cloud, and this address is not reachable from the internet.</span>
          )}
        </li>
        {check}
      </ol>
    );
  }

  if (client === "claude") {
    if (!c.remote_from_internet) {
      return (
        <div className="stack small" style={{ gap: 6 }}>
          <div className="notice small">
            Claude reaches RecallSpring from Anthropic&apos;s cloud, and this server&apos;s address is not reachable from the internet (a server
            setting, docs/remote-connector.md). Codex and Antigravity can connect from another computer.
          </div>
          <span className="tiny muted">Claude Desktop works when RecallSpring runs on the same computer.</span>
        </div>
      );
    }
    return (
      <ol className="stack small remote-steps" style={{ gap: 8, paddingLeft: 20, margin: 0 }}>
        <li className="stack" style={{ gap: 6 }}>
          <span>
            Press <strong>Add to Claude</strong>: claude.ai opens its <strong>Add custom connector</strong> window with the name and this
            address filled in. Check them, add it, then press <strong>Connect</strong>.
          </span>
          <div>
            <a className="btn primary small" href={claudeInstallLink(url)} target="_blank" rel="noopener noreferrer">
              Add to Claude
            </a>
          </div>
          <span className="tiny muted">
            Or by hand: <strong>Settings › Connectors › Add custom connector</strong>, name it RecallSpring and paste this address; leave
            the advanced settings (client ID, secret) empty.
          </span>
          <code className="welcome-command">{url}</code>
          <div>
            <CopyButton text={url} label="Copy address" />
          </div>
        </li>
        <li>
          Claude opens RecallSpring&apos;s sign-in. Check that it says <strong>Claude</strong> and returns you to <strong>claude.ai</strong>, then
          press <strong>Allow</strong>.
        </li>
        {check}
        <li className="tiny muted" style={{ listStyle: "none" }}>
          Add it once at claude.ai: the Desktop and phone apps use the same connector. No token to copy. On a Team or Enterprise
          plan an Owner adds custom connectors for the organisation.
        </li>
      </ol>
    );
  }

  const shown = token ?? "<the token>";
  const codexConfig = `[mcp_servers.recallspring]\nurl = "${url}"\nbearer_token_env_var = "RECALLSPRING_TOKEN"`;
  const codexSignInConfig = `[mcp_servers.recallspring]\nurl = "${url}"`;
  const antigravityConfig = JSON.stringify(
    { mcpServers: { recallspring: { serverUrl: url, headers: { Authorization: `Bearer ${shown}` } } } },
    null,
    2,
  );
  const tokenSteps = (
    <>
      <li className="stack" style={{ gap: 6 }}>
        <span>Make a token for {name}. It is shown once.</span>
        {token ? (
          <ShownToken token={token} onHide={() => setToken(null)} />
        ) : (
          <div>
            <button
              type="button"
              className="btn small"
              disabled={make.isPending}
              onClick={() => make.mutate(`${name} · another computer`, { onSuccess: (t) => setToken(t.token) })}
            >
              Make a token for {name}
            </button>
          </div>
        )}
        {make.error && <ErrorNote error={make.error} />}
      </li>
      {client === "codex" && (
        <>
          <li className="stack" style={{ gap: 4 }}>
            <span>In PowerShell on the computer you study on, keep it for Codex (only your Windows account can read it):</span>
            <code className="welcome-command">setx RECALLSPRING_TOKEN &quot;{shown}&quot;</code>
            {token && (
              <div>
                <CopyButton text={`setx RECALLSPRING_TOKEN "${token}"`} label="Copy command" />
              </div>
            )}
          </li>
          <li className="stack" style={{ gap: 4 }}>
            <span>
              Add this to <code>~/.codex/config.toml</code>, then restart Codex:
            </span>
            <code className="welcome-command" style={{ whiteSpace: "pre-wrap" }}>
              {codexConfig}
            </code>
            <div>
              <CopyButton text={codexConfig} label="Copy settings" />
            </div>
          </li>
        </>
      )}
      {client === "antigravity" && (
        <li className="stack" style={{ gap: 4 }}>
          <span>
            Add this to Antigravity&apos;s <code>~/.gemini/config/mcp_config.json</code> (keep any other servers in it), then restart Antigravity.
            Antigravity keeps the token in that file.
          </span>
          <code className="welcome-command" style={{ whiteSpace: "pre-wrap" }}>
            {antigravityConfig}
          </code>
          {token && (
            <div>
              <CopyButton text={antigravityConfig} label="Copy settings" />
            </div>
          )}
        </li>
      )}
    </>
  );

  if (client === "codex" && signIn) {
    return (
      <div className="stack" style={{ gap: 8 }}>
        <ol className="stack small remote-steps" style={{ gap: 8, paddingLeft: 20, margin: 0 }}>
          <li className="stack" style={{ gap: 4 }}>
            <span>
              Add this to <code>~/.codex/config.toml</code> on the computer you study on:
            </span>
            <code className="welcome-command" style={{ whiteSpace: "pre-wrap" }}>
              {codexSignInConfig}
            </code>
            <div>
              <CopyButton text={codexSignInConfig} label="Copy settings" />
            </div>
          </li>
          <li className="stack" style={{ gap: 4 }}>
            <span>
              Run this in a terminal there; your browser opens RecallSpring&apos;s sign-in. Check that it says <strong>Codex</strong>, then press{" "}
              <strong>Allow</strong>.
            </span>
            <code className="welcome-command">codex mcp login recallspring</code>
            <div>
              <CopyButton text="codex mcp login recallspring" label="Copy command" />
            </div>
          </li>
          {check}
        </ol>
        <details className="settings-details">
          <summary>Use a token instead</summary>
          <ol className="stack small remote-steps" style={{ gap: 8, paddingLeft: 20, margin: 0 }}>
            {tokenSteps}
          </ol>
        </details>
      </div>
    );
  }

  return (
    <ol className="stack small remote-steps" style={{ gap: 8, paddingLeft: 20, margin: 0 }}>
      {tokenSteps}
      {check}
    </ol>
  );
}

/** Set up: this computer (the welcome page's steps) or another computer (the remote connector), when it has an address. */
function SetUp({ client, c, username }: { client: AssistantClient; c: ConnectorSettings | undefined; username: string }) {
  const [where, setWhere] = useState<"here" | "remote">("here");
  if (!c?.remote_url) {
    return (
      <div className="stack" style={{ gap: 8 }}>
        <AssistantNextSteps assistant={client} username={username} />
        <span className="tiny muted">
          From another computer: RecallSpring needs an address other computers can reach (a server setting, docs/remote-connector.md).
        </span>
      </div>
    );
  }
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="seg" role="group" aria-label={`Where ${TILE[client].name} runs`}>
        <button type="button" aria-pressed={where === "here"} onClick={() => setWhere("here")}>
          On this computer
        </button>
        <button type="button" aria-pressed={where === "remote"} onClick={() => setWhere("remote")}>
          From another computer
        </button>
      </div>
      {where === "here" ? <AssistantNextSteps assistant={client} username={username} /> : <RemoteSteps client={client} c={c} />}
    </div>
  );
}

/** Assistants that signed in (OAuth, ADR-016 §9): one row each, with Disconnect (asks first). */
export function SignIns({ items, label }: { items: ConnectorSignIn[]; label: string }) {
  const qc = useQueryClient();
  const [ending, setEnding] = useState<ConnectorSignIn | null>(null);
  const end = useMutation({
    mutationFn: (g: ConnectorSignIn) => request<{ ended: boolean }>(`/settings/connector/sign-ins/${g.id}/end`, { method: "POST", json: {} }),
    onSuccess: () => {
      setEnding(null);
      void qc.invalidateQueries({ queryKey: keys.connector });
      void qc.invalidateQueries({ queryKey: keys.assistants });
    },
  });
  if (items.length === 0) return null;
  return (
    <>
      <ul className="token-list" aria-label={label}>
        {items.map((g) => (
          <li key={g.id} className="token-item">
            <div className="token-main">
              <strong className="small">
                {g.verified ? g.name : `An app calling itself ${g.name}`}
                {g.return_host ? ` · ${g.return_host}` : " · this computer"}
              </strong>
              {!g.verified && (
                <span className="tiny muted">RecallSpring cannot check which app this is. If you do not recognise it, disconnect it.</span>
              )}
              <span className="tiny muted">
                Allowed {dateTime(g.created_at)} · {g.last_used_at ? `used ${dateTime(g.last_used_at)}` : "not used yet"}
              </span>
            </div>
            <button type="button" className="btn small danger" onClick={() => setEnding(g)} aria-label={`Disconnect ${g.name}`}>
              Disconnect
            </button>
          </li>
        ))}
      </ul>
      <Confirm
        open={ending !== null}
        title={`Disconnect ${ending?.name ?? ""}?`}
        confirmLabel="Disconnect"
        danger
        busy={end.isPending}
        onConfirm={() => ending && end.mutate(ending)}
        onClose={() => setEnding(null)}
      >
        {ending?.name}&apos;s sign-in{ending?.return_host ? ` from ${ending.return_host}` : ""} ends at once: its next request is refused. Its grades
        and your records stay as they are. To use it again, it asks you to sign in. Recorded in History.
        {end.error && <ErrorNote error={end.error} />}
      </Confirm>
    </>
  );
}

/** Manage a connected app: its tokens, a new token, setting up another computer, and Disconnect. */
function Manage({ client, c, username }: { client: AssistantClient; c: ConnectorSettings | undefined; username: string }) {
  const qc = useQueryClient();
  const name = TILE[client].name;
  const make = useNewToken(client);
  const [token, setToken] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<ConnectorToken | null>(null);
  const [disconnecting, setDisconnecting] = useState(false);
  const refresh = () => void qc.invalidateQueries({ queryKey: keys.connector });
  const revoke = useMutation({
    mutationFn: (t: ConnectorToken) => request<ConnectorToken>(`/settings/connector/tokens/${t.id}/revoke`, { method: "POST", json: {} }),
    onSuccess: () => {
      setRevoking(null);
      refresh();
    },
  });
  const disconnect = useDisconnect(client, () => setDisconnecting(false));
  const tokens = (c?.tokens ?? []).filter((t) => t.client === client && !t.revoked_at);
  const signIns = (c?.sign_ins ?? []).filter((g) => g.assistant === client);
  return (
    <div className="stack" style={{ gap: 10 }}>
      {signIns.length > 0 && (
        <>
          <h4 className="small" style={{ margin: 0 }}>
            Sign-ins
          </h4>
          <SignIns items={signIns} label={`${name} sign-ins`} />
        </>
      )}
      <h4 className="small" style={{ margin: 0 }}>
        Tokens
      </h4>
      {tokens.length > 0 ? (
        <ul className="token-list" aria-label={`${name} tokens`}>
          {tokens.map((t) => (
            <TokenRow key={t.id} t={t} onRevoke={setRevoking} />
          ))}
        </ul>
      ) : (
        <p className="small muted">No active tokens.</p>
      )}
      {token && <ShownToken token={token} onHide={() => setToken(null)} />}
      {make.error && <ErrorNote error={make.error} />}
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <button type="button" className="btn small" disabled={make.isPending} onClick={() => make.mutate(undefined, { onSuccess: (t) => setToken(t.token) })}>
          New token
        </button>
        <button type="button" className="btn small danger" onClick={() => setDisconnecting(true)}>
          Disconnect {name}
        </button>
      </div>
      <span className="tiny muted">
        {client === "codex"
          ? "On this computer the Codex script makes its own token; a new one here is for another computer or a manual setup (docs/codex-setup.md)."
          : client === "antigravity"
            ? "On this computer the Antigravity script makes its own token; a new one here is for another computer or a manual setup (docs/antigravity-setup.md)."
            : "On this computer the installer script reads the token from the connector's token file (docs/connector-setup.md)."}
      </span>
      <details className="settings-details">
        <summary>Set up {name} again or on another computer</summary>
        <SetUp client={client} c={c} username={username} />
      </details>
      <Confirm
        open={revoking !== null}
        title="Revoke this token?"
        confirmLabel="Revoke token"
        danger
        busy={revoke.isPending}
        onConfirm={() => revoking && revoke.mutate(revoking)}
        onClose={() => setRevoking(null)}
      >
        {name} using “{revoking?.label}” loses access to RecallSpring immediately. Your study records stay as they are. This cannot be undone; make a
        new token to reconnect.
        {revoke.error && <ErrorNote error={revoke.error} />}
      </Confirm>
      <Confirm
        open={disconnecting}
        title={`Disconnect ${name}?`}
        confirmLabel="Disconnect"
        danger
        busy={disconnect.isPending}
        onConfirm={() => disconnect.mutate()}
        onClose={() => setDisconnecting(false)}
      >
        All {tokens.length === 1 ? "of its tokens (1)" : `${tokens.length} of its tokens`}
        {signIns.length > 0 ? ` and ${signIns.length === 1 ? "its sign-in" : `its ${signIns.length} sign-ins`}` : ""} stop working at once. Its grades and
        your records stay as they are; a new token or sign-in connects it again. Recorded in History.
        {disconnect.error && <ErrorNote error={disconnect.error} />}
      </Confirm>
    </div>
  );
}

/** Disconnect one assistant: revoke all its tokens, or sign out of ChatGPT. */
function useDisconnect(key: AssistantKey, done?: () => void) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      key === "chatgpt"
        ? request<unknown>("/ai/chatgpt/disconnect", { method: "POST" })
        : request<unknown>(`/settings/connector/clients/${key}/disconnect`, { method: "POST", json: {} }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: keys.connector });
      if (key === "chatgpt") void qc.invalidateQueries({ queryKey: STATUS_KEY });
      done?.();
    },
  });
}

function LimitRow({ c }: { c: ConnectorSettings }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [percent, setPercent] = useState(c.limit_percent);
  const [off, setOff] = useState(Boolean(c.limit_off));
  useEffect(() => setPercent(c.limit_percent), [c.limit_percent]);
  useEffect(() => setOff(Boolean(c.limit_off)), [c.limit_off]);
  const max = Math.max(c.max_percent ?? 100, c.limit_percent);
  const save = useMutation({
    mutationFn: () =>
      request<ConnectorSettings>("/settings/connector", {
        method: "PUT",
        json: c.limit_off_allowed ? { limit_percent: percent, limit_off: off } : { limit_percent: percent },
      }),
    onSuccess: (v) => {
      qc.setQueryData(keys.connector, v);
      setOpen(false);
    },
  });
  const projected = Math.max(1, Math.round((c.daily_default * percent) / 100));
  const changed = percent !== c.limit_percent || off !== Boolean(c.limit_off);
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="settings-row">
        <span>
          <h3 className="settings-row-title">Daily request limit</h3>
          <span className="small muted">
            {c.limit_off
              ? `Off · no daily limit for your assistants · ${c.used_today} used today`
              : `${c.limit_percent} % · ${c.daily_limit} requests a day for all assistants together · ${c.used_today} used today`}
          </span>
        </span>
        <button type="button" className="btn small" aria-expanded={open} aria-label="Change the daily request limit" onClick={() => setOpen(!open)}>
          {open ? "Close" : "Change"}
        </button>
      </div>
      {open && (
        <form
          className="stack assistant-steps"
          aria-label="Daily request limit"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <label className="field">
            {percent} % ({projected} requests a day)
            <span className="hint">
              Caps how many calls your assistants make to RecallSpring per day together, so an assistant that goes round in
              circles stops. 100 % is {c.daily_default} a day; a long day of study with a large course can need more.
            </span>
            <input type="range" min={1} max={max} value={percent} disabled={off} onChange={(e) => setPercent(Number(e.target.value))} />
          </label>
          {c.limit_off_allowed && (
            <label className="row small" style={{ gap: 8 }}>
              <input type="checkbox" checked={off} onChange={(e) => setOff(e.target.checked)} />
              No daily limit
            </label>
          )}
          {off && !c.limit_off && (
            <p className="notice warn small" role="note">
              Without a limit nothing stops an assistant that loops: it can make thousands of calls in an hour and fill this
              RecallSpring with questions, notes or cheat-sheet lines you then have to clear up. Calls are still counted. Turn it
              off only while you keep an eye on your assistant, and turn it on again afterwards.
            </p>
          )}
          {save.error && <ErrorNote error={save.error} />}
          <div>
            <button type="submit" className="btn small primary" disabled={!changed || save.isPending}>
              {off && !c.limit_off ? "Turn the limit off" : "Save limit"}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

export function AssistantsPanel({ s, c }: { s: AssistantsStatus; c?: ConnectorSettings }) {
  const qc = useQueryClient();
  const { hash } = useLocation();
  const [params] = useSearchParams();
  const username = useSession().data?.user.username ?? "";
  const label = (key: AssistantKey) => TILE[key].name;
  const [picked, setPicked] = useState<AssistantKey[]>(() => pickedOf(s));
  useEffect(() => setPicked(pickedOf(s)), [s.chosen, s.mix?.join()]);
  const [open, setOpen] = useState<AssistantKey | null>(hash === "#chatgpt" || params.has("chatgpt") ? "chatgpt" : null);
  const [unticking, setUnticking] = useState<AssistantKey | null>(null);
  const save = useSaveProfile();
  const disconnect = useDisconnect(unticking ?? "chatgpt");
  const item = (key: AssistantKey) => s.items.find((i) => i.key === key);
  const order = ASSISTANTS.map((a) => a.key);
  // On a phone or tablet no assistant can be set up yet (2026-11-29); a connected one can still be managed.
  const touch = useTouch();

  function choose(next: AssistantKey[], then?: () => void) {
    const sorted = order.filter((k) => next.includes(k));
    setPicked(sorted);
    save.mutate(choiceBody(sorted), {
      onSuccess: () => {
        void qc.invalidateQueries({ queryKey: keys.assistants });
        then?.();
      },
    });
  }

  function toggle(key: AssistantKey, on: boolean) {
    if (on) {
      choose([...picked, key]);
      if (!item(key)?.connected) setOpen(key);
    } else if (item(key)?.connected) {
      setUnticking(key);
    } else {
      choose(picked.filter((k) => k !== key));
      if (open === key) setOpen(null);
    }
  }

  const rows = order.filter((k) => picked.includes(k) || item(k)?.connected);
  // ChatGPT's connectors and apps RecallSpring does not know: not one of the rows above (ADR-016 §9).
  const others = (c?.sign_ins ?? []).filter((g) => g.assistant === "chatgpt" || g.assistant === "other");
  const connected = s.items.filter((i) => i.connected);
  const leaving = unticking ? item(unticking) : undefined;
  return (
    <>
      <fieldset className="welcome-pick assistant-pick-tiles">
        <legend className="settings-row-title">Assistants you use</legend>
        <div className="welcome-tiles assistant-tiles">
          {order.map((k) => (
            <label key={k} className="welcome-tile">
              <input type="checkbox" checked={picked.includes(k)} disabled={save.isPending} onChange={(e) => toggle(k, e.target.checked)} />
              <span>{label(k)}</span>
            </label>
          ))}
        </div>
        {save.error && <ErrorNote error={save.error} />}
      </fieldset>
      {rows.length === 0 && <p className="small muted">None chosen. RecallSpring works without one: material, notes, reviews and plans.</p>}
      {rows.map((k) => {
        const i = item(k);
        const on = Boolean(i?.connected);
        const verb = k === "chatgpt" ? (on ? "Manage" : "Sign in") : on ? "Manage" : "Set up";
        const detail = on
          ? [k === "chatgpt" ? NEEDS.chatgpt : "", lastUsed(i?.last_used_at ?? null, true), i && i.tokens > 1 ? `${i.tokens} tokens` : ""]
          : [NEEDS[k]];
        return (
          <div key={k} className="stack" style={{ gap: 10 }} id={k === "chatgpt" ? "chatgpt" : undefined}>
            <div className="settings-row">
              <span>
                <span className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                  <h3 className="settings-row-title">{label(k)}</h3>
                  <span className={on ? "chip good" : "chip"}>{k === "chatgpt" ? (on ? "Signed in" : "Not signed in") : on ? "Connected" : "Not connected"}</span>
                  {!picked.includes(k) && <span className="chip">Not in your list</span>}
                  {touch && !on && <span className="chip">Not yet on phone</span>}
                </span>
                <span className="small muted">{touch && !on ? "Set it up on a computer." : detail.filter(Boolean).join(" · ")}</span>
              </span>
              {!(touch && !on) && (
                <button
                  type="button"
                  className="btn small"
                  aria-expanded={open === k}
                  aria-label={`${verb} ${label(k)}`}
                  onClick={() => setOpen(open === k ? null : k)}
                >
                  {open === k ? "Close" : verb}
                </button>
              )}
            </div>
            {open === k && (
              <div className="assistant-steps">
                {k === "chatgpt" ? (
                  <ChatGptPanel />
                ) : on ? (
                  <Manage client={k} c={c} username={username} />
                ) : isClient(k) ? (
                  <SetUp client={k} c={c} username={username} />
                ) : null}
              </div>
            )}
          </div>
        );
      })}
      {others.length > 0 && (
        <div className="stack" style={{ gap: 6 }}>
          <h3 className="settings-row-title">Other apps signed in</h3>
          <SignIns items={others} label="Other apps signed in" />
        </div>
      )}
      {(c?.ended_by_operator ?? []).length > 0 && (
        <div className="stack" style={{ gap: 6 }}>
          <h3 className="settings-row-title">Ended by the operator</h3>
          <ul className="token-list" aria-label="Sign-ins the operator of this server ended">
            {(c?.ended_by_operator ?? []).map((g) => (
              <li key={g.id} className="settings-row">
                <span>
                  <span className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                    <b>{g.name}</b>
                    {g.reason === "app_blocked" ? <span className="chip bad">Blocked</span> : <span className="chip">Signed out</span>}
                  </span>
                  <span className="small muted">
                    {g.reason === "app_blocked"
                      ? "Blocked by the operator of this server. It can no longer read or change your RecallSpring."
                      : `The operator of this server ended this sign-in on ${dateLabel(g.ended_at)}. To use it again, choose Connect in ${g.name}.`}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {c && <LimitRow c={c} />}
      <p className="hint small muted" style={{ margin: 0 }}>
        {connected.length > 1
          ? "Several are connected, so RecallSpring says “your assistant”. "
          : connected.length === 1
            ? `RecallSpring names ${label(connected[0]!.key)} in its tips. `
            : ""}
        Every connected assistant works at the same time; grades are labelled with the one that gave them. Every change is recorded in{" "}
        <Link to="/history">History</Link>.
      </p>
      <Modal open={unticking !== null} title={unticking ? `Stop using ${label(unticking)}?` : ""} onClose={() => setUnticking(null)}>
        {unticking && (
          <>
            <p className="small">
              {unticking === "chatgpt"
                ? "You are still signed in with ChatGPT. Your conversations stay in Chat."
                : `${label(unticking)} is still connected (${[
                    leaving?.tokens ? (leaving.tokens === 1 ? "1 token" : `${leaving.tokens} tokens`) : "",
                    leaving?.sign_ins ? (leaving.sign_ins === 1 ? "1 sign-in" : `${leaving.sign_ins} sign-ins`) : "",
                  ]
                    .filter(Boolean)
                    .join(", ") || "0 tokens"}). Its grades stay as they are.`}
            </p>
            {disconnect.error && <ErrorNote error={disconnect.error} />}
            <div className="row" style={{ justifyContent: "flex-end", gap: 8, flexWrap: "wrap" }}>
              <button type="button" className="btn" onClick={() => setUnticking(null)}>
                Cancel
              </button>
              <button
                type="button"
                className="btn danger"
                disabled={disconnect.isPending}
                onClick={() =>
                  disconnect.mutate(undefined, {
                    onSuccess: () => {
                      const key = unticking;
                      choose(
                        picked.filter((k) => k !== key),
                        () => void qc.invalidateQueries({ queryKey: keys.connector }),
                      );
                      setOpen(null);
                      setUnticking(null);
                    },
                  })
                }
              >
                Also disconnect
              </button>
              <button
                type="button"
                className="btn primary"
                onClick={() => {
                  const key = unticking;
                  choose(picked.filter((k) => k !== key));
                  setUnticking(null);
                }}
              >
                Keep it connected
              </button>
            </div>
            <p className="tiny muted" style={{ margin: 0 }}>
              {unticking === "chatgpt" ? "Signing out ends the ChatGPT sign-in on this computer." : "Disconnect revokes its tokens and sign-ins at once."} Recorded in
              History.
            </p>
          </>
        )}
      </Modal>
    </>
  );
}
