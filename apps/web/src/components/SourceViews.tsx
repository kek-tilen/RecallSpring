import { useQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { useSearchParams } from "react-router";
import { API, get } from "../api";
import { plural } from "../format";
import type { Section, Source } from "../types";
import { useArrowSteps } from "./OneSwitch";
import { PhotoViewer } from "./PhotoViewer";
import { Card } from "./ui";

/*
 * A file's two views (docs/06 → Original view, 2026-11-30): Pages, the pages or slides as they look (drawn by the
 * server: PDFium for PDF, LibreOffice first for Word, PowerPoint and OpenDocument), and Text, what was extracted.
 * Pages is open first when the file has pages; the last choice is remembered in this browser. "?page=12" and
 * "?section=<id>" (citations, search hits) open the file there.
 */

export interface PagesInfo {
  state: "ready" | "preparing" | "unavailable" | "failed" | "none";
  label: "page" | "slide";
  count: number | null;
  reason: string | null;
  version: string;
}

export type SourceView = "pages" | "text";
const VIEW_KEY = "rs-source-view";
export const TEXT_WINDOW = 25;
const HIGHLIGHT_MS = 2600;

export function readView(): SourceView | null {
  try {
    const v = localStorage.getItem(VIEW_KEY);
    return v === "pages" || v === "text" ? v : null;
  } catch {
    return null;
  }
}

function saveView(v: SourceView): void {
  try {
    localStorage.setItem(VIEW_KEY, v);
  } catch {
    /* storage unavailable: the choice lasts for this page only */
  }
}

/** A file waiting its turn (ADR-016 §7): only the learner's own files ahead are counted, never others'. */
export function waitingText(ahead: number | null | undefined): string {
  const before =
    ahead && ahead > 0 ? ` ${ahead === 1 ? "1 of your files is" : `${ahead} of your files are`} read before it.` : "";
  return `Waiting its turn.${before} Each learner's files are read one at a time, taking turns with others on this server. You can study meanwhile; this page updates by itself.`;
}

export function pageUrl(sourceId: string, page: number, size: "screen" | "large", version: string): string {
  return `${API}/sources/${sourceId}/pages/${page}?size=${size}&v=${version}`;
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** Where to open: a page (Pages, or the text from that page on) or a cited section. */
interface Jump {
  page?: number;
  section?: string;
  banner?: boolean; // came from a link: say so, with "Show from the start"
  n: number; // a new jump each time, even to the same place
}

export function SourceViews({ s }: { s: Source }) {
  const [params, setParams] = useSearchParams();
  const pageParam = Number(params.get("page")) || null;
  const sectionParam = params.get("section");
  const info = useQuery({
    queryKey: ["source-pages", s.id],
    queryFn: () => get<PagesInfo>(`/sources/${s.id}/pages`),
    refetchInterval: (q) => (q.state.data?.state === "preparing" ? 3000 : false),
  });
  const cited = useQuery({
    queryKey: ["section", sectionParam],
    queryFn: () => get<Section>(`/sections/${sectionParam}`),
    enabled: !!sectionParam,
    retry: false,
  });
  const pagesInfo = info.data;
  const hasPages = !!pagesInfo && pagesInfo.state !== "none";
  const ready = pagesInfo?.state === "ready" && !!pagesInfo.count;
  const [chosen, setChosen] = useState<SourceView | null>(readView);
  const [forced, setForced] = useState<SourceView | null>(null);
  const [pagesJump, setPagesJump] = useState<Jump | null>(null);
  const [textJump, setTextJump] = useState<Jump | null>(null);
  const handled = useRef<string | null>(null);

  // A link to a page or a section: once per link, when it is known whether the file has pages.
  useEffect(() => {
    const key = sectionParam ? `s:${sectionParam}` : pageParam ? `p:${pageParam}` : null;
    if (!key || handled.current === key || !pagesInfo) return;
    if (sectionParam && cited.isPending) return;
    handled.current = key;
    const page = sectionParam ? (cited.data?.page ?? null) : pageParam;
    if (ready && page) {
      setForced("pages");
      setPagesJump({ page, banner: true, n: Date.now() });
    } else {
      setForced("text");
      setTextJump({ page: page ?? undefined, section: sectionParam ?? undefined, banner: true, n: Date.now() });
    }
  }, [sectionParam, pageParam, pagesInfo, ready, cited.isPending, cited.data]);

  const sections = useTextWindow(s, textJump);
  const total = sections.data?.total;

  if (!pagesInfo && info.isPending) {
    return (
      <Card>
        <p className="muted small">Loading…</p>
      </Card>
    );
  }
  if (!hasPages) return <TextCard s={s} sections={sections} />;

  const pagesUsable = pagesInfo.state === "ready" || pagesInfo.state === "preparing";
  const preferred = forced ?? chosen ?? "pages";
  const view: SourceView = pagesUsable ? preferred : "text";
  const label = pagesInfo.label;
  const pick = (v: SourceView) => {
    setForced(null);
    setChosen(v);
    saveView(v);
  };
  const fromStart = () => {
    params.delete("page");
    params.delete("section");
    setParams(params, { replace: true });
    if (view === "pages") setPagesJump({ page: 1, n: Date.now() });
    else setTextJump(null);
  };
  const showPage = (page: number) => {
    setForced("pages");
    setPagesJump({ page, n: Date.now() });
  };
  const showText = (page: number) => {
    setForced("text");
    setTextJump({ page, n: Date.now() });
  };

  return (
    <section className="card source-views">
      <div className="tabs source-tabs" role="tablist" aria-label="Show this file as">
        <button
          type="button"
          role="tab"
          aria-selected={view === "pages"}
          aria-disabled={!pagesUsable}
          title={pagesUsable ? undefined : `The ${label}s cannot be shown here; the text is all here`}
          className={pagesUsable ? undefined : "is-off"}
          onClick={() => pagesUsable && pick("pages")}
        >
          Pages
          {ready && <span className="n">{plural(pagesInfo.count!, label)}</span>}
        </button>
        <button type="button" role="tab" aria-selected={view === "text"} onClick={() => pick("text")}>
          Text
          {total !== undefined && <span className="n">{plural(total, "section")}</span>}
        </button>
      </div>
      {view === "pages" ? (
        ready ? (
          <PagesView
            sourceId={s.id}
            filename={s.filename}
            info={pagesInfo}
            jump={pagesJump}
            onFromStart={fromStart}
            onTextOf={s.kind === "docx" || s.kind === "odt" ? undefined : showText}
          />
        ) : (
          <Preparing label={label} />
        )
      ) : (
        <>
          {pagesInfo.state === "unavailable" && <NoRenderer />}
          {pagesInfo.state === "failed" && (
            <div className="notice warn small">These {label}s could not be drawn. The text is all here.</div>
          )}
          <TextBody
            s={s}
            sections={sections}
            onFromStart={fromStart}
            onSeePage={ready ? showPage : undefined}
            label={label}
          />
        </>
      )}
    </section>
  );
}

function Preparing({ label }: { label: "page" | "slide" }) {
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="notice small" role="status">
        <b>Preparing the {label}s…</b> The first time, the file is turned into {label}s on the server; this takes a few
        seconds and happens once.
      </div>
      <div className={`src-page-skeleton is-${label}`}>{cap(label)} 1</div>
    </div>
  );
}

function NoRenderer() {
  return (
    <div className="notice warn small stack" style={{ gap: 6 }}>
      <p style={{ margin: 0 }}>
        <b>Pages of Word and PowerPoint files are not shown on this server.</b> They need LibreOffice where RecallSpring
        runs; this install is without it. The text is all here, and <b>Download original</b> opens the file in Word,
        PowerPoint or another app.
      </p>
      <p className="tiny" style={{ margin: 0 }}>
        Whoever runs RecallSpring can install the full version (<code>--full</code>, about 1 GB).
      </p>
    </div>
  );
}

// ------------------------------------------------------------------ Pages

function PagesView({ sourceId, filename, info, jump, onFromStart, onTextOf }: {
  sourceId: string;
  filename: string;
  info: PagesInfo;
  jump: Jump | null;
  onFromStart: () => void;
  onTextOf?: (page: number) => void;
}) {
  const count = info.count ?? 0;
  const label = info.label;
  const Label = cap(label);
  const list = useRef<HTMLOListElement>(null);
  const [current, setCurrent] = useState(jump?.page ? Math.min(jump.page, count) : 1);
  const [typed, setTyped] = useState<string | null>(null);
  const [big, setBig] = useState<number | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  const [banner, setBanner] = useState<number | null>(null);
  const [ratio, setRatio] = useState(label === "slide" ? "16 / 9" : "1 / 1.414");

  const clamp = (n: number) => Math.min(count, Math.max(1, Math.round(n)));
  // After a jump, pages above the target load and change height; stay on the target until the learner scrolls.
  const pinned = useRef<{ page: number; until: number } | null>(null);
  const sticky = useRef<HTMLDivElement>(null);
  // Scroll so the page starts just under the page bar (which sticks below the phone's top bar).
  const bringUp = (page: number, smooth: boolean) => {
    const el = list.current?.querySelector<HTMLElement>(`[data-page="${page}"]`);
    if (!el) return;
    const bar = sticky.current;
    const below = bar ? (parseFloat(getComputedStyle(bar).top) || 0) + bar.offsetHeight + 8 : 0;
    const top = el.getBoundingClientRect().top + window.scrollY - below;
    if (typeof window.scrollTo === "function") window.scrollTo({ top, behavior: smooth ? "smooth" : "auto" });
  };
  const scrollTo = (n: number, smooth = true) => {
    const page = clamp(n);
    bringUp(page, smooth);
    setCurrent(page);
  };

  useLayoutEffect(() => {
    if (!jump?.page) return;
    const page = clamp(jump.page);
    setBanner(jump.banner ? page : null);
    setCurrent(page);
    pinned.current = { page, until: Date.now() + 4000 };
    requestAnimationFrame(() => bringUp(page, false)); // once the banner is in the page bar
    if (page === 1 && !jump.banner) return;
    setTarget(page);
    const t = window.setTimeout(() => setTarget(null), HIGHLIGHT_MS);
    return () => window.clearTimeout(t);
  }, [jump?.n]);

  // The page bar follows the page in the upper part of the screen.
  useEffect(() => {
    const root = list.current;
    if (!root || typeof IntersectionObserver === "undefined") return;
    const seen = new IntersectionObserver(
      (entries) => {
        for (const e of entries) if (e.isIntersecting) setCurrent(Number((e.target as HTMLElement).dataset.page));
      },
      { rootMargin: "-25% 0px -65% 0px" },
    );
    root.querySelectorAll("[data-page]").forEach((el) => seen.observe(el));
    return () => seen.disconnect();
  }, [count]);

  useEffect(() => {
    const release = () => (pinned.current = null);
    const opts = { passive: true } as const;
    window.addEventListener("wheel", release, opts);
    window.addEventListener("touchstart", release, opts);
    window.addEventListener("keydown", release);
    return () => {
      window.removeEventListener("wheel", release);
      window.removeEventListener("touchstart", release);
      window.removeEventListener("keydown", release);
    };
  }, []);
  const settle = () => {
    const pin = pinned.current;
    if (pin && Date.now() < pin.until) bringUp(pin.page, false);
  };

  useArrowSteps(big === null, (d) => scrollTo(current + d));

  function go(e: FormEvent) {
    e.preventDefault();
    const n = Number(typed);
    if (Number.isFinite(n) && n >= 1) scrollTo(n);
    setTyped(null);
  }

  const photos = Array.from({ length: count }, (_, i) => ({ src: pageUrl(sourceId, i + 1, "large", info.version), name: filename }));

  return (
    <div className="src-pages">
      <div className="src-sticky" ref={sticky}>
        {banner !== null && (
          <div className="src-banner small">
            <span>
              Opened at <b>{label} {banner}</b>.
            </span>
            <button type="button" className="link-button" onClick={() => { setBanner(null); onFromStart(); }}>
              Show from the start
            </button>
          </div>
        )}
        <form className="src-pagebar" onSubmit={go} aria-label={`${Label}s`}>
          <button type="button" className="btn small" disabled={current <= 1} onClick={() => scrollTo(current - 1)} aria-label={`Previous ${label}`}>
            ‹<span className="word"> Previous</span>
          </button>
          <label className="src-jump">
            {Label}{" "}
            <input
              type="text"
              inputMode="numeric"
              aria-label={`Go to ${label}`}
              value={typed ?? String(current)}
              onFocus={(e) => e.currentTarget.select()}
              onChange={(e) => setTyped(e.target.value.replace(/\D/g, "").slice(0, 6))}
              onBlur={() => setTyped(null)}
            />{" "}
            of {count}
          </label>
          <button type="button" className="btn small" disabled={current >= count} onClick={() => scrollTo(current + 1)} aria-label={`Next ${label}`}>
            <span className="word">Next </span>›
          </button>
        </form>
      </div>
      <ol className="src-page-list" ref={list}>
        {photos.map((_, i) => {
          const n = i + 1;
          return (
            <li key={n} className={`src-page${target === n ? " is-target" : ""}`} data-page={n}>
              <div className="src-page-label tiny muted">
                <span>
                  {Label} {n}
                </span>
                {onTextOf && (
                  <button type="button" className="link-button tiny" onClick={() => onTextOf(n)}>
                    Text of this {label}
                  </button>
                )}
              </div>
              <PageImage
                src={pageUrl(sourceId, n, "screen", info.version)}
                name={`${Label} ${n}`}
                label={label}
                ratio={ratio}
                onRatio={n === 1 ? setRatio : undefined}
                onLoaded={settle}
                onOpen={() => setBig(i)}
              />
            </li>
          );
        })}
      </ol>
      {big !== null && (
        <PhotoViewer
          photos={photos}
          index={big}
          noun={Label}
          onIndex={setBig}
          onClose={() => {
            const last = big + 1;
            setBig(null);
            requestAnimationFrame(() => scrollTo(last, false));
          }}
        />
      )}
    </div>
  );
}

function PageImage({ src, name, label, ratio, onRatio, onLoaded, onOpen }: {
  src: string;
  name: string;
  label: string;
  ratio: string;
  onRatio?: (r: string) => void;
  onLoaded: () => void;
  onOpen: () => void;
}) {
  const [own, setOwn] = useState<string | null>(null);
  const [state, setState] = useState<"loading" | "loaded" | "broken">("loading");
  return (
    <button
      type="button"
      className={`src-page-open is-${state}`}
      style={{ aspectRatio: own ?? ratio }}
      aria-label={`Open ${name} large`}
      onClick={onOpen}
      disabled={state === "broken"}
    >
      {state !== "loaded" && (
        <span className="src-page-wait tiny muted">
          {state === "broken" ? `This ${label} could not be drawn.` : `${name} is being drawn…`}
        </span>
      )}
      {state !== "broken" && (
        <img
          src={src}
          alt=""
          loading="lazy"
          decoding="async"
          onLoad={(e) => {
            const img = e.currentTarget;
            if (img.naturalWidth && img.naturalHeight) {
              const r = `${img.naturalWidth} / ${img.naturalHeight}`;
              setOwn(r);
              onRatio?.(r);
            }
            setState("loaded");
            requestAnimationFrame(onLoaded);
          }}
          onError={() => setState("broken")}
        />
      )}
    </button>
  );
}

// ------------------------------------------------------------------ Text

type SectionWindow = { sections: Section[]; total: number; offset: number };

function useTextWindow(s: Source, jump: Jump | null) {
  const [offset, setOffset] = useState(0);
  const [anchor, setAnchor] = useState<Jump | null>(null);
  useEffect(() => setAnchor(jump), [jump]);
  const q = useQuery({
    queryKey: ["sections", s.id, anchor ? `${anchor.section ?? ""}:${anchor.page ?? ""}` : offset],
    queryFn: () =>
      get<SectionWindow>(
        `/sources/${s.id}/sections`,
        anchor ? { section: anchor.section, page: anchor.page, limit: TEXT_WINDOW } : { offset, limit: TEXT_WINDOW },
      ),
    enabled: s.parse_state === "ready" || s.parse_state === "needs_attention",
  });
  const move = (to: number) => {
    setAnchor(null);
    setOffset(Math.max(0, to));
  };
  return { ...q, anchor, move };
}

type TextWindow = ReturnType<typeof useTextWindow>;

/** The extracted text alone, for files without pages (text, Markdown, web pages, notebooks). */
function TextCard({ s, sections }: { s: Source; sections: TextWindow }) {
  return (
    <Card title="Extracted text" meta={sections.data ? plural(sections.data.total, "section") : undefined}>
      <TextBody s={s} sections={sections} label="page" />
    </Card>
  );
}

function TextBody({ s, sections, onFromStart, onSeePage, label }: {
  s: Source;
  sections: TextWindow;
  onFromStart?: () => void;
  onSeePage?: (page: number) => void;
  label: "page" | "slide";
}) {
  const data = sections.data;
  const [target, setTarget] = useState<string | null>(null);
  const anchor = sections.anchor;

  // Scroll to the cited section, or to the first one of the page asked for.
  useEffect(() => {
    if (!anchor || !data) return;
    const hit =
      (anchor.section && data.sections.find((x) => x.id === anchor.section)) ||
      (anchor.page && data.sections.find((x) => (x.page ?? 0) >= anchor.page!)) ||
      null;
    if (!hit) return;
    document.getElementById(hit.id)?.scrollIntoView({ block: "start" });
    setTarget(hit.id);
    const t = window.setTimeout(() => setTarget(null), HIGHLIGHT_MS);
    return () => window.clearTimeout(t);
  }, [anchor, data]);

  if (!data) {
    return (
      <p className="muted small">
        {sections.isPending && sections.fetchStatus !== "idle"
          ? "Loading…"
          : s.parse_state === "failed"
            ? s.parse_message ?? "Text couldn't be extracted. Try a text-based file or paste the content."
            : s.parse_state === "pending"
              ? waitingText(s.files_ahead)
              : "Reading the file… this page updates by itself."}
      </p>
    );
  }
  const offset = data.offset;
  const cited = anchor?.banner && anchor.section ? data.sections.find((x) => x.id === anchor.section) : undefined;
  return (
    <>
      {anchor?.banner && onFromStart && (
        <div className="src-banner small">
          <span>Opened at {cited ? <b>{cited.citation_label}</b> : anchor.page ? <b>{label} {anchor.page}</b> : "the cited part"}.</span>
          <button type="button" className="btn small ghost" onClick={onFromStart}>
            Show from the start
          </button>
        </div>
      )}
      <ol className="list src-text" style={{ listStyle: "none" }}>
        {data.sections.map((sec) => (
          <li key={sec.id} id={sec.id} className={`stack${target === sec.id ? " is-target" : ""}`} style={{ gap: 4 }}>
            <div className="small muted src-text-meta">
              <span>
                {sec.citation_label}
                {sec.heading && ` · ${sec.heading}`}
              </span>
              {onSeePage && sec.page && (
                <button type="button" className="link-button tiny" onClick={() => onSeePage(sec.page!)}>
                  See {label} {sec.page}
                </button>
              )}
            </div>
            <p className="reading pre small">{sec.text}</p>
          </li>
        ))}
      </ol>
      {data.total > TEXT_WINDOW && (
        <div className="row" style={{ justifyContent: "space-between", marginTop: 12 }}>
          <button type="button" className="btn small" disabled={offset === 0} onClick={() => sections.move(offset - TEXT_WINDOW)}>
            Previous
          </button>
          <span className="small muted">
            {offset + 1}–{Math.min(offset + TEXT_WINDOW, data.total)} of {data.total}
          </span>
          <button
            type="button"
            className="btn small"
            disabled={offset + TEXT_WINDOW >= data.total}
            onClick={() => sections.move(offset + TEXT_WINDOW)}
          >
            Next
          </button>
        </div>
      )}
    </>
  );
}
