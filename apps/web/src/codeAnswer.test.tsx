import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { CodeHint, CodeToggle, indent, outdent, useCodeAnswer } from "./components/CodeAnswer";
import { QuestionText, hasCodeBlock, richQuestion } from "./components/QuestionText";

// Questions with Markdown and the Code answer box (2026-12-04).

afterEach(cleanup);

const XSD = "Write an XSD for this XML:\n\n```xml\n<student id=\"1\">\n  <name>Ana</name>\n</student>\n```\n\n- `id` is **required**\n- <script>alert(1)</script>";

describe("Questions with Markdown", () => {
  it("keeps a plain question as before and draws code, lists and bold from Markdown", () => {
    expect(richQuestion("What is osmosis?\nExplain briefly.")).toBe(false);
    expect(richQuestion(XSD)).toBe(true);
    expect(hasCodeBlock(XSD)).toBe(true);
    const { container } = render(<QuestionText text={XSD} />);
    expect(screen.getByLabelText("xml code").textContent).toBe('<student id="1">\n  <name>Ana</name>\n</student>');
    expect(screen.getByText("required").tagName).toBe("STRONG");
    expect(screen.getByText("id").tagName).toBe("CODE");
    // HTML from the model is shown as text, never run
    expect(container.querySelector("script")).toBeNull();
    expect(container.textContent).toContain("<script>alert(1)</script>");
  });

  it("never shows a picture from the web", () => {
    const { container } = render(<QuestionText text={"- see ![x](https://example.com/x.png)"} />);
    expect(container.querySelector("img")).toBeNull();
  });
});

function Box({ prompt }: { prompt: string }) {
  const [text, setText] = useState("");
  const code = useCodeAnswer(prompt, setText);
  return (
    <>
      <CodeToggle code={code.code} onChange={code.setCode} />
      <textarea aria-label="Answer" value={text} className={code.className} onChange={(e) => setText(e.target.value)} onKeyDown={code.onKeyDown} />
      <CodeHint code={code.code} />
    </>
  );
}

describe("The Code answer box", () => {
  it("starts in Code for a question with a code block, and Tab indents there", () => {
    render(<Box prompt={XSD} />);
    expect(screen.getByRole("button", { name: "Code" }).getAttribute("aria-pressed")).toBe("true");
    const box = screen.getByLabelText("Answer") as HTMLTextAreaElement;
    expect(box.className).toBe("code-answer");
    fireEvent.change(box, { target: { value: "<a>" } });
    box.setSelectionRange(0, 0);
    fireEvent.keyDown(box, { key: "Tab" });
    expect(box.value).toBe("  <a>");
    // Esc then Tab leaves the box: the key is not taken
    fireEvent.keyDown(box, { key: "Escape" });
    const ev = new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true });
    box.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(false);
    expect(box.value).toBe("  <a>");
  });

  it("is Text for other questions, where Tab moves on", () => {
    render(<Box prompt="What is osmosis?" />);
    expect(screen.getByRole("button", { name: "Text" }).getAttribute("aria-pressed")).toBe("true");
    const box = screen.getByLabelText("Answer") as HTMLTextAreaElement;
    const ev = new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true });
    box.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Code" }));
    expect(screen.getByText(/Tab indents/)).toBeTruthy();
  });

  it("indents and outdents every selected line", () => {
    const v = "a\nb\nc";
    const i = indent(v, 0, 3);
    expect(i.value).toBe("  a\n  b\nc");
    const o = outdent(i.value, 0, i.end);
    expect(o.value).toBe(v);
    expect(indent("ab", 1, 1)).toEqual({ value: "a  b", start: 3, end: 3 });
  });
});
