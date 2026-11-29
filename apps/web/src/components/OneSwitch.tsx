/*
 * The One at a time switch of a simulation (mockups `simulation-views` and `simulation-answering`, 2026-11-29): one
 * setting for answering and for reading a submitted simulation, remembered in this browser, off at first.
 */
const ONE_KEY = "rs.simOneAtATime";

export function readOne(): boolean {
  try {
    return localStorage.getItem(ONE_KEY) === "1";
  } catch {
    return false;
  }
}

export function writeOne(on: boolean): void {
  try {
    if (on) localStorage.setItem(ONE_KEY, "1");
    else localStorage.removeItem(ONE_KEY);
  } catch {
    /* private mode: the switch simply is not remembered */
  }
}

export function OneSwitch({ on, onChange }: { on: boolean; onChange: (on: boolean) => void }) {
  return (
    <label className="row small sim-one-switch">
      <span>One at a time</span>
      <input type="checkbox" role="switch" className="switch" checked={on} onChange={(e) => onChange(e.target.checked)} />
    </label>
  );
}
