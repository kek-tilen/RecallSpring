/**
 * Close the keyboard before leaving a sign-in form (B6, 2026-12-04): a phone that navigates while a field still has
 * focus (autofill, Face ID) keeps the zoom it had while typing, so Today opened slightly zoomed. Pinch-zoom is never
 * blocked; only the focused field lets go.
 */
export function leaveTyping(): void {
  const el = document.activeElement;
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) el.blur();
}
