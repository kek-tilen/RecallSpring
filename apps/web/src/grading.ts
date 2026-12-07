/**
 * Grading in the app with the learner's own key (2026-11-29): the words for each state, the quiet price line, and
 * whether an answer is being graded right now.
 */
import type { GradingConnection, GradingEffort, GradingModel, GradingSettings, ReviewRunAnswer } from "./types";

/** What the learner reads when grading could not run; the answer is always saved and waits. */
export const GRADING_REASONS: Record<string, string> = {
  grading_limit_reached: "Monthly limit reached. Your answer is saved and waits for a grade.",
  ai_key_rejected: "The provider did not accept your key. Your answer is saved and waits.",
  ai_provider_quota: "Your account at the provider has no credit left. Your answer is saved and waits.",
  ai_model_not_found: "The provider does not know this model or deployment. Your answer is saved and waits.",
  ai_unsupported: "This model refused RecallSpring's grading request. Your answer is saved and waits.",
  ai_busy: "The provider is busy. Your answer is saved; grade it again later.",
  ai_unavailable: "The provider could not be reached. Your answer is saved; grade it again later.",
  ai_timeout: "The provider took too long. Your answer is saved; grade it again later.",
  ai_invalid_output: "The feedback could not be read. Your answer is saved; grade it again.",
  ai_declined: "Claude declined to grade this answer. Your answer is saved; grade it again or with another model.",
  photos_need_assistant: "Answers with photos are graded by your assistant for now.",
  ai_not_offered: "This server does not offer your model's provider. Your answer is saved; choose another model.",
};

export const PROVIDER_LABELS: Record<string, string> = {
  azure_openai: "Azure OpenAI",
  openai: "OpenAI",
  openai_compatible: "OpenAI-compatible",
  anthropic_api: "Claude (Anthropic)",
  foundry_anthropic: "Claude in Microsoft Foundry",
};

/** Claude through Anthropic or Microsoft Foundry (2026-11-29): thinking per model, no endpoint for Anthropic. */
export function isClaude(provider: string | null | undefined): boolean {
  return provider === "anthropic_api" || provider === "foundry_anthropic";
}

export const EFFORT_LABELS: Record<GradingEffort, string> = { low: "Low", medium: "Medium", high: "High" };

/** "less than a cent", "about 2 cents", "about $0.20": small on purpose (2026-11-29). */
export function aboutCost(usd: number): string {
  if (usd < 0.005) return "less than a cent";
  const cents = Math.round(usd * 100);
  if (cents < 100) return `about ${cents} ${cents === 1 ? "cent" : "cents"}`;
  return `about $${usd.toFixed(2)}`;
}

export function usd(value: number): string {
  return `$${value.toFixed(2)}`;
}

/** "my-resource" from https://my-resource.openai.azure.com/openai/v1; the host for other services. */
export function resourceName(url: string | undefined): string {
  if (!url) return "";
  try {
    const host = new URL(url).hostname;
    return host.endsWith(".azure.com") ? (host.split(".")[0] ?? host) : host;
  } catch {
    return url;
  }
}

/**
 * The learner's connections (2026-11-29). A server from before several connections sends only the one connection's
 * fields at the top level: it becomes the only card.
 */
export function connectionsOf(g: GradingSettings | undefined): GradingConnection[] {
  if (!g?.configured) return [];
  if (g.connections) return g.connections;
  return [
    {
      id: "",
      provider: g.provider ?? "azure_openai",
      provider_label: g.provider_label ?? PROVIDER_LABELS[g.provider ?? ""] ?? "",
      base_url: g.base_url ?? "",
      key_hint: g.key_hint ?? null,
      has_key: !!g.has_key,
      state: g.state ?? "working",
      last_error: g.last_error ?? null,
      reason: g.reason ?? null,
      tested_at: g.tested_at ?? null,
      month_spent_usd: g.month_spent_usd ?? 0,
      is_default: true,
      models: g.models ?? [],
    },
  ];
}

