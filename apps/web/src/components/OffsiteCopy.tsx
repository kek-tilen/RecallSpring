import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { request } from "../api";
import { bytes, dateLabel, dateTime, daysFromToday, plural } from "../format";
import { keys } from "../queries";
import type { BackupStatus, OffsiteCheck, OffsiteView } from "../types";
import { Confirm, ErrorNote } from "./ui";

/** Settings › Data & backups › Off-site copy (2026-12-08): once a week the newest encrypted backup goes to an Azure
 * Blob container with a key that can only add files and list them, so a broken or compromised server cannot read,
 * overwrite or delete the copies there. Azure deletes old copies itself (a lifecycle rule). The key is pasted once
 * and never shown again; only its account, container, permissions and end date come back. Operator only. */

type Step = null | "key" | "details";

const CHIP: Record<OffsiteView["state"], { tone: string; label: string }> = {
  off: { tone: "chip", label: "Off" },
  waiting: { tone: "chip", label: "Starting" },
  copying: { tone: "chip", label: "Copying" },
  ok: { tone: "chip good", label: "Working" },
  failing: { tone: "chip bad", label: "Failed" },
  paused: { tone: "chip warn", label: "Paused" },
};

function where(o: OffsiteView): string {
  return `${o.account ?? "?"} / ${o.container ?? "?"}`;
}

/** "in 9 months" or "in 23 days". */
function until(iso: string): string {
  const days = daysFromToday(iso);
  return days >= 60 ? `in ${Math.floor(days / 30)} months` : `in ${plural(Math.max(days, 0), "day")}`;
}

function copyingText(o: OffsiteView): string {
  const p = o.progress;
  return p && p.files ? `copying ${Math.min(p.done + 1, p.files)} of ${p.files} · ${bytes(p.sent)} of ${bytes(p.bytes)}` : "copying…";
}

function summary(o: OffsiteView): string {
  if (o.state === "off") return "Off · a weekly encrypted copy to Azure Blob that this server can add to but never delete";
  if (o.state === "paused")
    return `The access key ended on ${dateLabel(o.expires_at ?? "")}. The copies already in Azure stay until Azure deletes them (${o.keep_days} days).`;
  const head = `Weekly to Azure Blob · ${where(o)}`;
  if (o.state === "copying") return `${head} · ${copyingText(o)}`;
  const last = o.last_success_at ? `last copy ${dateTime(o.last_success_at)}` : "not copied yet";
  if (o.state === "failing") return `${head} · ${last} · ${o.error?.message ?? ""}`;
  if (o.state === "waiting" && o.waiting_for === "backup") return `${head} · waiting for the first encrypted backup`;
  if (o.state === "waiting" || !o.last_success_at) return `${head} · the first copy starts soon`;
  const next = o.next_copy_at ? ` · next ${dateLabel(o.next_copy_at)}` : "";
  return `${head} · ${last} (${bytes(o.bytes ?? 0)}, checked)${next} · access until ${dateLabel(o.expires_at ?? "")}`;
}

function chipOf(o: OffsiteView): { tone: string; label: string } {
  if (o.state === "waiting" && o.waiting_for === "backup") return { tone: "chip", label: "Waiting" };
  if (o.state !== "paused" && o.state !== "off" && o.state !== "failing" && o.ends_soon)
    return { tone: "chip warn", label: `Key ends in ${plural(o.days_left ?? 0, "day")}` };
  return CHIP[o.state];
}

/** "Create, List" from "cl"; Add is harmless (it only adds), the server refuses read, write and delete. */
function canText(permissions: string | undefined): string {
  const names: Record<string, string> = { a: "add", c: "add files", l: "list" };
  const can = [...new Set([...(permissions ?? "")].map((p) => names[p]).filter(Boolean))];
  return `${can.join(", ")} · cannot: read, overwrite, delete`;
}

