// Newer browsers give back a promise from scrollIntoView. An effect that returns it makes React call it as its clean-up
// and the whole page fails, so every test runs with that behaviour (2026-12-19).
Element.prototype.scrollIntoView = () => Promise.resolve() as unknown as void;
