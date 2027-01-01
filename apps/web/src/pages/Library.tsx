import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type DragEvent, type FormEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router";
import { API, get, request, search } from "../api";
import { CourseDot, cc, groupPath } from "../components/organise";
import { useArrowSteps } from "../components/OneSwitch";
import { PhotoViewer } from "../components/PhotoViewer";
import { SourceViews } from "../components/SourceViews";
import { Async, Card, Empty, ErrorNote, Highlighted, PageHead, SectionMenu } from "../components/ui";
import { Upload } from "../components/Upload";
import { CATEGORY_LABEL, COUNT_LABEL, SOURCE_KIND, bytes, dateLabel, dateTime, lengthLabel, parseNoteLabel, plural } from "../format";
import { AudioBody } from "../components/AudioPlayer";
import { CoursesAreaNav } from "../components/AreaNav";
import { LIBRARY_KEYS, useCourses, useFolders, useGroups, useSources } from "../queries";
import type { Course, Folder, Group, MaterialCategory, SearchHit, Source } from "../types";
import type { ConceptRow } from "../types";

const STATE: Record<Source["parse_state"], { tone: string; label: string }> = {
  pending: { tone: "chip", label: "Waiting its turn" }, // fair turns between learners (ADR-016 §7)
  processing: { tone: "chip", label: "Processing" },
  ready: { tone: "chip good", label: "Ready" },
  needs_attention: { tone: "chip warn", label: "Needs attention" },
  failed: { tone: "chip bad", label: "Failed" },
};
const CATEGORIES: MaterialCategory[] = ["material", "notes", "exercises", "past_paper", "other"];
const DRAG_TYPE = "application/x-recallspring-sources";

export function StateChip({ state }: { state: Source["parse_state"] }) {
  return <span className={STATE[state].tone}>{STATE[state].label}</span>;
}

export function useRefreshLibrary() {
  const qc = useQueryClient();
  return () => {
    LIBRARY_KEYS.forEach((key) => void qc.invalidateQueries({ queryKey: [...key] }));
    void qc.invalidateQueries({ queryKey: ["deleted"] });
    void qc.invalidateQueries({ queryKey: ["space"] });
  };
}

/** What the library says after files were deleted (ADR-016 §2): no dialog, an Undo, then Recently deleted. */
export function deletedText(ids: string[], name?: string): string {
  return ids.length === 1 && name ? `“${name}” is in Recently deleted.` : `Deleted ${plural(ids.length, "file")}: in Recently deleted for 30 days.`;
}

/** Move, archive or delete material; every change can be undone from the same place, from Archived or from Recently
 * deleted. */
export function useSourceActions() {
  const refresh = useRefreshLibrary();
  const move = useMutation({
    mutationFn: ({ ids, folderId }: { ids: string[]; folderId: string | null }) =>
      request("/sources/move", { json: { source_ids: ids, folder_id: folderId } }),
    onSuccess: refresh,
  });
  const archive = useMutation({
    mutationFn: ({ ids, archived }: { ids: string[]; archived: boolean }) =>
      request("/sources/archive", { json: { source_ids: ids, archived } }),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: (ids: string[]) => request<{ deleted: string[] }>("/sources/delete", { json: { source_ids: ids } }),
    onSuccess: refresh,
  });
  const undelete = useMutation({
    mutationFn: async (ids: string[]) => {
      for (const id of ids) await request(`/sources/${id}/restore`, { method: "POST" });
    },
    onSuccess: refresh,
  });
  return { move, archive, remove, undelete };
}