function KeyForm({ o, encrypted, onDone, onCancel }: { o: OffsiteView; encrypted: boolean; onDone: (v: BackupStatus) => void; onCancel: () => void }) {
  const [url, setUrl] = useState("");
  const [checked, setChecked] = useState<{ url: string; result: OffsiteCheck } | null>(null);
  const check = useMutation({
    mutationFn: (value: string) => request<OffsiteCheck>("/settings/backup/offsite/check", { method: "POST", json: { url: value } }),
    onSuccess: (result, value) => setChecked({ url: value, result }),
    onError: () => setChecked(null),
  });
  const save = useMutation({
    mutationFn: (value: string) => request<BackupStatus>("/settings/backup/offsite", { method: "PUT", json: { url: value } }),
    onSuccess: (v) => {
      setUrl(""); // the secret does not stay in the page
      setChecked(null);
      onDone(v);
    },
  });
  const value = url.trim();
  const ready = checked !== null && checked.url === value;
  const r = checked?.result;
  const replacing = o.state !== "off";
  return (
    <form
      className="assistant-steps stack"
      style={{ gap: 10 }}
      aria-labelledby="offsite-key-h"
      onSubmit={(e) => {
        e.preventDefault();
        if (ready) save.mutate(value);
        else if (value) check.mutate(value);
      }}
    >
      <h4 id="offsite-key-h" className="backup-key-title">
        {replacing ? "A new key for the off-site copy" : "Off-site copy to Azure Blob"}
      </h4>
      <p className="small" style={{ margin: 0 }}>
        Paste the container&apos;s SAS address from the Azure portal (Storage account › Containers › your container › Shared access tokens), made with{" "}
        <strong>only Create and List</strong>. The guide <code>{o.guide}</code> lists every setting.
        {replacing && " The copies already in Azure stay; the next copy uses the new key."}
      </p>
      {!encrypted && <p className="small warn-text" style={{ margin: 0 }}>Turn on encryption first: only encrypted backups leave this server.</p>}
      <label className="stack" style={{ gap: 4 }}>
        <span className="small">Container SAS address</span>
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={url}
          maxLength={2000}
          placeholder="https://<account>.blob.core.windows.net/<container>?sv=…"
          onChange={(e) => setUrl(e.target.value)}
        />
      </label>
      {r && ready && (
        <ul className="folder-checks" aria-label="What the key allows">
          <li data-level="ok">
            <span aria-hidden="true">✓</span>
            <span>https, an Azure Blob address</span>
          </li>
          <li data-level="ok">
            <span aria-hidden="true">✓</span>
            <span>
              Storage account {r.account}, container {r.container}
            </span>
          </li>
          <li data-level="ok">
            <span aria-hidden="true">✓</span>
            <span>Can add files and list; cannot read, overwrite or delete</span>
          </li>
          <li data-level="ok">
            <span aria-hidden="true">✓</span>
            <span>
              Valid until {dateLabel(r.expires_at)} ({until(r.expires_at)})
            </span>
          </li>
          <li data-level="ok">
            <span aria-hidden="true">✓</span>
            <span>Test file written ({r.test_file}; Azure deletes it with the copies)</span>
          </li>
        </ul>
      )}
      <p className="tiny muted" style={{ margin: 0 }}>
        Region, Cool tier, the {o.keep_days}-day delete rule and soft delete are set in Azure, not here: RecallSpring cannot see them with an add-only key.
        The address is stored in the server&apos;s secrets folder and never shown again.
      </p>
      {check.error && <ErrorNote error={check.error} />}
      {save.error && <ErrorNote error={save.error} />}
      <div className="row" style={{ justifyContent: "flex-end" }}>
        <button type="button" className="btn small" onClick={onCancel}>
          Cancel
        </button>
        <button type="button" className="btn small" disabled={!value || !encrypted || check.isPending} onClick={() => check.mutate(value)}>
          Check
        </button>
        <button type="submit" className="btn primary small" disabled={!ready || save.isPending}>
          Save and copy now
        </button>
      </div>
    </form>
  );
}

