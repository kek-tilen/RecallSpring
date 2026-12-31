import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, request } from "../api";
import { dateTime } from "../format";
import { aboutCost, connectionName, connectionsOf, EFFORT_LABELS, isClaude, PROVIDER_LABELS, usd } from "../grading";
import { keys, useGrading } from "../queries";
import type { GradingConnection, GradingEffort, GradingMode, GradingModel, GradingProvider, GradingSettings } from "../types";
import { Async, Confirm, ErrorNote } from "./ui";

/**
 * Settings › Assistants › Grading in the app (mockup approved 2026-11-29): answers saved in RecallSpring are graded
 * with the learner's own key, also on the phone. The key is tested before it is kept and never shown again; a monthly
 * limit in USD is required; nothing switches to another model or provider.
 *
 * Several connections (mockup `grading-connections`, 2026-11-29): one card per provider and address, each with its key
 * and models; the default model, the model for harder questions, the limit and when answers are graded are shared.
 */
export function GradingInApp() {
  const q = useGrading();
  const g = q.data;
  const conns = connectionsOf(g);
  const bad = conns.filter((c) => c.state !== "working" || !c.has_key).length;
  return (
    <div className="settings-block grading-in-app" id="grading">
      <h3 className="settings-row-title grading-title">
        Grading in the app
        {conns.length > 1 && <span className={bad ? "chip bad" : "chip good"}>{bad ? `${bad} not working` : "Working"}</span>}
      </h3>
      <Async q={q}>{(g) => <GradingBody g={g} />}</Async>
    </div>
  );
}

function GradingBody({ g }: { g: GradingSettings }) {
  const [editing, setEditing] = useState(false);
  if (!g.configured && !editing) {
    return (
      <div className="stack" style={{ gap: 8 }}>
        <p className="small muted">
          Answers you save in RecallSpring (Review now, simulations, quizzes) can be graded with your own AI key, right away or
          when you ask, also on your phone. Your assistants keep grading what you answer in a conversation with them.
        </p>
        <div>
          <button type="button" className="btn small" onClick={() => setEditing(true)}>
            Set up grading with your key
          </button>
        </div>
      </div>
    );
  }
  if (!g.configured) return <SetupForm g={g} onDone={() => setEditing(false)} />;
  return <Working g={g} />;
}

const MODE_LABELS: Record<GradingMode, string> = {
  right_away: "Grade them right away with my key",
  when_asked: "Grade them with my key when I ask",
  assistant: "Leave them for my assistant",
};

/**
 * The first setup (with the monthly limit), another connection (``adding``), or a new address, key or model for one
 * connection (``conn``). Always tested with one tiny grading request before anything is kept.
 */