function draggedIds(e: DragEvent): string[] {
  try {
    const ids: unknown = JSON.parse(e.dataTransfer.getData(DRAG_TYPE) || "[]");
    return Array.isArray(ids) ? ids.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

/** A place material can be dropped on (folder tile or breadcrumb); the same moves are available without a mouse. */
function useDropTarget(onDrop: (ids: string[]) => void) {
  const [over, setOver] = useState(false);
  return {
    over,
    props: {
      onDragOver: (e: DragEvent) => {
        if (!e.dataTransfer.types.includes(DRAG_TYPE)) return;
        e.preventDefault();
        setOver(true);
      },
      onDragLeave: () => setOver(false),
      onDrop: (e: DragEvent) => {
        e.preventDefault();
        setOver(false);
        const ids = draggedIds(e);
        if (ids.length) onDrop(ids);
      },
    },
  };
}

/** Extract the text again (after a fix to the reader, or a failure that may not repeat). Earlier citations stay. */
export function ReadAgain({ sources, compact }: { sources: Source[]; compact?: boolean }) {
  const qc = useQueryClient();
  const run = useMutation({
    mutationFn: async () => {
      for (const s of sources) await request(`/sources/${s.id}/reprocess`, { method: "POST" });
    },
    onSettled: () => LIBRARY_KEYS.forEach((key) => void qc.invalidateQueries({ queryKey: [...key] })),
  });
  if (sources.length === 0) return null;
  const label = sources.length === 1 ? "Read the text again" : `Read these ${sources.length} files again`;
  return (
    <div className={compact ? "row" : "notice bad row"} style={{ justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
      {!compact && (
        <span className="small">
          {sources.length === 1 ? "1 file" : `${sources.length} files`} could not be read. If RecallSpring was updated
          since, reading them again may work.
        </span>
      )}
      <button type="button" className="btn small" disabled={run.isPending} onClick={() => run.mutate()}>
        {run.isPending ? "Starting…" : label}
      </button>
      {run.error && <ErrorNote error={run.error} />}
    </div>
  );
}

const BADGE: Record<string, { text: string; tone: string }> = {
  pdf: { text: "PDF", tone: "pdf" },
  docx: { text: "DOC", tone: "doc" },
  pptx: { text: "PPT", tone: "ppt" },
  xlsx: { text: "XLS", tone: "xls" },
  odt: { text: "ODT", tone: "doc" },
  odp: { text: "ODP", tone: "ppt" },
  ods: { text: "ODS", tone: "xls" },
  csv: { text: "CSV", tone: "xls" },
  markdown: { text: "MD", tone: "md" },
  text: { text: "TXT", tone: "md" },
  subtitles: { text: "SUB", tone: "aud" },
  notebook: { text: "NB", tone: "doc" },
  code: { text: "</>", tone: "doc" },
  latex: { text: "TEX", tone: "doc" },
  html: { text: "WEB", tone: "md" },
  audio: { text: "♪", tone: "aud" },
  image: { text: "IMG", tone: "img" },
};

/** A small type badge before a file's name (2026-12-05); the kind is also in its own column, so it is hidden from
 * screen readers. */
export function KindBadge({ kind }: { kind: string }) {
  const b = BADGE[kind] ?? { text: kind.slice(0, 3).toUpperCase(), tone: "md" };
  return (
    <span className={`kind-badge ${b.tone}`} aria-hidden="true">
      {b.text}
    </span>
  );
}

export function SourceTable({
  sources,
  titles,
  selected,
  onToggle,
  onToggleAll,
  showFolder,
}: {
  sources: Source[];
  titles?: Record<string, string>;
  selected?: Set<string>;
  onToggle?: (id: string) => void;
  /** Selects every row, or clears them when all are selected (owner 2026-11-25). */
  onToggleAll?: (ids: string[]) => void;
  showFolder?: boolean;
}) {
  if (sources.length === 0) return null;
  const failed = sources.filter((s) => s.parse_state === "failed");
  const dragStart = (e: DragEvent, id: string) => {
    const ids = selected?.has(id) ? [...selected] : [id];
    e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(ids));
    e.dataTransfer.effectAllowed = "move";
  };
  return (
    <>
    {failed.length > 0 && <ReadAgain sources={failed} />}
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {onToggle && (
              <th style={{ width: 1 }}>
                {onToggleAll && sources.length > 1 ? (
                  <input
                    type="checkbox"
                    checked={sources.every((s) => selected?.has(s.id))}
                    onChange={() => onToggleAll(sources.map((s) => s.id))}
                    aria-label="Select all material"
                    title="Select all"
                  />
                ) : (
                  <span className="sr-only">Select</span>
                )}
              </th>
            )}
            <th>Material</th>
            <th>Kind</th>
            {titles && <th>Course</th>}
            {showFolder && <th>Folder</th>}
            <th>Text</th>
            <th>Pages</th>
            <th>Size</th>
            <th>Added</th>
          </tr>
        </thead>
        <tbody>
          {sources.map((s) => (
            <tr key={s.id} draggable={!!onToggle} onDragStart={(e) => dragStart(e, s.id)} className={selected?.has(s.id) ? "selected" : undefined}>
              {onToggle && (
                <td>
                  <input type="checkbox" checked={selected?.has(s.id) ?? false} onChange={() => onToggle(s.id)} aria-label={`Select ${s.filename}`} />
                </td>
              )}
              <td style={{ minWidth: 200, overflowWrap: "anywhere" }}>
                <KindBadge kind={s.kind} />
                <Link to={`/library/${s.id}`} style={{ fontWeight: 600 }}>
                  {s.filename}
                </Link>
                {s.duplicate_of_id && <div className="tiny muted">Same file as another upload</div>}
                {s.origin === "web" && <div className="tiny muted">From the web, not your course material</div>}
                {s.origin === "assistant" && <div className="tiny muted">Written by your assistant, not your own notes</div>}
              </td>
              <td className="small nowrap">{CATEGORY_LABEL[s.category] ?? s.category}</td>
              {titles && <td className="small">{titles[s.course_id] ?? ""}</td>}
              {showFolder && <td className="small">{s.folder ?? "Top level"}</td>}
              <td>
                {s.kind === "image" || s.kind === "audio" ? (
                  <span className="small muted">{s.kind === "image" ? "Photo" : "Audio"}</span>
                ) : (
                  <StateChip state={s.parse_state} />
                )}
              </td>
              <td>{s.kind === "audio" ? (s.duration_seconds ? lengthLabel(s.duration_seconds) : "—") : (s.page_count ?? "—")}</td>
              <td className="small nowrap">{bytes(s.byte_size)}</td>
              <td className="small nowrap">{dateLabel(s.uploaded_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    </>
  );
}

const KIND_NAME: Record<string, string> = { pdf: "PDF", docx: "Word", pptx: "Slides", xlsx: "Excel", md: "Markdown", txt: "Text", text: "Text", html: "Web page" };

/** Material inside a course as drawn (UI direction, 2026-11-27): one row per file with its kind, pages and the
 * concepts made from it, and whether those are read yet; selection and dragging work as in the table. */
export function SourceRows({
  sources,
  concepts,
  selected,
  onToggle,
  showFolder,
}: {
  sources: Source[];
  concepts: ConceptRow[];
  selected: Set<string>;
  onToggle: (id: string) => void;
  showFolder?: boolean;
}) {
  if (sources.length === 0) return null;
  const failed = sources.filter((s) => s.parse_state === "failed");
  const dragStart = (e: DragEvent, id: string) => {
    const ids = selected.has(id) ? [...selected] : [id];
    e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(ids));
    e.dataTransfer.effectAllowed = "move";
  };
  return (
    <>
      {failed.length > 0 && <ReadAgain sources={failed} />}
      <ul className="source-rows" aria-label="Material">
        {sources.map((s) => {
          const made = concepts.filter((c) => c.sections.some((x) => x.filename === s.filename));
          const read = made.filter((c) => c.study_status !== "not_studied").length;
          const meta = [
            KIND_NAME[s.kind] ?? (CATEGORY_LABEL[s.category] || s.kind),
            s.page_count ? plural(s.page_count, "page") : null,
            made.length ? plural(made.length, "concept") : null,
            showFolder ? (s.folder ?? "Top level") : null,
          ]
            .filter(Boolean)
            .join(" · ");
          return (
            <li
              key={s.id}
              draggable
              onDragStart={(e) => dragStart(e, s.id)}
              className={selected.has(s.id) ? "source-row selected" : "source-row"}
            >
              <input type="checkbox" checked={selected.has(s.id)} onChange={() => onToggle(s.id)} aria-label={`Select ${s.filename}`} />
              <span className="source-row-name">
                <Link to={`/library/${s.id}`}>{s.filename}</Link>
                <span className="small muted">
                  {meta}
                  {s.duplicate_of_id && " · same file as another upload"}
                  {s.origin === "web" && " · from the web, not your course material"}
                  {s.origin === "assistant" && " · written by your assistant, not your own notes"}
                </span>
              </span>
              {s.parse_state !== "ready" ? (
                <StateChip state={s.parse_state} />
              ) : made.length === 0 ? (
                <span />
              ) : read === made.length ? (
                <span className="chip tint-chip" title="Every concept from this file is studied">
                  Read
                </span>
              ) : (
                <span className="small muted" title={`${read} of ${made.length} concepts from this file studied`}>
                  {read === 0 ? "New" : `${read} of ${made.length} read`}
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </>
  );
}

/** Photos in file-name order, numbers as numbers (page2 before page10), so a scanned paper reads in order (2026-11-30). */
export const byFileName = (a: Source, b: Source) =>
  a.filename.localeCompare(b.filename, undefined, { numeric: true, sensitivity: "base" }) || a.uploaded_at.localeCompare(b.uploaded_at);

/**
 * A photo's page (2026-11-30): Previous and Next through the photos of the same folder, in file-name order, also with
 * ← and →; a click on the photo opens it large, where the arrows go on through the same photos.
 */
function PhotoBody({ s }: { s: Source }) {
  const navigate = useNavigate();
  const sources = useSources(s.course_id, true);
  const [big, setBig] = useState<number | null>(null);
  const same = (x: Source) => x.kind === "image" && (x.folder_id ?? null) === (s.folder_id ?? null);
  const shown = (x: Source) => x.id === s.id || (s.hidden ? true : !x.archived && !x.hidden);
  const photos = (sources.data ?? []).filter((x) => same(x) && shown(x)).sort(byFileName);
  const at = photos.findIndex((x) => x.id === s.id);
  const prev = at > 0 ? photos[at - 1] : undefined;
  const next = at >= 0 && at < photos.length - 1 ? photos[at + 1] : undefined;
  useArrowSteps(photos.length > 1 && big === null, (d) => {
    const to = d > 0 ? next : prev;
    if (to) navigate(`/library/${to.id}`);
  });
  const viewer = photos.length > 0 ? photos : [s];
  return (
    <Card
      title="Photo"
      meta={photos.length > 1 && at >= 0 ? `${at + 1} of ${photos.length}${s.folder ? ` in ${s.folder}` : ""}` : undefined}
    >
      {photos.length > 1 && at >= 0 && (
        <div className="row photo-steps" style={{ justifyContent: "space-between", marginBottom: 10 }}>
          {prev ? (
            <Link className="btn small" to={`/library/${prev.id}`} title={prev.filename}>
              ‹ Previous
            </Link>
          ) : (
            <span className="btn small" aria-disabled="true">‹ Previous</span>
          )}
          <span className="tiny muted">← and → move too</span>
          {next ? (
            <Link className="btn small" to={`/library/${next.id}`} title={next.filename}>
              Next ›
            </Link>
          ) : (
            <span className="btn small" aria-disabled="true">Next ›</span>
          )}
        </div>
      )}
      <button
        type="button"
        className="image-open"
        title="Open large"
        aria-label={`Open ${s.filename} large`}
        onClick={() => setBig(Math.max(0, viewer.findIndex((x) => x.id === s.id)))}
      >
        <img className="image-full" src={`${API}/sources/${s.id}/file`} alt={s.filename} />
      </button>
      <p className="tiny muted" style={{ marginTop: 10 }}>
        {s.byte_size > 4_500_000
          ? "This photo is larger than 4.5 MB, so your assistant cannot look at it. Upload a smaller copy."
          : "Your assistant can look at this photo when you ask in a chat of this course."}
      </p>
      {big !== null && (
        <PhotoViewer
          photos={viewer.map((x) => ({ src: `${API}/sources/${x.id}/file`, name: x.filename, download: `${API}/sources/${x.id}/file` }))}
          index={big}
          onIndex={setBig}
          onClose={() => {
            const to = viewer[big ?? 0];
            setBig(null);
            // Closing stays on the photo last looked at.
            if (to && to.id !== s.id) navigate(`/library/${to.id}`);
          }}
        />
      )}
    </Card>
  );
}

export function Gallery({
  images,
  titles,
  selected,
  onToggle,
}: {
  images: Source[];
  titles?: Record<string, string>;
  selected?: Set<string>;
  onToggle?: (id: string) => void;
}) {
  return (
    <div className="gallery">
      {images.map((s) => (
        <div
          key={s.id}
          className={selected?.has(s.id) ? "thumb selected" : "thumb"}
          draggable={!!onToggle}
          onDragStart={(e) => {
            const ids = selected?.has(s.id) ? [...selected] : [s.id];
            e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(ids));
          }}
        >
          <Link to={`/library/${s.id}`}>
            <img src={`${API}/sources/${s.id}/file`} alt={s.filename} loading="lazy" />
          </Link>
          <span className="row" style={{ gap: 6, flexWrap: "nowrap", alignItems: "flex-start" }}>
            {onToggle && (
              <input type="checkbox" checked={selected?.has(s.id) ?? false} onChange={() => onToggle(s.id)} aria-label={`Select ${s.filename}`} />
            )}
            <span>{s.filename}</span>
          </span>
          {titles && <span className="muted tiny">{titles[s.course_id] ?? ""}</span>}
        </div>
      ))}
    </div>
  );
}

function Search() {
  const [draft, setDraft] = useState("");
  const [term, setTerm] = useState("");
  const q = useQuery({
    queryKey: ["search", term],
    queryFn: () => search<{ hits: SearchHit[]; note: string }>("/sources/search", { query: term, limit: 20 }),
    enabled: term.length > 1,
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    setTerm(draft.trim());
  }
  return (
    <Card title="Search your material">
      <form className="row" onSubmit={submit} role="search">
        <label style={{ flex: 1, minWidth: 220 }}>
          <span className="sr-only">Search text</span>
          <input type="search" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="A word or phrase in any language" />
        </label>
        <button type="submit" className="btn">
          Search
        </button>
      </form>
      {term.length > 1 && (
        <div style={{ marginTop: 14 }}>
          <Async q={q}>
            {(r) =>
              r.hits.length === 0 ? (
                <p className="small muted">No match for “{term}”. Archived material is not searched.</p>
              ) : (
                <ul className="list">
                  {r.hits.map((h) => (
                    <li key={h.section_id}>
                      <div className="small">
                        <Link to={`/library/${h.source_id}?section=${h.section_id}`}>{h.filename}</Link> · {h.citation_label}
                      </div>
                      <div className="small muted">
                        <Highlighted text={h.snippet} />
                      </div>
                    </li>
                  ))}
                </ul>
              )
            }
          </Async>
        </div>
      )}
    </Card>
  );
}

/** Groups and courses that are not archived (a course in an archived semester counts as archived). */
function activeCourses(courses: Course[], groups: Group[]): Course[] {
  const byId = new Map(groups.map((g) => [g.id, g]));
  const groupArchived = (id: string | null): boolean => {
    const seen = new Set<string>();
    let g = id ? byId.get(id) : undefined;
    while (g && !seen.has(g.id)) {
      if (g.status === "archived") return true;
      seen.add(g.id);
      g = g.parent_id ? byId.get(g.parent_id) : undefined;
    }
    return false;
  };
  return courses.filter((c) => c.status !== "archived" && !groupArchived(c.group_id));
}

function CourseTile({ course, sources, folders }: { course: Course; sources: Source[]; folders: Folder[] }) {
  const own = sources.filter((s) => s.course_id === course.id);
  const photos = own.filter((s) => s.kind === "image").length;
  const ownFolders = folders.filter((f) => f.course_id === course.id && !f.hidden).length;
  const parts = [plural(own.length - photos, "file"), photos ? plural(photos, "photo") : null, ownFolders ? plural(ownFolders, "folder") : null];
  return (
    <Link to={`/library/course/${course.id}`} className="folder-tile">
      <span className="folder-icon" aria-hidden="true" />
      <span className="stack" style={{ gap: 2, minWidth: 0 }}>
        <span className="row" style={{ gap: 6, flexWrap: "nowrap" }}>
          <CourseDot color={course.color} />
          <strong style={{ overflowWrap: "anywhere" }}>{course.title}</strong>
        </span>
        <span className="tiny muted">{parts.filter(Boolean).join(" · ")}</span>
      </span>
    </Link>
  );
}

export function LibraryPage() {
  const sources = useSources();
  const courses = useCourses();
  const groups = useGroups();
  const folders = useFolders();
  const titles = Object.fromEntries((courses.data ?? []).map((c) => [c.id, c.title]));
  return (
    <div className="page">
      <PageHead
        title="Library"
        sub="Your material by semester and course, in your own folders if you like. Your assistant cites the extracted text and can look at your photos."
      >
        <a href="#add-material" className="btn primary">
          + Add material
        </a>
        <Link to="/library/import" className="btn">
          Move in
        </Link>
        <SectionMenu label="More">
          <Link to="/library/archived" className="btn small ghost">
            Archived
          </Link>
        </SectionMenu>
      </PageHead>
      <CoursesAreaNav />
      <Async q={courses} lines={4}>
        {(all) => {
          const list = activeCourses(all, groups.data ?? []);
          if (list.length === 0) {
            return <Empty title="No courses yet">Ask your assistant to create your courses in a planning chat (see the Guide), then add material here.</Empty>;
          }
          const sections = new Map<string, Course[]>();
          for (const c of list) {
            const label = c.kind === "interest" ? "Interests" : groupPath(groups.data, c.group_id) || "Not filed";
            sections.set(label, [...(sections.get(label) ?? []), c]);
          }
          const order = [...sections.keys()].sort((a, b) => {
            const rank = (s: string) => (s === "Interests" ? 2 : s === "Not filed" ? 1 : 0);
            return rank(a) - rank(b) || a.localeCompare(b);
          });
          const recent = [...(sources.data ?? [])].sort((a, b) => b.uploaded_at.localeCompare(a.uploaded_at)).slice(0, 6);
          return (
            <div className="stack" style={{ gap: 24 }}>
              {order.map((label) => (
                <section key={label} aria-label={label} className="stack" style={{ gap: 10 }}>
                  <h2 className="kind" style={{ margin: 0 }}>
                    {label}
                  </h2>
                  <div className="folder-grid">
                    {(sections.get(label) ?? []).map((c) => (
                      <CourseTile key={c.id} course={c} sources={sources.data ?? []} folders={folders.data ?? []} />
                    ))}
                  </div>
                </section>
              ))}
              {recent.length > 0 && (
                <Card title="Recently added">
                  <SourceTable sources={recent} titles={titles} showFolder />
                </Card>
              )}
            </div>
          );
        }}
      </Async>
      <div className="grid cols-2" style={{ alignItems: "start" }}>
        <Search />
        <div id="add-material" tabIndex={-1}>
          <Card title="Add material">
            <Upload />
          </Card>
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ one course, its folders and files

function FolderDialog({
  folder,
  courseId,
  parentId,
  folders,
  onClose,
}: {
  folder?: Folder;
  courseId: string;
  parentId: string | null;
  folders: Folder[];
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const refresh = useRefreshLibrary();
  const [name, setName] = useState(folder?.name ?? "");
  const [parent, setParent] = useState(folder ? folder.parent_id ?? "" : parentId ?? "");
  useEffect(() => {
    ref.current?.showModal();
  }, []);
  const blocked = new Set<string>();
  if (folder) {
    blocked.add(folder.id);
    let grew = true;
    while (grew) {
      grew = false;
      for (const f of folders) {
        if (f.parent_id && blocked.has(f.parent_id) && !blocked.has(f.id)) {
          blocked.add(f.id);
          grew = true;
        }
      }
    }
  }
  const options = folders.filter((f) => !blocked.has(f.id) && !f.hidden).sort((a, b) => a.path.localeCompare(b.path));
  const save = useMutation({
    mutationFn: () =>
      folder
        ? request(`/folders/${folder.id}`, { method: "PATCH", json: { name, parent_id: parent || null } })
        : request("/folders", { json: { course_id: courseId, parent_id: parent || null, name } }),
    onSuccess: () => {
      refresh();
      onClose();
    },
  });
  return (
    <dialog ref={ref} onClose={onClose} aria-labelledby="folder-dialog-title">
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <h2 id="folder-dialog-title">{folder ? "Rename or move folder" : "New folder"}</h2>
        <label className="field">
          Name
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required autoFocus />
        </label>
        <label className="field">
          Inside
          <select value={parent} onChange={(e) => setParent(e.target.value)}>
            <option value="">Top level of the course</option>
            {options.map((f) => (
              <option key={f.id} value={f.id}>
                {f.path}
              </option>
            ))}
          </select>
        </label>
        {save.error && <ErrorNote error={save.error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={save.isPending || !name.trim()}>
            {folder ? "Save" : "Create"}
          </button>
        </div>
      </form>
    </dialog>
  );
}

function FolderTile({ folder, href, onDrop }: { folder: Folder; href: string; onDrop: (ids: string[]) => void }) {
  const drop = useDropTarget(onDrop);
  return (
    <Link to={href} className={drop.over ? "folder-tile over" : "folder-tile"} {...drop.props}>
      <span className="folder-icon" aria-hidden="true" />
      <span className="stack" style={{ gap: 2, minWidth: 0 }}>
        <strong style={{ overflowWrap: "anywhere" }}>{folder.name}</strong>
        <span className="tiny muted">
          {plural(folder.files, "file")}
          {folder.archived && " · archived"}
        </span>
      </span>
    </Link>
  );
}

function Crumb({ to, label, onDrop, current }: { to: string; label: string; onDrop: (ids: string[]) => void; current: boolean }) {
  const drop = useDropTarget(onDrop);
  return current ? (
    <span aria-current="page" style={{ fontWeight: 600 }}>
      {label}
    </span>
  ) : (
    <Link to={to} className={drop.over ? "crumb-drop over" : "crumb-drop"} {...drop.props}>
      {label}
    </Link>
  );
}

/** One course's material: its folders (optional, nestable) and the files and photos at the current level. */
/** Ids of every folder inside `id` (any depth). */
export function descendants(folders: Folder[], id: string): string[] {
  const out: string[] = [];
  const walk = (parent: string) => {
    for (const f of folders) {
      if (f.parent_id === parent && !out.includes(f.id)) {
        out.push(f.id);
        walk(f.id);
      }
    }
  };
  walk(id);
  return out;
}

export function FolderBrowser({
  courseId,
  folderId,
  href,
  addCategory,
  concepts,
}: {
  courseId: string;
  folderId: string | null;
  href: (folderId: string | null) => string;
  /** Inside a course (2026-11-27): the course's concepts, so each file shows what was made from it, as rows. */
  concepts?: ConceptRow[];
  /** Opened from "Add old paper": the upload starts as this kind and is scrolled into view. */
  addCategory?: MaterialCategory;
}) {
  const folders = useFolders(courseId);
  const sources = useSources(courseId, true);
  const { move, archive, remove, undelete } = useSourceActions();
  const refresh = useRefreshLibrary();
  const location = useLocation();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [category, setCategory] = useState<MaterialCategory | "all">("all");
  const scrolled = useRef(false);
  const [dialog, setDialog] = useState<"new" | "edit" | null>(null);
  const [target, setTarget] = useState("");
  const [status, setStatus] = useState<{ text: string; undo?: () => void } | null>(() => {
    // Arrived from a file page whose file was just deleted.
    const gone = (location.state as { deleted?: { ids: string[]; name: string } } | null)?.deleted;
    return gone ? { text: deletedText(gone.ids, gone.name), undo: () => undelete.mutate(gone.ids) } : null;
  });
  const firstFolder = useRef(true);
  const folderAction = useMutation({
    mutationFn: ({ path, method, json }: { path: string; method?: "POST" | "DELETE"; json?: unknown }) => request(path, { method, json }),
    onSuccess: refresh,
  });
  useEffect(() => {
    if (firstFolder.current) {
      firstFolder.current = false;
      return;
    }
    setSelected(new Set());
    setCategory("all");
    setStatus(null);
  }, [folderId]);

  if (folders.isPending || sources.isPending) return <Async q={folders.isPending ? folders : sources} lines={4}>{() => null}</Async>;
  if (folders.error || sources.error) return <ErrorNote error={folders.error ?? sources.error} />;
  const all = folders.data ?? [];
  const current = folderId ? all.find((f) => f.id === folderId) : undefined;
  if (folderId && !current) {
    return <Empty title="Folder not found">It may have been removed. <Link to={href(null)}>Back to the course's material</Link>.</Empty>;
  }
  const insideArchived = current?.hidden ?? false;
  const chain: Folder[] = [];
  for (let f = current; f; f = f.parent_id ? all.find((x) => x.id === f!.parent_id) : undefined) chain.unshift(f);
  const children = all
    .filter((f) => f.parent_id === (folderId ?? null) && (insideArchived || !f.archived))
    .sort((a, b) => a.name.localeCompare(b.name));
  const visible = (s: Source) => !s.archived && (insideArchived || !s.hidden);
  const here = (sources.data ?? []).filter((s) => (s.folder_id ?? null) === (folderId ?? null) && visible(s));
  // Everything under this place, subfolders included (owner 2026-11-23): "All 3" even when the files sit in folders.
  const below = new Set(folderId ? descendants(all, folderId) : all.map((f) => f.id));
  const inside = (sources.data ?? []).filter(
    (s) => visible(s) && ((s.folder_id ?? null) === (folderId ?? null) || (s.folder_id !== null && below.has(s.folder_id))),
  );
  const inFolders = inside.length - here.length;
  const counts = Object.fromEntries(CATEGORIES.map((c) => [c, inside.filter((s) => s.category === c).length]));
  // No filter: this level only (folders show their own counts). A kind: every matching file below, with its folder.
  const shown = category === "all" ? here : inside.filter((s) => s.category === category);
  const files = shown.filter((s) => s.kind !== "image");
  const images = shown.filter((s) => s.kind === "image").sort(byFileName);
  const choices = all.filter((f) => !f.hidden && f.id !== folderId).sort((a, b) => a.path.localeCompare(b.path));
  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  /** Selects every given item, or clears them when all are already selected (Photos: Select all, owner 2026-11-25). */
  const toggleAll = (ids: string[]) =>
    setSelected((prev) => {
      const next = new Set(prev);
      const all = ids.every((id) => next.has(id));
      for (const id of ids) {
        if (all) next.delete(id);
        else next.add(id);
      }
      return next;
    });
  const allImagesSelected = images.length > 0 && images.every((s) => selected.has(s.id));
  const moveTo = (ids: string[], dest: string | null) => {
    const from = folderId;
    move.mutate(
      { ids, folderId: dest },
      {
        onSuccess: () => {
          setSelected(new Set());
          const name = dest ? all.find((f) => f.id === dest)?.path : "the top level";
          setStatus({ text: `Moved ${plural(ids.length, "item")} to ${name}.`, undo: () => move.mutate({ ids, folderId: from }) });
        },
      },
    );
  };
  const archiveSelected = () => {
    const ids = [...selected];
    archive.mutate(
      { ids, archived: true },
      {
        onSuccess: () => {
          setSelected(new Set());
          setStatus({ text: `Archived ${plural(ids.length, "item")}. Find them under Archived.`, undo: () => archive.mutate({ ids, archived: false }) });
        },
      },
    );
  };
  const deleteSelected = () => {
    const ids = [...selected];
    const name = ids.length === 1 ? (sources.data ?? []).find((s) => s.id === ids[0])?.filename : undefined;
    remove.mutate(ids, {
      onSuccess: () => {
        setSelected(new Set());
        setStatus({ text: deletedText(ids, name), undo: () => undelete.mutate(ids) });
      },
    });
  };
  const empty = current ? current.files === 0 && !all.some((f) => f.parent_id === current.id) : false;

  return (
    <div className="stack" style={{ gap: 16 }}>
      <nav className="row small" aria-label="Folder path" style={{ gap: 6 }}>
        <Crumb to={href(null)} label="All material" current={!folderId} onDrop={(ids) => moveTo(ids, null)} />
        {chain.map((f) => (
          <span key={f.id} className="row" style={{ gap: 6 }}>
            <span aria-hidden="true">›</span>
            <Crumb to={href(f.id)} label={f.name} current={f.id === folderId} onDrop={(ids) => moveTo(ids, f.id)} />
          </span>
        ))}
      </nav>
      {insideArchived && (
        <div className="notice warn small">
          This folder is archived{current?.archived ? "" : " (a folder above it is)"}: hidden from the library and from search. Nothing in it
          was deleted.{" "}
          {current?.archived && (
            <button
              type="button"
              className="btn small"
              onClick={() => folderAction.mutate({ path: `/folders/${current.id}/archive`, json: { archived: false } })}
            >
              Restore folder
            </button>
          )}
        </div>
      )}
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="row" role="group" aria-label="Filter by kind">
          <button type="button" className="chip chip-filter" aria-pressed={category === "all"} onClick={() => setCategory("all")}>
            All {inside.length}
          </button>
          {CATEGORIES.filter((c) => counts[c]).map((c) => (
            <button key={c} type="button" className="chip chip-filter" aria-pressed={category === c} onClick={() => setCategory(c)}>
              {CATEGORY_LABEL[c]} {counts[c]}
            </button>
          ))}
        </div>
        <div className="row">
          {!insideArchived && (
            <button type="button" className="btn small" onClick={() => setDialog("new")}>
              New folder
            </button>
          )}
          {current && (
            <>
              <button type="button" className="btn small ghost" onClick={() => setDialog("edit")}>
                Rename or move
              </button>
              {!current.archived && (
                <button
                  type="button"
                  className="btn small ghost"
                  onClick={() =>
                    folderAction.mutate(
                      { path: `/folders/${current.id}/archive`, json: { archived: true } },
                      {
                        onSuccess: () =>
                          setStatus({
                            text: `Archived the folder ${current.name} with everything in it.`,
                            undo: () => folderAction.mutate({ path: `/folders/${current.id}/archive`, json: { archived: false } }),
                          }),
                      },
                    )
                  }
                >
                  Archive folder
                </button>
              )}
              <button
                type="button"
                className="btn small ghost"
                disabled={!empty || folderAction.isPending}
                title={empty ? undefined : "Only an empty folder can be removed; archive it instead"}
                onClick={() => folderAction.mutate({ path: `/folders/${current.id}`, method: "DELETE" })}
              >
                Remove empty folder
              </button>
            </>
          )}
        </div>
      </div>
      {status && (
        <div className="notice small row" role="status" style={{ justifyContent: "space-between" }}>
          <span>{status.text}</span>
          {status.undo && (
            <button
              type="button"
              className="btn small ghost"
              onClick={() => {
                status.undo?.();
                setStatus(null);
              }}
            >
              Undo
            </button>
          )}
        </div>
      )}
      {(move.error || archive.error || remove.error || undelete.error || folderAction.error) && (
        <ErrorNote error={move.error ?? archive.error ?? remove.error ?? undelete.error ?? folderAction.error} />
      )}
      {folderAction.isSuccess && folderAction.variables?.method === "DELETE" && (
        <div className="notice small">
          Folder removed. <Link to={href(current?.parent_id ?? null)}>Go up</Link>
        </div>
      )}
      {children.length > 0 && (
        <div className="folder-grid">
          {children.map((f) => (
            <FolderTile key={f.id} folder={f} href={href(f.id)} onDrop={(ids) => moveTo(ids, f.id)} />
          ))}
        </div>
      )}
      {selected.size > 0 && (
        <div className="bulk-bar" role="region" aria-label="Selected material">
          <strong className="small">{plural(selected.size, "item")} selected</strong>
          <label className="row small" style={{ gap: 6 }}>
            Move to
            <select value={target} onChange={(e) => setTarget(e.target.value)} className="inline-input">
              <option value="">Top level of the course</option>
              {choices.map((f) => (
                <option key={f.id} value={f.id}>
                  {f.path}
                </option>
              ))}
            </select>
          </label>
          <button type="button" className="btn small" disabled={move.isPending} onClick={() => moveTo([...selected], target || null)}>
            Move
          </button>
          <button type="button" className="btn small" disabled={archive.isPending} onClick={archiveSelected}>
            Archive
          </button>
          <button type="button" className="btn small danger" disabled={remove.isPending} onClick={deleteSelected}>
            Delete
          </button>
          <button type="button" className="btn small ghost" onClick={() => setSelected(new Set())}>
            Clear
          </button>
        </div>
      )}
      {category === "all" && here.length === 0 && inFolders > 0 && (
        <p className="small muted">
          {inFolders === 1 ? "The file is in a folder above." : `All ${inFolders} files are in the folders above.`}
        </p>
      )}
      {files.length > 0 &&
        (concepts ? (
          <SourceRows sources={files} concepts={concepts} selected={selected} onToggle={toggle} showFolder={category !== "all" && inFolders > 0} />
        ) : (
          <SourceTable sources={files} selected={selected} onToggle={toggle} onToggleAll={toggleAll} showFolder={category !== "all" && inFolders > 0} />
        ))}
      {images.length > 0 && (
        <Card
          title="Photos"
          meta={plural(images.length, "image")}
          action={
            images.length > 1 ? (
              <button type="button" className="btn ghost small" onClick={() => toggleAll(images.map((s) => s.id))}>
                {allImagesSelected ? "Deselect all" : "Select all"}
              </button>
            ) : undefined
          }
        >
          <Gallery images={images} selected={selected} onToggle={toggle} />
          <p className="tiny muted" style={{ marginTop: 10 }}>
            Photos have no extracted text. Your assistant looks at one when you ask (for example “look at my notes from lecture 3”).
          </p>
        </Card>
      )}
      {inside.length === 0 && children.length === 0 && (
        <Empty title={folderId ? "This folder is empty" : "No material yet"}>
          {folderId
            ? "Upload files here, or select files elsewhere and move them in (drag them onto the folder, or use Move to)."
            : "Drop a PDF, Word, PowerPoint, Excel, Markdown or text file or a photo below, or ask your assistant to import one from your computer."}
        </Empty>
      )}
      {here.length > 1 && (
        <p className="tiny muted">Select files to move them into a folder or archive them; you can also drag them onto a folder or the path above.</p>
      )}
      {!insideArchived && (
        <div
          id="add-material"
          ref={(el) => {
            if (el && addCategory && !scrolled.current) {
              scrolled.current = true;
              el.scrollIntoView({ block: "start" });
            }
          }}
        >
          {concepts ? (
            <div className="course-upload">
              <h3 className="sr-only">{current ? `Add material to ${current.name}` : "Add material"}</h3>
              <Upload key={addCategory ?? "material"} courseId={courseId} folderId={folderId} category={addCategory} />
            </div>
          ) : (
            <Card title={current ? `Add material to ${current.name}` : "Add material"}>
              <Upload key={addCategory ?? "material"} courseId={courseId} folderId={folderId} category={addCategory} />
            </Card>
          )}
        </div>
      )}
      {dialog && (
        <FolderDialog
          folder={dialog === "edit" ? current : undefined}
          courseId={courseId}
          parentId={folderId}
          folders={all}
          onClose={() => setDialog(null)}
        />
      )}
    </div>
  );
}

export function CourseLibraryPage() {
  const { courseId = "" } = useParams();
  const [params] = useSearchParams();
  const courses = useCourses();
  const groups = useGroups();
  const refresh = useRefreshLibrary();
  const restore = useMutation({
    mutationFn: () => request(`/courses/${courseId}`, { method: "PATCH", json: { archived: false } }),
    onSuccess: refresh,
  });
  const course = courses.data?.find((c) => c.id === courseId);
  const folderId = params.get("folder");
  const path = course ? groupPath(groups.data, course.group_id) : "";
  // "+ Add material" is the page's one primary button; the drop zone stays under the list (2026-12-05).
  const toUpload = () => {
    const box = document.getElementById("add-material");
    box?.scrollIntoView({ block: "start", behavior: "smooth" });
    box?.querySelector<HTMLElement>("button, input")?.focus({ preventScroll: true });
  };
  return (
    <div className="page">
      <div className={`course-head-card library-head ${cc(course?.color)}`}>
        <PageHead
          title={
            <span className="row" style={{ gap: 10 }}>
              <CourseDot color={course?.color} />
              {course?.title ?? "Course"}
            </span>
          }
          sub={path || undefined}
          crumbs={[{ to: "/library", label: "Library" }]}
        >
          <Link to={`/courses/${courseId}`} className="btn small ghost">
            Open course
          </Link>
          {course?.status !== "archived" && (
            <button type="button" className="btn small primary" onClick={toUpload}>
              + Add material
            </button>
          )}
        </PageHead>
      </div>
      {course?.status === "archived" && (
        <div className="notice warn small" style={{ marginBottom: 16 }}>
          This course is archived.{" "}
          <button type="button" className="btn small" disabled={restore.isPending} onClick={() => restore.mutate()}>
            Restore course
          </button>
          {restore.error && <ErrorNote error={restore.error} />}
        </div>
      )}
      <FolderBrowser courseId={courseId} folderId={folderId} href={(id) => `/library/course/${courseId}${id ? `?folder=${id}` : ""}`} />
    </div>
  );
}

// ------------------------------------------------------------------ one file

function CategorySelect({ source }: { source: Source }) {
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: (category: MaterialCategory) => request<Source>(`/sources/${source.id}`, { method: "PATCH", json: { category } }),
    onSuccess: (updated) => {
      qc.setQueryData(["source", source.id], updated);
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["courses"] });
    },
  });
  return (
    <label>
      <span className="sr-only">Kind of material</span>
      <select
        className="inline-input"
        value={source.category}
        disabled={save.isPending}
        onChange={(e) => save.mutate(e.target.value as MaterialCategory)}
        aria-label="Kind of material"
      >
        {CATEGORIES.map((c) => (
          <option key={c} value={c}>
            {CATEGORY_LABEL[c]}
          </option>
        ))}
      </select>
    </label>
  );
}

function FolderSelect({ source }: { source: Source }) {
  const folders = useFolders(source.course_id);
  const { move } = useSourceActions();
  const options = (folders.data ?? []).filter((f) => !f.hidden || f.id === source.folder_id).sort((a, b) => a.path.localeCompare(b.path));
  return (
    <label>
      <span className="sr-only">Folder</span>
      <select
        className="inline-input"
        value={source.folder_id ?? ""}
        disabled={move.isPending}
        onChange={(e) => move.mutate({ ids: [source.id], folderId: e.target.value || null })}
        aria-label="Folder"
      >
        <option value="">Top level of the course</option>
        {options.map((f) => (
          <option key={f.id} value={f.id}>
            {f.path}
          </option>
        ))}
      </select>
    </label>
  );
}

const VIA: Record<string, string> = {
  paste: "Pasted text",
  import: "Imported from ChatGPT",
  web: "From the web",
  transcribed: "Transcribed by RecallSpring",
  assistant: "Written by your assistant in the chat",
};

/** Only http(s) links are shown as links; anything else is shown as text. */
function webHref(url: string): string | null {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : null;
  } catch {
    return null;
  }
}

/** ADR-013 §5: content an assistant read on the web at the learner's request, kept apart from the course material. */
export function WebOrigin({ source }: { source: Source }) {
  if (source.origin !== "web") return null;
  const links = source.web_links ?? [];
  return (
    <div className="notice small" role="note">
      <strong>From the web, not your course material.</strong> Your assistant added this at your request for something
      on an old paper that your material does not cover. Your professor may expect it differently.
      {links.length > 0 && (
        <ul style={{ margin: "8px 0 0", paddingLeft: 18 }}>
          {links.map((link, i) => {
            const href = webHref(link.url);
            const label = link.title || link.url;
            return (
              <li key={i} style={{ overflowWrap: "anywhere" }}>
                {href ? (
                  <a href={href} target="_blank" rel="noopener noreferrer">
                    {label}
                  </a>
                ) : (
                  label
                )}
                <span className="muted"> · read on {dateLabel(link.read_on)}</span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** Details as the quiet aside beside the file (2026-12-05), like the audio page. */
function Details({ s }: { s: Source }) {
  return (
    <section className="card aside-card" aria-labelledby="source-details-h">
      <h2 id="source-details-h" className="aside-h">
        Details
      </h2>
      <dl className="kv small">
        <dt>Type</dt>
        <dd>{SOURCE_KIND[s.kind] ?? s.kind.toUpperCase()}</dd>
        <dt>Size</dt>
        <dd>{bytes(s.byte_size)}</dd>
        {s.kind === "audio" && (
          <>
            <dt>Length</dt>
            <dd>{s.duration_seconds ? lengthLabel(s.duration_seconds) : "Shown after the first play"}</dd>
          </>
        )}
        {COUNT_LABEL[s.kind] && (
          <>
            <dt>{COUNT_LABEL[s.kind]}</dt>
            <dd>{s.page_count ?? "—"}</dd>
          </>
        )}
        <dt>Version</dt>
        <dd>{s.version}</dd>
        <dt>Added</dt>
        <dd>{dateTime(s.uploaded_at)}</dd>
        <dt>Via</dt>
        <dd>{VIA[s.origin] ?? "File upload"}</dd>
        {s.parsed_at && (
          <>
            <dt>Extracted</dt>
            <dd>{dateTime(s.parsed_at)}</dd>
          </>
        )}
        {s.archived_at && (
          <>
            <dt>Archived</dt>
            <dd>{dateTime(s.archived_at)}</dd>
          </>
        )}
      </dl>
      {s.parse_notes.length > 0 && (
        <ul className="small muted" style={{ marginTop: 12 }}>
          {s.parse_notes.map((n, i) => (
            <li key={i}>{parseNoteLabel(String(n))}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function SourcePage() {
  const { sourceId = "" } = useParams();
  const courses = useCourses();
  const { archive, remove } = useSourceActions();
  const navigate = useNavigate();
  const titles = Object.fromEntries((courses.data ?? []).map((c) => [c.id, c.title]));
  const source = useQuery({
    queryKey: ["source", sourceId],
    queryFn: () => get<Source>(`/sources/${sourceId}`),
    refetchInterval: (q) => (q.state.data && ["pending", "processing"].includes(q.state.data.parse_state) ? 2500 : false),
  });
  return (
    <div className="page">
      <Async q={source} lines={6}>
        {(s) => {
          const crumbs = [
            { to: "/library", label: "Library" },
            { to: `/library/course/${s.course_id}`, label: titles[s.course_id] ?? "Course" },
          ];
          if (s.folder_id && s.folder) crumbs.push({ to: `/library/course/${s.course_id}?folder=${s.folder_id}`, label: s.folder });
          const body: ReactNode =
            s.kind === "image" ? <PhotoBody s={s} /> : s.kind === "audio" ? <AudioBody s={s} /> : <SourceViews s={s} />;
          return (
            <>
              <PageHead title={s.filename} crumbs={crumbs}>
                {s.kind !== "image" && s.kind !== "audio" && <StateChip state={s.parse_state} />}
                <CategorySelect source={s} />
                <FolderSelect source={s} />
                <button
                  type="button"
                  className="btn small"
                  disabled={archive.isPending}
                  onClick={() => archive.mutate({ ids: [s.id], archived: !s.archived })}
                >
                  {s.archived ? "Restore" : "Archive"}
                </button>
                <a className="btn small" href={`${API}/sources/${s.id}/file`} download>
                  Download original
                </a>
                <button
                  type="button"
                  className="btn small danger"
                  disabled={remove.isPending}
                  onClick={() =>
                    remove.mutate([s.id], {
                      onSuccess: () =>
                        navigate(`/library/course/${s.course_id}${s.folder_id ? `?folder=${s.folder_id}` : ""}`, {
                          state: { deleted: { ids: [s.id], name: s.filename } },
                        }),
                    })
                  }
                >
                  Delete
                </button>
              </PageHead>
              {s.hidden && (
                <div className="notice warn small" style={{ marginBottom: 16 }}>
                  {s.archived ? "This file is archived" : "This file is in an archived folder"}: hidden from the library and from search.
                  Your assistant can still read the parts it already cited.
                </div>
              )}
              {(archive.error || remove.error) && <ErrorNote error={archive.error ?? remove.error} />}
              {s.origin === "web" && (
                <div style={{ marginBottom: 16 }}>
                  <WebOrigin source={s} />
                </div>
              )}
              {s.origin === "assistant" && (
                <div className="notice small" role="note" style={{ marginBottom: 16 }}>
                  <strong>Written by your assistant, not your own notes or course material.</strong> You asked to keep
                  this document from a chat. Check it against your material before you rely on it.
                </div>
              )}
              <div className="split">
                <div className="stack">
                  {s.parse_message && <div className={s.parse_state === "failed" ? "notice bad" : "notice warn"}>{s.parse_message}</div>}
                  {(s.parse_state === "failed" || s.parse_state === "needs_attention") && s.kind !== "image" && (
                    <ReadAgain sources={[s]} compact />
                  )}
                  {body}
                </div>
                <Details s={s} />
              </div>
            </>
          );
        }}
      </Async>
    </div>
  );
}
