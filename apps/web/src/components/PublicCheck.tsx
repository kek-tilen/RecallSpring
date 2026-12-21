import type { RefObject } from "react";
import { UNSUPPORTED, type BrowserCheck } from "../browserCheck";

/**
 * The one line people see of the browser check (browserCheck.ts): nothing to solve, only that it is working. A check
 * that could not finish is offered again; the form also tries again by itself when it is sent.
 */
export function CheckLine({ check }: { check: BrowserCheck }) {
  const { state, prepare } = check;
  if (state === "unsupported") {
    return (
      <p className="notice warn small" role="status" style={{ margin: 0 }}>
        {UNSUPPORTED}
      </p>
    );
  }
  return (
    <div className={`check-line ${state}`} aria-live="polite">
      {state === "working" && (
        <>
          <span className="check-dot" aria-hidden="true" />
          Checking this browser… (about a second)
        </>
      )}
      {state === "ready" && (
        <>
          <span className="check-dot" aria-hidden="true" />
          Ready
        </>
      )}
      {state === "failed" && (
        <>
          <span className="check-dot" aria-hidden="true" />
          This check did not finish.
          <button type="button" className="btn ghost small" onClick={() => void prepare()}>
            Try again
          </button>
        </>
      )}
    </div>
  );
}

/**
 * A field people never see or reach (services/browser_check.py). Programs that fill in every field fill it in; the
 * server then answers as usual and sends nothing. Its name is not one that browsers fill in by themselves.
 */
export function Trap({ inputRef }: { inputRef: RefObject<HTMLInputElement | null> }) {
  return (
    <div className="trap" aria-hidden="true">
      <label>
        Leave this empty
        <input ref={inputRef} type="text" name="rs_extra" tabIndex={-1} autoComplete="off" defaultValue="" />
      </label>
    </div>
  );
}

/** What the trap adds to a form's body: nothing, unless it was filled in. */
export function trapped(ref: RefObject<HTMLInputElement | null>): { website?: string } {
  const value = ref.current?.value;
  return value ? { website: value } : {};
}