function SetupForm({ g, conn, adding, onDone }: { g: GradingSettings; conn?: GradingConnection; adding?: boolean; onDone: () => void }) {
  const qc = useQueryClient();
  const first = conn ? (conn.models.find((m) => m.is_default) ?? conn.models[0]) : undefined;
  const offered = SETUP_PROVIDERS.filter(([p]) => (g.providers?.length ? g.providers.includes(p) : true));
  const [provider, setProvider] = useState<GradingProvider>(conn?.provider ?? "azure_openai");
  const [baseUrl, setBaseUrl] = useState(conn?.base_url ? displayUrl(conn.provider, conn.base_url) : "");
  const [model, setModel] = useState(first?.model ?? "");
  const [key, setKey] = useState("");
  const [limit, setLimit] = useState(String(g.monthly_limit_usd ?? 5));
  const [priceIn, setPriceIn] = useState(first ? String(first.price_in_per_mtok) : "");
  const [priceOut, setPriceOut] = useState(first ? String(first.price_out_per_mtok) : "");
  const [showPrices, setShowPrices] = useState(!!first);
  // Sending an answer to a provider on every save is the learner's own choice (2026-12-31): never set for them.
  const [mode, setMode] = useState<GradingMode>("when_asked");
  const setup = !g.configured;
  const azure = provider === "azure_openai";
  const anthropic = provider === "anthropic_api";
  const foundry = provider === "foundry_anthropic";
  const openai = provider === "openai";
  const noAddress = anthropic || openai; // one fixed address
  const save = useMutation({
    mutationFn: () => {
      const body = {
        provider,
        base_url: noAddress ? "" : baseUrl.trim(),
        model: model.trim(),
        api_key: key.trim() || undefined,
        price_in_per_mtok: showPrices && priceIn !== "" ? Number(priceIn) : undefined,
        price_out_per_mtok: showPrices && priceOut !== "" ? Number(priceOut) : undefined,
      };
      if (adding) return request<GradingSettings>("/settings/grading/connections", { method: "POST", json: body });
      if (conn?.id) return request<GradingSettings>(`/settings/grading/connections/${conn.id}`, { method: "PUT", json: body });
      return request<GradingSettings>("/settings/grading", {
        method: "PUT",
        json: { ...body, monthly_limit_usd: setup ? Number(limit) : undefined, mode: setup ? mode : undefined },
      });
    },
    onSuccess: (view) => {
      qc.setQueryData(keys.grading, view);
      setKey("");
      onDone();
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === "grading_price_missing") setShowPrices(true);
    },
  });
  const keyNeeded = !conn?.has_key || provider !== conn.provider;
  const keyRequired = azure || openai || isClaude(provider);
  const ready =
    (noAddress || baseUrl.trim()) && model.trim() && (!setup || Number(limit) > 0) && (!keyNeeded || key.trim() || !keyRequired);
  const label = PROVIDER_LABELS[provider];
  const title = adding ? "Add a connection" : conn ? `Change ${connectionName(conn)}` : "Set up grading with your key";
  return (
    <form
      className="stack grading-form"
      aria-label={title}
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      {adding && <div className="tiny muted grading-models-title">Add a connection</div>}
      <div className="seg" role="group" aria-label="Provider">
        {offered.map(([p, name]) => (
          <button key={p} type="button" aria-pressed={provider === p} onClick={() => setProvider(p)}>
            {name}
          </button>
        ))}
      </div>
      <div className="grading-two">
        {!noAddress && (
          <label className="field">
            {azure ? "Endpoint" : foundry ? "Target URI" : "Base URL"}
            <input
              type="url"
              inputMode="url"
              autoComplete="off"
              spellCheck={false}
              placeholder={
                azure
                  ? "https://my-resource.openai.azure.com"
                  : foundry
                    ? "https://my-foundry.services.ai.azure.com/anthropic"
                    : "https://api.example.com/v1"
              }
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
            />
            {foundry && <span className="hint">Foundry portal › Build › Models › your deployment › Details.</span>}
          </label>
        )}
        <label className="field">
          {azure || foundry ? "Deployment name" : "Model"}
          <input
            type="text"
            autoComplete="off"
            spellCheck={false}
            placeholder={isClaude(provider) ? "claude-haiku-5-5" : openai ? "gpt-5-mini" : ""}
            value={model}
            onChange={(e) => setModel(e.target.value)}
          />
          {anthropic && (
            <span className="hint">
              For example claude-haiku-5-5 (least expensive) or claude-sonnet-5-5. You can add more models after the test.
            </span>
          )}
        </label>
      </div>
      <label className="field">
        {foundry ? "Key" : "API key"}
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          placeholder={
            conn?.has_key && !keyNeeded
              ? `Keep the saved key (…${conn.key_hint ?? ""})`
              : anthropic
                ? "sk-ant-…"
                : openai
                  ? "sk-…"
                  : foundry
                  ? "Key from the same page"
                  : ""
          }
          value={key}
          onChange={(e) => setKey(e.target.value)}
        />
        <span className="hint">
          {anthropic ? "From console.anthropic.com › API keys. " : openai ? "From platform.openai.com › API keys. " : ""}
          {g.cloud
            ? `Stored encrypted on this server and never shown again, not even to you. Like any hosted service that calls a provider for you, the server's operator could technically use it: set a budget at ${label} as well.`
            : "Stored encrypted on your RecallSpring server. It is never shown again, not even to you."}
        </span>
      </label>
      <div className="grading-two">
        {setup && (
          <label className="field">
            Monthly limit (USD)
            <input type="number" min={0.5} max={1000} step={0.5} inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} />
            <span className="hint">
              Grading stops at the limit. Set a budget
              {azure || foundry ? " in Azure" : anthropic ? " in the Claude Console" : openai ? " at OpenAI" : " with your provider"} as
              well.
            </span>
          </label>
        )}
        {showPrices ? (
          <fieldset className="field grading-prices">
            <legend>Price per 1M tokens (USD)</legend>
            <span className="row" style={{ gap: 8 }}>
              <input aria-label="Input price per million tokens" type="number" min={0} step={0.01} inputMode="decimal" value={priceIn} onChange={(e) => setPriceIn(e.target.value)} placeholder="in" />
              <input aria-label="Output price per million tokens" type="number" min={0} step={0.01} inputMode="decimal" value={priceOut} onChange={(e) => setPriceOut(e.target.value)} placeholder="out" />
            </span>
            <span className="hint">From your provider&apos;s price page. 0 and 0 for a model on your own computer.</span>
          </fieldset>
        ) : (
          <p className="small muted grading-price-note">
            The price is filled in from the model&apos;s list price after the test.{" "}
            <button type="button" className="linklike" onClick={() => setShowPrices(true)}>
              Enter it yourself
            </button>
          </p>
        )}
      </div>
      {adding && g.monthly_limit_usd !== undefined && (
        <p className="small muted" style={{ margin: 0 }}>
          Counts towards your monthly limit of {usd(g.monthly_limit_usd)}, together with your other connections.
        </p>
      )}
      {conn && conn.models.length > 1 && (
        <p className="small muted" style={{ margin: 0 }}>
          A new {azure || foundry ? "endpoint" : "address"} removes this connection&apos;s other models: they were at the old one.
        </p>
      )}
      {foundry && (
        <p className="notice small" style={{ margin: 0 }}>
          Claude in Foundry is billed through the Azure Marketplace. Azure credits usually do not cover it; check Cost Management.
        </p>
      )}
      {setup && (
        <fieldset className="plain-choice grading-modes">
          <legend>When to grade the answers you save</legend>
          {(["when_asked", "right_away"] as const).map((m) => (
            <label key={m} className="check-row small">
              <input type="radio" name="grading-first-mode" checked={mode === m} onChange={() => setMode(m)} />
              <span>
                {MODE_LABELS[m]}
                <span className="hint" style={{ display: "block" }}>
                  {m === "when_asked"
                    ? "Nothing is sent until you press Grade."
                    : `Each answer goes to ${label} as soon as you save it, and each one can cost you money.`}
                </span>
              </span>
            </label>
          ))}
          <span className="hint small muted">You can change this at any time.</span>
        </fieldset>
      )}
      <p className="notice small" style={{ margin: 0 }}>
        Sent to {label} with each answer it grades: the question with its level and expected points, your answer and whether your
        notes were open, and the excerpts from your material it is based on. The test sends a made-up example, nothing of yours.
      </p>
      {save.error instanceof ApiError && save.error.code === "grading_price_missing" ? (
        // Not an error: the key works, only the price is unknown.
        <p className="notice warn small" role="status" style={{ margin: 0 }}>
          {save.error.message}
        </p>
      ) : (
        save.error && <ErrorNote error={save.error} />
      )}
      <div className="row" style={{ gap: 8 }}>
        <button type="submit" className="btn small primary" disabled={!ready || save.isPending}>
          {save.isPending ? "Testing…" : "Test and save"}
        </button>
        <button type="button" className="btn small" onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}

