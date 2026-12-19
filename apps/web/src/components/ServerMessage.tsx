import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { get, request } from "../api";
import { dateTime, plural } from "../format";
import type { ServerMessage, ServerMessageState } from "../types";
import { Async, ErrorNote } from "./ui";
import "./ServerMessage.css";

/**
 * The operator's message to everybody on this server (services/server_message.py, 2026-12-19): written in Settings ›
 * Server after an outage or before planned work, shown on Today until each one closes it. Plain text.
 */

const KEY = ["server", "message"] as const;
const DAYS = [1, 3, 7, 14, 30];
const STARTS = {
  outage: {
    label: "After an outage",
    title: "RecallSpring was not available",
    text: "RecallSpring did not answer on [day] from [start] to [end]. What you had saved before is still here. We are sorry for the interruption.",
  },
  planned: {
    label: "Planned work",
    title: "RecallSpring will not be available for a short time",
    text: "On [day] from [start] to about [end] we are working on the server, and RecallSpring will not answer. Please save your answers before that.",
  },
} as const;
const BLANKS = /\[(day|start|end)\]/;

export function MessageToLearners() {
  const q = useQuery({ queryKey: KEY, queryFn: () => get<ServerMessageState>("/server/message") });
  return <Async q={q}>{(s) => <Message s={s} />}</Async>;
}

function Message({ s }: { s: ServerMessageState }) {
  const qc = useQueryClient();
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [days, setDays] = useState(7);
  const [writing, setWriting] = useState(false);
  const done = (next: ServerMessageState) => {
    qc.setQueryData(KEY, next);
    void qc.invalidateQueries({ queryKey: ["dashboard"] });
  };
  const show = useMutation({
    mutationFn: () => request<ServerMessageState>("/server/message", { method: "POST", json: { title, text, days } }),
    onSuccess: (next) => {
      done(next);
      setWriting(false);
      setTitle("");
      setText("");
    },
  });
  const takeBack = useMutation({ mutationFn: () => request<ServerMessageState>("/server/message/take-back", { method: "POST" }), onSuccess: done });
  const m = s.message && !s.message.ended ? s.message : null;

  if (m && !writing) {
    return (
      <div className="stack">
        <p className="small muted" style={{ margin: 0 }}>
          On everybody&apos;s Today until {dateTime(m.until)}. {m.closed_by} of {plural(s.learners, "learner")} closed it.
        </p>
        <div className="notice small server-message">
          <strong>{m.title}</strong>
          <p>{m.text}</p>
        </div>
        {takeBack.error && <ErrorNote error={takeBack.error} />}
        <div className="row">
          <button type="button" className="btn small danger" disabled={takeBack.isPending} onClick={() => takeBack.mutate()}>
            {takeBack.isPending ? "Taking it back…" : "Take it back"}
          </button>
          <button
            type="button"
            className="btn small"
            onClick={() => {
              setTitle(m.title);
              setText(m.text);
              setWriting(true);
            }}
          >
            Write a new one
          </button>
        </div>
      </div>
    );
  }
  const blanks = BLANKS.test(title) || BLANKS.test(text);
  return (
    <form
      className="stack"
      aria-label="Message to learners"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        if (!blanks && !show.isPending) show.mutate();
      }}
    >
      <p className="small muted" style={{ margin: 0 }}>
        Shown on everybody&apos;s Today until they close it, for example after an outage. {m ? "It takes the place of the message that is there now." : "One message at a time; assistants do not get it."}
      </p>
      <div className="row" role="group" aria-label="Start from">
        {Object.values(STARTS).map((start) => (
          <button
            key={start.label}
            type="button"
            className="btn small"
            onClick={() => {
              setTitle(start.title);
              setText(start.text);
            }}
          >
            {start.label}
          </button>
        ))}
      </div>
      <label className="field">
        Title
        <input type="text" value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)} required />
      </label>
      <label className="field">
        Message
        <textarea value={text} maxLength={1000} rows={5} onChange={(e) => setText(e.target.value)} required />
      </label>
      <label className="field server-message-days">
        Show it for
        <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
          {DAYS.map((d) => (
            <option key={d} value={d}>
              {plural(d, "day")}
            </option>
          ))}
        </select>
      </label>
      {show.error && <ErrorNote error={show.error} />}
      <div className="row">
        <button type="submit" className="btn primary small" disabled={show.isPending || blanks || !title.trim() || !text.trim()}>
          {show.isPending ? "Showing…" : "Show to learners"}
        </button>
        {m && (
          <button type="button" className="btn small" onClick={() => setWriting(false)}>
            Cancel
          </button>
        )}
        <span className="tiny muted" role="status">
          {blanks ? "Fill in the parts in [brackets] first." : plural(s.learners, "learner")}
        </span>
      </div>
    </form>
  );
}

/** Today: above everything else, also when "Today in detail" is hidden. */
export function ServerMessageNotice({ m }: { m: ServerMessage }) {
  const qc = useQueryClient();
  const close = useMutation({
    mutationFn: () => request("/server-message/close", { method: "POST", json: { id: m.id } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["dashboard"] }),
  });
  return (
    <section className="home-notices" aria-label="From the operator">
      <div className="notice small server-message">
        <strong>{m.title}</strong>
        <p>{m.text}</p>
        {close.error && <ErrorNote error={close.error} />}
        <div className="home-notice-actions">
          <button type="button" className="btn small" disabled={close.isPending || close.isSuccess} onClick={() => close.mutate()}>
            Close
          </button>
          <span className="tiny muted">From the operator of this server · {dateTime(m.created_at)}</span>
        </div>
      </div>
    </section>
  );
}
