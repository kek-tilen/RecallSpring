// Entry of the math script inlined into the MCP forms (npm run build:mcp-math; ADR-012).
import { renderMathText } from "./components/mathDom";
import { codeBox, hasCode, renderQuestion } from "./components/questionDom";

(globalThis as unknown as { RecallSpringMath: unknown }).RecallSpringMath = {
  render: renderMathText,
  // 2026-12-04: questions with Markdown (code blocks, lists, tables) and the code answer box
  renderQuestion,
  hasCode,
  codeBox,
};