const SETUP_PROVIDERS: [GradingProvider, string][] = [
  ["azure_openai", "Azure OpenAI"],
  ["anthropic_api", "Claude (Anthropic)"],
  ["foundry_anthropic", "Claude in Foundry"],
  ["openai", "OpenAI"],
  ["openai_compatible", "Other"],
];

/** The Azure endpoint as the learner typed it, without the /openai/v1 RecallSpring adds. */
function displayUrl(provider: GradingProvider | undefined, url: string): string {
  return provider === "azure_openai" ? url.replace(/\/openai\/v1$/, "") : url;
}

/** Cards open on wide screens and when there is only one; on a phone, one 44 px row per connection. */
function wide(): boolean {
  try {
    return typeof window.matchMedia !== "function" || !window.matchMedia("(max-width: 640px)").matches;
  } catch {
    return true;
  }
}

function Working({ g }: { g: GradingSettings }) {
  const qc = useQueryClient();
  const conns = connectionsOf(g);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [limitOpen, setLimitOpen] = useState(false);
  const [limit, setLimit] = useState(String(g.monthly_limit_usd ?? 5));
  const options = useMutation({
    mutationFn: (body: { mode?: GradingMode; monthly_limit_usd?: number }) =>
      request<GradingSettings>("/settings/grading/options", { method: "PUT", json: body }),
    onSuccess: (view) => {
      qc.setQueryData(keys.grading, view);
      setLimitOpen(false);
      void qc.invalidateQueries({ queryKey: ["answers"] });
    },
  });
  const remove = useMutation({
    mutationFn: () => request<GradingSettings>("/settings/grading/remove", { method: "POST" }),
    onSuccess: (view) => {
      qc.setQueryData(keys.grading, view);
      setRemoving(false);
    },
  });
  const spent = g.month_spent_usd ?? 0;
  const cap = g.monthly_limit_usd ?? 0;
  const share = cap > 0 ? Math.min(100, (spent / cap) * 100) : 0;
  const several = conns.length > 1;
  const defaultConn = conns.find((c) => c.is_default);
  const defaultDown = several && defaultConn && (defaultConn.state !== "working" || !defaultConn.has_key);
  const allModels = conns.flatMap((c) => c.models);
  const maxConns = g.max_connections ?? 5;
  const maxModels = g.max_models ?? 10;
  const room = conns.length < maxConns && allModels.length < maxModels;
  return (
    <div className="stack" style={{ gap: 10 }}>
      {defaultDown && defaultConn && (
        <p className="notice warn small" role="status" style={{ margin: 0 }}>
          Your default model&apos;s connection ({connectionName(defaultConn)}) is not working, so new answers wait. Fix its key, or
          choose another default.
        </p>
      )}
      {g.default_not_offered && (
        <p className="notice warn small" role="status" style={{ margin: 0 }}>
          Your default model is on a connection this server does not offer. Answers are saved and wait for a grade; choose another
          default model.
        </p>
      )}
      {several && <div className="tiny muted grading-models-title">Connections</div>}
      {conns.map((c) => (
        <ConnectionCard key={c.id || "only"} g={g} c={c} single={!several} roomForModel={allModels.length < maxModels} />
      ))}
      {adding ? (
        <div className="grading-conn">
          <SetupForm g={g} adding onDone={() => setAdding(false)} />
        </div>
      ) : (
        <div className="row" style={{ gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <button type="button" className="btn small" disabled={!room} onClick={() => setAdding(true)}>
            + Add a connection
          </button>
          {several && (
            <span className="tiny muted">
              {conns.length} of {maxConns} · {allModels.length} of {maxModels} models
            </span>
          )}
        </div>
      )}
      <div className="stack grading-shared" style={{ gap: 10 }}>
        {several && <div className="tiny muted grading-models-title">For all connections</div>}
        <SharedModels g={g} conns={conns} />
        <div>
          <p className="small" style={{ margin: 0 }}>
            This month: {usd(spent)} of {usd(cap)}
          </p>
          <div className="meter grading-meter" role="img" aria-label={`${usd(spent)} of ${usd(cap)} used this month`}>
            <span style={{ width: `${share}%`, background: g.limit_reached ? "var(--danger)" : "var(--primary)" }} />
          </div>
          <p className="tiny muted" style={{ margin: "2px 0 0" }}>
            {g.limit_reached
              ? "Monthly limit reached. Answers wait until the 1st or a higher limit."
              : g.per_answer_usd !== undefined
                ? `${aboutCost(g.per_answer_usd).replace(/^./, (ch) => ch.toUpperCase())} an answer.`
                : null}
            {!g.limit_reached && g.near_limit ? " Most of this month's limit is used." : ""}
          </p>
          {several && (
            <p className="tiny muted" style={{ margin: "2px 0 0" }}>
              {conns.map((c) => `${shortName(c, conns)} ${usd(c.month_spent_usd)}`).join(" · ")}
              {(g.earlier_spent_usd ?? 0) > 0 ? ` · removed connections ${usd(g.earlier_spent_usd ?? 0)}` : ""}
            </p>
          )}
        </div>
        <fieldset className="plain-choice grading-modes">
          <legend className="tiny muted">Answers you save in RecallSpring</legend>
          {(Object.keys(MODE_LABELS) as GradingMode[]).map((m) => (
            <label key={m} className="check-row small">
              <input
                type="radio"
                name="grading-mode"
                checked={g.mode === m}
                disabled={options.isPending}
                onChange={() => options.mutate({ mode: m })}
              />
              <span>{MODE_LABELS[m]}</span>
            </label>
          ))}
          <span className="hint small muted">Answers you give in a conversation with an assistant are always graded by that assistant.</span>
        </fieldset>
        {limitOpen && (
          <form
            className="row grading-limit"
            aria-label="Monthly limit"
            onSubmit={(e) => {
              e.preventDefault();
              options.mutate({ monthly_limit_usd: Number(limit) });
            }}
          >
            <label className="field">
              Monthly limit (USD)
              <input type="number" min={0.5} max={1000} step={0.5} inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} />
            </label>
            <button type="submit" className="btn small primary" disabled={!(Number(limit) > 0) || options.isPending}>
              Save limit
            </button>
          </form>
        )}
        {options.error && <ErrorNote error={options.error} />}
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <button type="button" className="btn small" aria-expanded={limitOpen} onClick={() => setLimitOpen(!limitOpen)}>
            Change limit
          </button>
          <button type="button" className="btn small danger-text" onClick={() => setRemoving(true)}>
            {several ? "Remove all keys…" : "Remove key…"}
          </button>
        </div>
      </div>
      <Confirm
        open={removing}
        title={several ? "Remove all your keys?" : "Remove your key?"}
        confirmLabel={several ? "Remove all keys" : "Remove key"}
        danger
        busy={remove.isPending}
        onConfirm={() => remove.mutate()}
        onClose={() => setRemoving(false)}
      >
        <p>
          {several ? "The keys of all your connections are" : "The key is"} deleted from this server and answers you save wait for
          your assistant again. Grades already given stay.
        </p>
        {remove.error && <ErrorNote error={remove.error} />}
      </Confirm>
    </div>
  );
}

/** "Azure OpenAI"; with the resource when the same provider is there twice; the host for other services. */
function shortName(c: GradingConnection, conns: GradingConnection[]): string {
  if (c.provider === "openai_compatible") return connectionName(c).split(" · ")[1] || c.provider_label;
  return conns.filter((o) => o.provider === c.provider).length > 1 ? connectionName(c) : c.provider_label;
}

/** $0.2 and $10, not $0.2000 */
function price(n: number): string {
  return `$${Number(n.toFixed(4))}`;
}

/**
 * One connection (2026-11-29): its address, key, state and models (each Azure deployment or model with its price).
 * Its failure marks only this card; nothing is sent to another connection by itself.
 */
function ConnectionCard({ g, c, single, roomForModel }: { g: GradingSettings; c: GradingConnection; single: boolean; roomForModel: boolean }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(() => single || wide());
  const [changing, setChanging] = useState(false);
  const [addingModel, setAddingModel] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [removing, setRemoving] = useState(false);
  const conns = connectionsOf(g);
  const others = conns.filter((o) => o.id !== c.id).flatMap((o) => o.models.map((m) => ({ m, o })));
  const [newDefault, setNewDefault] = useState(others[0]?.m.id ?? "");
  const remove = useMutation({
    mutationFn: async () => {
      if (c.is_default && others.length > 0) {
        await request<GradingSettings>(`/settings/grading/models/${newDefault}`, { method: "PATCH", json: { make_default: true } });
      }
      if (single) return request<GradingSettings>("/settings/grading/remove", { method: "POST" });
      return request<GradingSettings>(`/settings/grading/connections/${c.id}/remove`, { method: "POST" });
    },
    onSuccess: (view) => {
      qc.setQueryData(keys.grading, view);
      setRemoving(false);
    },
    onError: () => void qc.invalidateQueries({ queryKey: keys.grading }),
  });
  const notOffered = c.offered === false;
  const working = c.state === "working" && c.has_key && !notOffered;
  const name = connectionName(c);
  const deployments = c.provider === "azure_openai" || c.provider === "foundry_anthropic";
  const holdsHarder = c.models.some((m) => m.is_harder || m.id === g.harder_model_id);
  const summary = (
    <span className="grading-conn-head">
      <span>
        <span>{name}</span>
        <span className="small muted">
          {c.has_key ? `Key ending …${c.key_hint ?? ""}` : "The key could not be read on this server: add it again"}
          {c.tested_at ? ` · tested ${dateTime(c.tested_at)}` : ""}
        </span>
      </span>
      <span className={working ? "chip good" : notOffered ? "chip warn" : "chip bad"}>
        {working ? "Working" : notOffered ? "Not offered here" : "Not working"}
      </span>
    </span>
  );
  if (changing) {
    return (
      <div className="grading-conn">
        <SetupForm g={g} conn={c} onDone={() => setChanging(false)} />
      </div>
    );
  }
  const body = (
    <div className="stack" style={{ gap: 8 }}>
      {!working && c.reason && <p className="notice warn small" style={{ margin: 0 }}>{c.reason}</p>}
      <ul className="grading-model-list" aria-label={single ? "Models" : `${name} models`}>
        {c.models.map((m) =>
          editing === m.id ? (
            <li key={m.id}>
              <ModelEdit m={m} lastOne={c.models.length === 1} onDone={() => setEditing(null)} />
            </li>
          ) : (
            <li key={m.id} className="grading-model-row">
              <span>
                <strong className="grading-model-name">{m.model}</strong>
                {m.is_default && <span className="chip small">Default</span>}
                {(m.is_harder || m.id === g.harder_model_id) && <span className="chip small">Harder questions</span>}
                {m.reported_model && m.reported_model !== m.model && <span className="muted small"> ({m.reported_model})</span>}
              </span>
              <span className="tiny muted">
                in {price(m.price_in_per_mtok)} · out {price(m.price_out_per_mtok)}
                {m.effort ? ` · thinking ${EFFORT_LABELS[m.effort]}` : ""} · {aboutCost(m.per_answer_usd)} an answer
              </span>
              <button type="button" className="linklike small" onClick={() => setEditing(m.id)} aria-label={`Edit ${m.model}`}>
                Edit
              </button>
            </li>
          ),
        )}
      </ul>
      {addingModel && <AddModel connection={c} onDone={() => setAddingModel(false)} />}
      {!addingModel && (
        <div className="row grading-conn-actions">
          <button type="button" className="btn small" disabled={!roomForModel || !c.has_key || notOffered} onClick={() => setAddingModel(true)}>
            {deployments ? "+ Add a deployment" : "+ Add a model"}
          </button>
          <button type="button" className="btn small" disabled={notOffered} onClick={() => setChanging(true)}>
            {c.provider === "anthropic_api" || c.provider === "openai" ? "Change key" : c.provider === "openai_compatible" ? "Change base URL or key" : "Change endpoint or key"}
          </button>
          {(!single || notOffered) && (
            <button type="button" className="btn small danger-text" onClick={() => setRemoving(true)}>
              Remove connection…
            </button>
          )}
        </div>
      )}
      <Confirm
        open={removing}
        title={`Remove ${name}?`}
        confirmLabel="Remove connection"
        danger
        busy={remove.isPending}
        onConfirm={() => remove.mutate()}
        onClose={() => setRemoving(false)}
      >
        <p>
          Its key is deleted from this server and its {c.models.length === 1 ? "1 model is" : `${c.models.length} models are`}{" "}
          removed. Grades it gave stay.
        </p>
        {holdsHarder && <p>The rule for harder questions turns off.</p>}
        {c.is_default && others.length > 0 && (
          <label className="field">
            It has your default model. New default model
            <select value={newDefault} onChange={(e) => setNewDefault(e.target.value)}>
              {others.map(({ m, o }) => (
                <option key={m.id} value={m.id}>
                  {m.model} · {shortName(o, conns)}
                </option>
              ))}
            </select>
          </label>
        )}
        {remove.error && <ErrorNote error={remove.error} />}
      </Confirm>
    </div>
  );
  if (single) {
    return (
      <div className="stack" style={{ gap: 8 }}>
        <div className="settings-row">{summary}</div>
        {body}
      </div>
    );
  }
  return (
    <details className={working ? "grading-conn" : "grading-conn bad"} open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>
        {summary}
        <span className="tiny muted grading-conn-count">{c.models.length === 1 ? "1 model" : `${c.models.length} models`}</span>
      </summary>
      {body}
    </details>
  );
}

/**
 * Shared by all connections (2026-11-29): the default model, and optionally another model, of any connection, for the
 * harder questions (Analyze, Evaluate). One monthly limit for all.
 */
function SharedModels({ g, conns }: { g: GradingSettings; conns: GradingConnection[] }) {
  const qc = useQueryClient();
  const several = conns.length > 1;
  const all = conns.flatMap((c) => c.models.map((m) => ({ m, c })));
  const labelOf = ({ m, c }: { m: GradingModel; c: GradingConnection }) => (several ? `${m.model} · ${shortName(c, conns)}` : m.model);
  const harder = useMutation({
    mutationFn: (id: string | null) =>
      request<GradingSettings>("/settings/grading/options", { method: "PUT", json: { harder_model_id: id } }),
    onSuccess: (view) => qc.setQueryData(keys.grading, view),
  });
  const makeDefault = useMutation({
    mutationFn: (id: string) => request<GradingSettings>(`/settings/grading/models/${id}`, { method: "PATCH", json: { make_default: true } }),
    onSuccess: (view) => qc.setQueryData(keys.grading, view),
  });
  const current = all.find(({ m }) => m.is_default);
  const others = all.filter(({ m }) => !m.is_default);
  const firstOther = others[0];
  return (
    <div className="stack" style={{ gap: 6 }}>
      {several && current && (
        <label className="check-row small grading-default">
          <span>Default model</span>
          <select
            aria-label="Default model"
            value={current.m.id}
            disabled={makeDefault.isPending}
            onChange={(e) => makeDefault.mutate(e.target.value)}
          >
            {all.map((x) => (
              <option key={x.m.id} value={x.m.id}>
                {labelOf(x)}
              </option>
            ))}
          </select>
        </label>
      )}
      {firstOther && (
        <label className="check-row small">
          <input
            type="checkbox"
            checked={!!g.harder_model_id}
            disabled={harder.isPending}
            onChange={(e) => harder.mutate(e.target.checked ? firstOther.m.id : null)}
          />
          <span>
            Grade harder questions (Analyze, Evaluate) with{" "}
            {others.length > 1 ? (
              <select
                aria-label="Model for harder questions"
                value={g.harder_model_id ?? firstOther.m.id}
                disabled={harder.isPending}
                onChange={(e) => harder.mutate(e.target.value)}
              >
                {others.map((x) => (
                  <option key={x.m.id} value={x.m.id}>
                    {labelOf(x)}
                  </option>
                ))}
              </select>
            ) : (
              <strong>{labelOf(firstOther)}</strong>
            )}
          </span>
        </label>
      )}
      {(harder.error || makeDefault.error) && <ErrorNote error={harder.error ?? makeDefault.error} />}
    </div>
  );
}

function ModelEdit({ m, lastOne, onDone }: { m: GradingModel; lastOne: boolean; onDone: () => void }) {
  const qc = useQueryClient();
  const [priceIn, setPriceIn] = useState(String(m.price_in_per_mtok));
  const [priceOut, setPriceOut] = useState(String(m.price_out_per_mtok));
  const [effort, setEffort] = useState<GradingEffort | null>(m.effort ?? null);
  const done = (view: GradingSettings) => {
    qc.setQueryData(keys.grading, view);
    onDone();
  };
  const save = useMutation({
    mutationFn: (makeDefault: boolean) =>
      request<GradingSettings>(`/settings/grading/models/${m.id}`, {
        method: "PATCH",
        json: {
          price_in_per_mtok: Number(priceIn),
          price_out_per_mtok: Number(priceOut),
          make_default: makeDefault,
          ...(effort ? { effort } : {}),
        },
      }),
    onSuccess: done,
  });
  const remove = useMutation({
    mutationFn: () => request<GradingSettings>(`/settings/grading/models/${m.id}/remove`, { method: "POST" }),
    onSuccess: done,
  });
  const valid = priceIn !== "" && priceOut !== "" && Number(priceIn) >= 0 && Number(priceOut) >= 0;
  const removable = !m.is_default && !lastOne;
  return (
    <form
      className="stack grading-model-edit"
      aria-label={`Edit ${m.model}`}
      style={{ gap: 8 }}
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate(false);
      }}
    >
      <strong className="grading-model-name">{m.model}</strong>
      <fieldset className="field grading-prices">
        <legend>Price per 1M tokens (USD)</legend>
        <span className="row" style={{ gap: 8 }}>
          <input aria-label="Input price per million tokens" type="number" min={0} step={0.01} inputMode="decimal" value={priceIn} onChange={(e) => setPriceIn(e.target.value)} placeholder="in" />
          <input aria-label="Output price per million tokens" type="number" min={0} step={0.01} inputMode="decimal" value={priceOut} onChange={(e) => setPriceOut(e.target.value)} placeholder="out" />
        </span>
      </fieldset>
      {effort && (
        <div className="field">
          <span id={`effort-${m.id}`}>Thinking</span>
          <div className="seg" role="group" aria-labelledby={`effort-${m.id}`}>
            {(Object.keys(EFFORT_LABELS) as GradingEffort[]).map((e) => (
              <button key={e} type="button" aria-pressed={effort === e} onClick={() => setEffort(e)}>
                {EFFORT_LABELS[e]}
              </button>
            ))}
          </div>
          <span className="hint">More thinking: more careful feedback, more output tokens.</span>
        </div>
      )}
      {(save.error || remove.error) && <ErrorNote error={save.error ?? remove.error} />}
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <button type="submit" className="btn small primary" disabled={!valid || save.isPending}>
          Save
        </button>
        {!m.is_default && (
          <button type="button" className="btn small" disabled={!valid || save.isPending} onClick={() => save.mutate(true)}>
            Make default
          </button>
        )}
        {removable && (
          <button type="button" className="btn small danger-text" disabled={remove.isPending} onClick={() => remove.mutate()}>
            Remove
          </button>
        )}
        <button type="button" className="btn small" onClick={onDone}>
          Cancel
        </button>
      </div>
      {removable && <span className="tiny muted">Grades given with this model stay when you remove it.</span>}
      {!m.is_default && lastOne && <span className="tiny muted">The connection&apos;s only model: remove the connection instead.</span>}
    </form>
  );
}