/** "Azure OpenAI · my-res", "Claude (Anthropic)" (one address, so none after the name). */
export function connectionName(c: Pick<GradingConnection, "provider" | "provider_label" | "base_url">): string {
  return c.provider === "anthropic_api" || c.provider === "openai" ? c.provider_label : `${c.provider_label} · ${resourceName(c.base_url)}`;
}

/** The connection a model is called through. */
export function connectionOf(g: GradingSettings | undefined, m: GradingModel): GradingConnection | undefined {
  const all = connectionsOf(g);
  return all.find((c) => c.id === m.connection_id) ?? all.find((c) => c.models.some((x) => x.id === m.id));
}

/** The key can grade an answer the learner points at (Grade again, Grade with my key): mode does not matter. */
export function keyReady(g: GradingSettings | undefined): boolean {
  return !!g?.configured && !g.limit_reached && connectionsOf(g).some((c) => c.has_key && c.models.length > 0);
}

/** The learner's key can grade now: set up, the key is there, and the month's limit is not reached. */
export function canGrade(g: GradingSettings | undefined): boolean {
  return !!g?.configured && !!g.has_key && g.mode !== "assistant" && !g.limit_reached;
}

/** Answers saved now are graded at once with the learner's key. */
export function gradesRightAway(g: GradingSettings | undefined): boolean {
  return !!g?.configured && !!g.has_key && g.mode === "right_away" && g.state !== "not_working" && !g.limit_reached;
}

/** This answer is being graded (or is about to be, right after saving). */
export function beingGraded(a: ReviewRunAnswer | null | undefined, g: GradingSettings | undefined): boolean {
  if (!a || a.kind !== "answer" || a.grade !== null) return false;
  if (a.status === "evaluating") return true;
  return a.status === "saved_awaiting_evaluation" && gradesRightAway(g) && !a.evaluation_error && a.photos.length === 0;
}

/** "Feedback from Azure OpenAI · gpt-5-mini" for a grade given with the learner's key; null for others. */
export function feedbackFrom(a: { provider?: string | null; model?: string | null; evaluator_kind?: string | null }): string | null {
  if (a.evaluator_kind !== "ai" || !a.provider || !PROVIDER_LABELS[a.provider]) return null;
  const name = isClaude(a.provider) ? "Claude" : PROVIDER_LABELS[a.provider];
  return `Feedback from ${name}${a.model ? ` · ${a.model}` : ""}`;
}

/*
 * Graded just now (2026-11-29): the answers "Grade them with my key" graded, shown until Done or the next day, and
 * the grades not opened yet ("New" in Results › Answers). Both live in this browser only.
 */
const JUST = "rs.justGraded";
const SEEN = "rs.gradesSeen";

function today(): string {
  const d = new Date();
  return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
}

function read<T>(key: string): T | null {
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

function write(key: string, value: unknown): void {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* private mode: the card simply does not stay */
  }
}

export function justGraded(): string[] {
  const v = read<{ day: string; ids: string[] }>(JUST);
  return v && v.day === today() ? v.ids : [];
}

export function addJustGraded(ids: string[]): void {
  if (ids.length === 0) return;
  write(JUST, { day: today(), ids: [...new Set([...ids, ...justGraded()])].slice(0, 50) });
}

export function clearJustGraded(): void {
  write(JUST, null);
}

interface Seen {
  since: string;
  ids: string[];
}

/** Grades given after this browser first looked, and not opened since, are "New". */
function seen(): Seen {
  const v = read<Seen>(SEEN);
  if (v) return v;
  const fresh = { since: new Date().toISOString(), ids: [] };
  write(SEEN, fresh);
  return fresh;
}

export function isNewGrade(attemptId: string, gradedAt: string | null | undefined): boolean {
  if (!gradedAt) return false;
  const s = seen();
  return Date.parse(gradedAt) > Date.parse(s.since) && !s.ids.includes(attemptId);
}

export function markGradeSeen(attemptId: string): void {
  const s = seen();
  if (!s.ids.includes(attemptId)) write(SEEN, { since: s.since, ids: [attemptId, ...s.ids].slice(0, 300) });
}
