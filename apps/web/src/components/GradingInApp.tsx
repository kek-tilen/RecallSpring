import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, request } from "../api";
import { dateTime } from "../format";
import { aboutCost, PROVIDER_LABELS, usd } from "../grading";
import { keys, useGrading } from "../queries";
import type { GradingMode, GradingProvider, GradingSettings } from "../types";
import { Async, Confirm, ErrorNote } from "./ui";

/**
 * Settings › Assistants › Grading in the app (mockup approved 2026-11-29): answers saved in RecallSpring are graded
 * with the learner's own key, also on the phone. The key is tested before it is kept and never shown again; a monthly
 * limit in USD is required; nothing switches to another model or provider.
 */
export function GradingInApp() {
  const q = useGrading();
  return (
    <div className="settings-block grading-in-app" id="grading">
      <h3 className="settings-row-title grading-title">Grading in the app</h3>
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
          Answers you save in RecallSpring (Review now, simulations, quizzes) can be graded right away with your own AI key, also
          on your phone. Your assistants keep grading what you answer in a conversation with them.
        </p>
        <div>
          <button type="button" className="btn small" onClick={() => setEditing(true)}>
            Set up grading with your key
          </button>
        </div>
      </div>
    );
  }
  if (editing || !g.configured) return <SetupForm g={g} onDone={() => setEditing(false)} />;
  return <Working g={g} onChange={() => setEditing(true)} />;
}

const MODE_LABELS: Record<GradingMode, string> = {
  right_away: "Grade them right away with my key",
  when_asked: "Grade them with my key when I ask",
  assistant: "Leave them for my assistant",
};

function SetupForm({ g, onDone }: { g: GradingSettings; onDone: () => void }) {
  const qc = useQueryClient();
  const [provider, setProvider] = useState<GradingProvider>(g.provider ?? "azure_openai");
  const [baseUrl, setBaseUrl] = useState(g.configured && g.base_url ? displayUrl(g.provider, g.base_url) : "");
  const [model, setModel] = useState(g.model ?? "");
  const [key, setKey] = useState("");
  const [limit, setLimit] = useState(String(g.monthly_limit_usd ?? 5));
  const [priceIn, setPriceIn] = useState(g.configured ? String(g.price_in_per_mtok ?? "") : "");
  const [priceOut, setPriceOut] = useState(g.configured ? String(g.price_out_per_mtok ?? "") : "");
  const [showPrices, setShowPrices] = useState(g.configured);
  const azure = provider === "azure_openai";
  const save = useMutation({
    mutationFn: () =>
      request<GradingSettings>("/settings/grading", {
        method: "PUT",
        json: {
          provider,
          base_url: baseUrl.trim(),
          model: model.trim(),
          api_key: key.trim() || undefined,
          monthly_limit_usd: Number(limit),
          price_in_per_mtok: showPrices && priceIn !== "" ? Number(priceIn) : undefined,
          price_out_per_mtok: showPrices && priceOut !== "" ? Number(priceOut) : undefined,
        },
      }),
    onSuccess: (view) => {
      qc.setQueryData(keys.grading, view);
      setKey("");
      onDone();
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === "grading_price_missing") setShowPrices(true);
    },
  });
  const keyNeeded = !g.has_key || provider !== g.provider;
  const ready = baseUrl.trim() && model.trim() && Number(limit) > 0 && (!keyNeeded || key.trim() || !azure);
  const label = PROVIDER_LABELS[provider];
  return (
    <form
      className="stack grading-form"
      aria-label="Set up grading with your key"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <div className="seg" role="group" aria-label="Provider">
        {(["azure_openai", "openai_compatible"] as const).map((p) => (
          <button key={p} type="button" aria-pressed={provider === p} onClick={() => setProvider(p)}>
            {p === "azure_openai" ? "Azure OpenAI" : "Other (OpenAI-compatible)"}
          </button>
        ))}
      </div>
      <div className="grading-two">
        <label className="field">
          {azure ? "Endpoint" : "Base URL"}
          <input
            type="url"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            placeholder={azure ? "https://my-resource.openai.azure.com" : "https://api.example.com/v1"}
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
          />
        </label>
        <label className="field">
          {azure ? "Deployment name" : "Model"}
          <input autoComplete="off" spellCheck={false} value={model} onChange={(e) => setModel(e.target.value)} />
        </label>
      </div>
      <label className="field">
        API key
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          placeholder={g.has_key && !keyNeeded ? `Keep the saved key (…${g.key_hint ?? ""})` : ""}
          value={key}
          onChange={(e) => setKey(e.target.value)}
        />
        <span className="hint">Stored encrypted on your RecallSpring server. It is never shown again, not even to you.</span>
      </label>
      <div className="grading-two">
        <label className="field">
          Monthly limit (USD)
          <input type="number" min={0.5} max={1000} step={0.5} inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} />
          <span className="hint">Grading stops at the limit. Set a budget{azure ? " in Azure" : " with your provider"} as well.</span>
        </label>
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
      <p className="notice small" style={{ margin: 0 }}>
        Sent to {label} with each answer: the question, your answer and the excerpts from your material it is based on. Nothing
        else.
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

/** The Azure endpoint as the learner typed it, without the /openai/v1 RecallSpring adds. */
function displayUrl(provider: GradingProvider | undefined, url: string): string {
  return provider === "azure_openai" ? url.replace(/\/openai\/v1$/, "") : url;
}

function Working({ g, onChange }: { g: GradingSettings; onChange: () => void }) {
  const qc = useQueryClient();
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
  const working = g.state === "working" && g.has_key;
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="settings-row">
        <span>
          <span>
            {g.provider_label} · {g.model}
            {g.reported_model && g.reported_model !== g.model ? <span className="muted"> ({g.reported_model})</span> : null}
          </span>
          <span className="small muted">
            {g.has_key ? `Key ending …${g.key_hint ?? ""}` : "The key could not be read on this server: add it again"}
            {g.tested_at ? ` · tested ${dateTime(g.tested_at)}` : ""}
          </span>
        </span>
        <span className={working ? "chip good" : "chip bad"}>{working ? "Working" : "Not working"}</span>
      </div>
      {!working && g.reason && <p className="notice warn small" style={{ margin: 0 }}>{g.reason}</p>}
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
              ? `${aboutCost(g.per_answer_usd).replace(/^./, (c) => c.toUpperCase())} an answer.`
              : null}
          {!g.limit_reached && g.near_limit ? " Most of this month's limit is used." : ""}
        </p>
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
        <button type="button" className="btn small" onClick={onChange}>
          Change key or model
        </button>
        <button type="button" className="btn small" aria-expanded={limitOpen} onClick={() => setLimitOpen(!limitOpen)}>
          Change limit
        </button>
        <button type="button" className="btn small danger-text" onClick={() => setRemoving(true)}>
          Remove key…
        </button>
      </div>
      <Confirm
        open={removing}
        title="Remove your key?"
        confirmLabel="Remove key"
        danger
        busy={remove.isPending}
        onConfirm={() => remove.mutate()}
        onClose={() => setRemoving(false)}
      >
        <p>
          The key is deleted from this server and answers you save wait for your assistant again. Grades already given stay.
        </p>
        {remove.error && <ErrorNote error={remove.error} />}
      </Confirm>
    </div>
  );
}