function AddModel({ connection, onDone }: { connection: GradingConnection; onDone: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [priceIn, setPriceIn] = useState("");
  const [priceOut, setPriceOut] = useState("");
  const [showPrices, setShowPrices] = useState(false);
  const add = useMutation({
    mutationFn: () =>
      request<GradingSettings>("/settings/grading/models", {
        method: "POST",
        json: {
          model: name.trim(),
          connection_id: connection.id || undefined,
          price_in_per_mtok: showPrices && priceIn !== "" ? Number(priceIn) : undefined,
          price_out_per_mtok: showPrices && priceOut !== "" ? Number(priceOut) : undefined,
        },
      }),
    onSuccess: (view) => {
      qc.setQueryData(keys.grading, view);
      onDone();
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === "grading_price_missing") setShowPrices(true);
    },
  });
  return (
    <form
      className="stack grading-model-add"
      aria-label="Add a model"
      style={{ gap: 8 }}
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      <div className="grading-two">
        <label className="field">
          Deployment name or model
          <input type="text" autoComplete="off" spellCheck={false} value={name} onChange={(e) => setName(e.target.value)} />
          <span className="hint">
            {connection.provider === "anthropic_api" ? "With the same key." : "Through the same endpoint and key."} Tested with one
            tiny request first.
          </span>
        </label>
        {showPrices ? (
          <fieldset className="field grading-prices">
            <legend>Price per 1M tokens (USD)</legend>
            <span className="row" style={{ gap: 8 }}>
              <input aria-label="Input price per million tokens" type="number" min={0} step={0.01} inputMode="decimal" value={priceIn} onChange={(e) => setPriceIn(e.target.value)} placeholder="in" />
              <input aria-label="Output price per million tokens" type="number" min={0} step={0.01} inputMode="decimal" value={priceOut} onChange={(e) => setPriceOut(e.target.value)} placeholder="out" />
            </span>
            <span className="hint">From your provider&apos;s price page.</span>
          </fieldset>
        ) : (
          <p className="small muted grading-price-note">
            The price is filled in from the model&apos;s list price after the test.{" "}
            <button type="button" className="linklike" onClick={() => setShowPrices(true)}>
              Enter it yourself
            </button>
          </p>
        )}
      </div>
      {add.error instanceof ApiError && add.error.code === "grading_price_missing" ? (
        <p className="notice warn small" role="status" style={{ margin: 0 }}>
          {add.error.message}
        </p>
      ) : (
        add.error && <ErrorNote error={add.error} />
      )}
      <div className="row" style={{ gap: 8 }}>
        <button type="submit" className="btn small primary" disabled={!name.trim() || add.isPending}>
          {add.isPending ? "Testing…" : "Test and add"}
        </button>
        <button type="button" className="btn small" onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}
