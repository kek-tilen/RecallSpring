import { useRef, useState, type KeyboardEvent } from "react";
import { hasCodeBlock } from "./QuestionText";

const INDENT = "  ";

/**
 * Text or Code for an open answer (2026-12-04). Code is a monospace box where Tab indents and Shift+Tab takes the
 * indent back; Esc then Tab leaves the box (keyboard users are never trapped). The answer is saved exactly as typed
 * either way; only the box changes. It starts in Code when the question has a code block.
 */
export function useCodeAnswer(prompt: string, setText: (text: string) => void) {
  const [code, setCode] = useState(() => hasCodeBlock(prompt));
  const escaped = useRef(false);

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (!code) return;
    if (e.key === "Escape") {
      escaped.current = true;
      return;
    }
    if (e.key !== "Tab" || e.ctrlKey || e.altKey || e.metaKey) {
      escaped.current = false;
      return;
    }
    if (escaped.current) {
      escaped.current = false;
      return; // Tab moves on, as usual
    }
    e.preventDefault();
    const box = e.currentTarget;
    const { value, selectionStart: start, selectionEnd: end } = box;
    const next = e.shiftKey ? outdent(value, start, end) : indent(value, start, end);
    setText(next.value);
    // after React wrote the new value
    requestAnimationFrame(() => box.setSelectionRange(next.start, next.end));
  }

  return { code, setCode, onKeyDown, className: code ? "code-answer" : undefined, spellCheck: code ? false : undefined };
}

type Edit = { value: string; start: number; end: number };

function lineStart(value: string, at: number): number {
  return value.lastIndexOf("\n", at - 1) + 1;
}

export function indent(value: string, start: number, end: number): Edit {
  if (start === end || !value.slice(start, end).includes("\n")) {
    return { value: value.slice(0, start) + INDENT + value.slice(end), start: start + INDENT.length, end: start + INDENT.length };
  }
  const from = lineStart(value, start);
  const lines = value.slice(from, end).split("\n");
  const block = lines.map((l) => INDENT + l).join("\n");
  return { value: value.slice(0, from) + block + value.slice(end), start: start + INDENT.length, end: from + block.length };
}

export function outdent(value: string, start: number, end: number): Edit {
  const from = lineStart(value, start);
  const lines = value.slice(from, end).split("\n");
  let removedFirst = 0;
  const block = lines
    .map((l, i) => {
      const n = l.startsWith(INDENT) ? INDENT.length : l.startsWith(" ") || l.startsWith("\t") ? 1 : 0;
      if (i === 0) removedFirst = n;
      return l.slice(n);
    })
    .join("\n");
  const removed = end - from - block.length;
  return {
    value: value.slice(0, from) + block + value.slice(end),
    start: Math.max(from, start - removedFirst),
    end: Math.max(from, end - removed),
  };
}

/** The Text | Code switch above an answer box. */
export function CodeToggle({ code, onChange }: { code: boolean; onChange: (code: boolean) => void }) {
  return (
    <span className="answer-kind" role="group" aria-label="Answer as">
      <button type="button" aria-pressed={!code} onClick={() => onChange(false)}>
        Text
      </button>
      <button type="button" aria-pressed={code} onClick={() => onChange(true)}>
        Code
      </button>
    </span>
  );
}

export function CodeHint({ code }: { code: boolean }) {
  return code ? <span className="hint tiny muted">Code: Tab indents, Shift+Tab takes it back, Esc then Tab leaves the box.</span> : null;
}
