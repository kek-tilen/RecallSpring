import { afterEach, describe, expect, it } from "vitest";
import { leaveTyping } from "./typing";

afterEach(() => {
  document.body.innerHTML = "";
});

describe("leaveTyping (B6)", () => {
  it("lets go of a focused field, so the phone closes its keyboard before the next page", () => {
    document.body.innerHTML = '<input id="u" /><button id="b">Go</button>';
    const input = document.getElementById("u") as HTMLInputElement;
    input.focus();
    expect(document.activeElement).toBe(input);
    leaveTyping();
    expect(document.activeElement).not.toBe(input);
  });

  it("leaves a focused button alone", () => {
    document.body.innerHTML = '<button id="b">Go</button>';
    const button = document.getElementById("b") as HTMLButtonElement;
    button.focus();
    leaveTyping();
    expect(document.activeElement).toBe(button);
  });
});