export function OffsiteCopyRow({ b }: { b: BackupStatus }) {
  const qc = useQueryClient();
  const o = b.offsite;
  const [step, setStep] = useState<Step>(null);
  const [stopping, setStopping] = useState(false);
  const setView = (v: BackupStatus) => qc.setQueryData(keys.backup, v);
  const copyNow = useMutation({
    mutationFn: () => request<BackupStatus>("/settings/backup/offsite/copy", { method: "POST", json: {} }),
    onSuccess: setView,
  });
  const stop = useMutation({
    mutationFn: () => request<BackupStatus>("/settings/backup/offsite/stop", { method: "POST", json: {} }),
    onSuccess: (v) => {
      setView(v);
      setStopping(false);
      setStep(null);
      void qc.invalidateQueries({ queryKey: keys.history });
      void qc.invalidateQueries({ queryKey: keys.dashboard });
    },
  });

  // While copying: follow the progress.
  const copying = o?.state === "copying";
  useEffect(() => {
    if (!copying) return;
    const id = window.setInterval(() => void qc.invalidateQueries({ queryKey: keys.backup }), 2000);
    return () => window.clearInterval(id);
  }, [copying, qc]);

  if (!o) return null;
  const on = o.state !== "off";
  const encrypted = b.encryption.on;
  const chip = chipOf(o);
  const warn = o.state === "failing" || o.state === "paused";
  const saved = (v: BackupStatus) => {
    setView(v);
    setStep("details");
    void qc.invalidateQueries({ queryKey: keys.history });
    void qc.invalidateQueries({ queryKey: keys.dashboard });
  };

  let action: ReactNode = null;
  if (b.can_change) {
    if (!on && !encrypted && step === null)
      action = (
        <a className="small" href="#backup-encryption">
          Turn on encryption first
        </a>
      );
    else if (step !== null)
      action = (
        <button type="button" className="btn small" aria-expanded onClick={() => setStep(null)}>
          Close
        </button>
      );
    else if (o.state === "paused")
      action = (
        <button type="button" className="btn primary small" onClick={() => setStep("key")}>
          Paste a new key…
        </button>
      );
    else
      action = (
        <button type="button" className="btn small" aria-expanded={false} onClick={() => setStep(on ? "details" : "key")}>
          {on ? "Details" : "Set up…"}
        </button>
      );
  }

  return (
    <div id="offsite-copy">
      <div className="settings-row">
        <span style={{ minWidth: 0 }}>
          <h3 className="settings-row-title">
            Off-site copy {on && <span className={chip.tone}>{chip.label}</span>}
          </h3>
          <span className={`small ${warn ? "warn-text" : "muted"}`}>{summary(o)}</span>
        </span>
        {action}
      </div>

      {o.state === "paused" && step === null && (
        <p className="small muted" style={{ margin: "0 0 8px" }}>
          Local backups go on as usual. Nothing is lost; there is just no off-site copy until a new key is pasted.
        </p>
      )}
      {o.state !== "paused" && o.ends_soon && o.expires_at && step === null && (
        <p className="notice warn small" role="status">
          The access key ends on {dateLabel(o.expires_at)}. Make a new one in the Azure portal (same container, Create and List) and paste it here
          before then, or the weekly copy pauses.
        </p>
      )}
      {o.waiting_for === "backup" && step === null && (
        <p className="small muted" style={{ margin: "0 0 8px" }}>
          Only encrypted backups leave this server, and every backup so far was made before encryption was on. The copy starts after the next
          backup; Back up now starts it sooner.
        </p>
      )}
      {o.state === "failing" && o.next_try_at && step === null && (
        <p className="small muted" style={{ margin: "0 0 8px" }}>
          Tries again {dateTime(o.next_try_at)}.
        </p>
      )}

      {step === "key" && <KeyForm o={o} encrypted={encrypted} onDone={saved} onCancel={() => setStep(on ? "details" : null)} />}

      {step === "details" && on && (
        <section className="assistant-steps stack" style={{ gap: 10 }} aria-label="Off-site copy">
          <dl className="kv">
            <dt>Where</dt>
            <dd>Azure Blob · {where(o)}</dd>
            <dt>Last copy</dt>
            <dd>
              {o.last_success_at
                ? `${dateTime(o.last_success_at)} · ${plural(o.files ?? 0, "file")} · ${bytes(o.bytes ?? 0)} · checked`
                : "Not yet"}
            </dd>
            <dt>Copies in Azure</dt>
            <dd>
              About {o.copies ?? 0} (Azure deletes each after {o.keep_days} days)
            </dd>
            <dt>Key can</dt>
            <dd>{canText(o.permissions)}</dd>
            <dt>Access until</dt>
            <dd>
              {o.expires_at ? `${dateLabel(o.expires_at)} (${o.state === "paused" ? "ended" : until(o.expires_at)})` : "?"}
            </dd>
            {o.next_copy_at && o.state !== "paused" && (
              <>
                <dt>Next copy</dt>
                <dd>{dateLabel(o.next_copy_at)}, after that day&apos;s backup</dd>
              </>
            )}
            {o.next_try_at && o.state === "failing" && (
              <>
                <dt>Next try</dt>
                <dd>{dateTime(o.next_try_at)}</dd>
              </>
            )}
            <dt>Encrypted</dt>
            <dd>With recovery key {b.encryption.key_id ?? "?"} (the same as the backups)</dd>
          </dl>
          {o.state === "copying" && (
            <p className="small" role="status" style={{ margin: 0 }}>
              {copyingText(o).replace(/^c/, "C")}
            </p>
          )}
          {o.error && <p className="small warn-text" style={{ margin: 0 }}>{o.error.message}</p>}
          {o.waiting_for === "backup" && (
            <p className="small muted" style={{ margin: 0 }}>
              Waiting for the first encrypted backup. The copy starts after the next backup; Back up now starts it sooner.
            </p>
          )}
          {copyNow.error && <ErrorNote error={copyNow.error} />}
          <div className="row">
            {o.state !== "paused" && (
              <button type="button" className="btn small" onClick={() => copyNow.mutate()} disabled={copyNow.isPending || copying}>
                Copy now
              </button>
            )}
            <button type="button" className={`btn small${o.state === "paused" ? " primary" : ""}`} onClick={() => setStep("key")}>
              {o.state === "paused" ? "Paste a new key…" : "Replace key…"}
            </button>
            <button type="button" className="btn small" onClick={() => setStopping(true)}>
              Stop off-site copy…
            </button>
          </div>
        </section>
      )}
      <Confirm
        open={stopping}
        title="Stop the off-site copy?"
        confirmLabel="Stop off-site copy"
        busy={stop.isPending}
        onConfirm={() => stop.mutate()}
        onClose={() => setStopping(false)}
      >
        RecallSpring forgets the key and makes no more weekly copies. The copies already in Azure stay until Azure&apos;s own rule deletes them (
        {o.keep_days} days); this server cannot delete them. The backups on this computer stay. This is recorded in History.
        {stop.error && <ErrorNote error={stop.error} />}
      </Confirm>
    </div>
  );
}
