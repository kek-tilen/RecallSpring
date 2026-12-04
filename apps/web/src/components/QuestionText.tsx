import type { CSSProperties } from "react";
import { Markdown, MathText, parseBlocks } from "./Markdown";

/**
 * A question from an assistant (2026-12-04). Plain text stays exactly as before (inline bold, code and formulas,
 * line breaks kept). When it holds Markdown blocks (a fenced code block such as ```xml, a list, a table, a heading
 * or a quote) it is drawn with the same safe Markdown as the chat: React elements only, never HTML, scripts or
 * pictures from the web.
 */
export function richQuestion(text: string): boolean {
  return parseBlocks(text).some((b) => b.kind !== "p" && b.kind !== "math");
}

/** The question has a code block: its answer box opens in Code (2026-12-04). */
export function hasCodeBlock(text: string): boolean {
  return parseBlocks(text).some((b) => b.kind === "code");
}

export function QuestionText({
  text,
  className,
  style,
  id,
}: {
  text: string;
  className?: string;
  style?: CSSProperties;
  id?: string;
}) {
  if (!richQuestion(text)) {
    return (
      <div id={id} className={["pre", className].filter(Boolean).join(" ")} style={style}>
        <MathText text={text} />
      </div>
    );
  }
  return (
    <div id={id} className={["q-md", className].filter(Boolean).join(" ")} style={style}>
      <Markdown text={text} source="the question" />
    </div>
  );
}
