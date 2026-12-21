import { useQuery } from "@tanstack/react-query";
import { API, get } from "../api";
import { dateTime } from "../format";
import type { ServerStatus } from "../types";

/**
 * Whether RecallSpring's background programs run (owner decision 2026-11-22: they run without a window). The API
 * answers this page, so it runs; the worker is known from its heartbeat (services/api runtime.py). Only the operator
 * sees it, with the commands of the way this server was installed (2026-12-21).
 */

export interface Readiness {
  status: "ready" | "not_ready";
  checks: { database: boolean; contracts: boolean };
  worker?: { state: "running" | "stopped" | "unknown"; last_seen: string | null };
}

type Install = NonNullable<ServerStatus["install"]>;

/** The commands for starting again, the status and the logs. */
export const COMMANDS: Record<Install, { restart: string; status: string; logs: string; worker: string }> = {
  windows: {
    restart: "scripts\\start-local.ps1 -Restart",
    status: "scripts\\start-local.ps1 -Status",
    logs: "scripts\\logs.ps1",
    worker: "-Worker",
  },
  docker: { restart: "recallspring start", status: "recallspring status", logs: "recallspring logs", worker: "--worker" },
  source: { restart: "", status: "", logs: "", worker: "" },
};

async function readiness(): Promise<Readiness> {
  // 503 still carries the checks, so read the body whatever the status.
  const r = await fetch(`${API}/health/ready`, { credentials: "same-origin" });
  return (await r.json()) as Readiness;
}

export function ServiceStatus() {
  const q = useQuery({ queryKey: ["health", "ready"], queryFn: readiness, refetchInterval: 30_000 });
  // The same query as Settings › Server, so it is asked once.
  const server = useQuery({ queryKey: ["server"], queryFn: () => get<ServerStatus>("/server") });
  const c = COMMANDS[server.data?.install ?? "source"];
  const docker = server.data?.install === "docker";
  if (q.isPending) return <p className="small muted">Checking…</p>;
  if (q.isError)
    return <p className="notice warn small">RecallSpring did not answer.{c.restart && <> Run <code>{c.restart}</code>.</>}</p>;
  const r = q.data;
  const worker = r.worker?.state ?? "unknown";
  const ok = r.status === "ready" && worker === "running";
  return (
    <div className="stack" style={{ gap: 6 }}>
      <p className="small" style={{ margin: 0 }} role="status">
        <span className={`chip ${r.status === "ready" ? "good" : "warn"}`}>API {r.status === "ready" ? "ok" : "database unavailable"}</span>{" "}
        <span className={`chip ${worker === "running" ? "good" : "warn"}`}>
          Worker {worker === "running" ? "running" : worker === "stopped" ? "stopped" : "not seen yet"}
        </span>
      </p>
      {worker === "stopped" && r.worker?.last_seen && (
        <p className="small muted" style={{ margin: 0 }}>
          Last seen {dateTime(r.worker.last_seen)}. Imports and automatic backups wait until it runs again.
        </p>
      )}
      {c.status ? (
        <p className="tiny muted" style={{ margin: 0 }}>
          {ok ? (docker ? "Both run in their own containers. " : "Both run in the background without a window. ") : <>Start them with <code>{c.restart}</code>. </>}
          Status: <code>{c.status}</code> · logs: <code>{c.logs}</code> (<code>{c.worker}</code> for the worker)
          {docker && ", in the install folder"}.
        </p>
      ) : (
        ok && <p className="tiny muted" style={{ margin: 0 }}>Both run.</p>
      )}
    </div>
  );
}
