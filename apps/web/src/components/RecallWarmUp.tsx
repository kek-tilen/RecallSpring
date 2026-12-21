import { useRef, useState } from "react";

/**
 * Twenty seconds of recall while the code for a new account arrives (2026-12-21). It shows what RecallSpring is
 * about by doing it once: read three ideas, then name one from its meaning. Optional, without a timer; nothing is
 * saved and it never decides anything. The ideas are fixed text, not written by a model.
 */
export const IDEAS: readonly (readonly [string, string])[] = [
  ["Spacing", "Coming back to something after a gap, not all at once."],
  ["Retrieval", "Bringing it back from memory instead of reading it again."],
  ["Interleaving", "Mixing kinds of problems instead of one kind in a row."],
  ["Elaboration", "Explaining how and why it works, in your own words."],
  ["Concrete examples", "Tying an abstract idea to a case you can picture."],
  ["Dual coding", "Pairing words with a diagram, a timeline or a picture."],
  ["Feedback", "Checking your answer right after you try, to fix what was wrong."],
  ["Desirable difficulty", "Practice that feels harder now but stays with you longer."],
  ["Pretesting", "Trying to answer a question before you have learned it."],
  ["Chunking", "Grouping many small pieces into a few meaningful units."],
];

interface Round {
  shown: number[]; // three indexes into IDEAS
  asked: number; // which of them is described
}

function pick(random: () => number, before?: Round): Round {
  const all = IDEAS.map((_, i) => i);
  for (let i = all.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [all[i], all[j]] = [all[j]!, all[i]!];
  }
  const shown = all.slice(0, 3);
  let asked = shown[Math.floor(random() * 3)]!;
  if (before && asked === before.asked) asked = shown.find((i) => i !== before.asked)!; // a new one each time
  return { shown, asked };
}

type Step = "read" | "ask" | "done" | "skipped";

export function RecallWarmUp({ random = Math.random }: { random?: () => number }) {
  const [round, setRound] = useState(() => pick(random));
  const [step, setStep] = useState<Step>("read");
  const [answer, setAnswer] = useState<number | null>(null);
  const question = useRef<HTMLParagraphElement>(null);
  const start = useRef<HTMLButtonElement>(null);

  function again() {
    setRound((r) => pick(random, r));
    setAnswer(null);
    setStep("read");
    requestAnimationFrame(() => start.current?.focus());
  }
  function ask() {
    setStep("ask");
    requestAnimationFrame(() => question.current?.focus());
  }

  if (step === "skipped") {
    return (
      <section className="warm-up" aria-label="Recall warm-up">
        <div className="warm-up-head">
          <span>Recall warm-up skipped.</span>
          <button type="button" className="btn ghost small" onClick={again}>
            Try it after all
          </button>
        </div>
      </section>
    );
  }
  const [name, meaning] = IDEAS[round.asked]!;
  const right = answer === round.asked;
  return (
    <section className="warm-up" aria-labelledby="warm-up-title">
      <div className="warm-up-head">
        <strong id="warm-up-title">
          {step === "read" && "While the code arrives: try 20 seconds of recall"}
          {step === "ask" && "Which idea was this?"}
          {step === "done" && (right ? `Right: ${name.toLowerCase()}.` : `It was ${name.toLowerCase()}.`)}
        </strong>
        {step !== "done" && (
          <button type="button" className="btn ghost small" onClick={() => setStep("skipped")}>
            Skip
          </button>
        )}
      </div>
      {step === "read" && (
        <>
          <ul className="warm-up-cards">
            {round.shown.map((i) => (
              <li key={i} className="warm-up-card">
                <strong>{IDEAS[i]![0]}</strong>
                <span>{IDEAS[i]![1]}</span>
              </li>
            ))}
          </ul>
          <div>
            <button ref={start} type="button" className="btn" onClick={ask}>
              I&apos;ve read them
            </button>
          </div>
        </>
      )}
      {step === "ask" && (
        <>
          <p ref={question} tabIndex={-1} className="warm-up-question">
            “{meaning}”
          </p>
          <div className="warm-up-picks" role="group" aria-label="Your answer">
            {round.shown.map((i) => (
              <button
                key={i}
                type="button"
                className="warm-up-pick"
                onClick={() => {
                  setAnswer(i);
                  setStep("done");
                }}
              >
                {IDEAS[i]![0]}
              </button>
            ))}
          </div>
        </>
      )}
      {step === "done" && (
        <div aria-live="polite" className="stack" style={{ gap: 8 }}>
          <ul className="warm-up-picks" aria-label="The three ideas">
            {round.shown.map((i) => (
              <li key={i} className={`warm-up-pick ${i === round.asked ? "right" : i === answer ? "wrong" : ""}`}>
                {IDEAS[i]![0]}
                {i === round.asked && <span className="sr-only"> (the answer)</span>}
                {i === answer && i !== round.asked && <span className="sr-only"> (your answer)</span>}
              </li>
            ))}
          </ul>
          <p className="small" style={{ margin: 0 }}>
            {right ? "You just did it" : "Trying first helps even when you miss"}: remembering is what makes it stick.{" "}
            <strong className="warm-up-plan">RecallSpring plans this for you</strong> after every study session.
          </p>
          <div>
            <button type="button" className="btn ghost small" onClick={again}>
              Again
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
