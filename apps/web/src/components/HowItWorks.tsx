/**
 * How RecallSpring works, in four cards (first steps, 2026-12-10): step 2 of /welcome and Guide › Getting started.
 * Text only, so it never falls out of step with the app's screens.
 */
export const HOW_IT_WORKS: { title: string; text: string }[] = [
  {
    title: "Learn it first",
    text: "Add your slides, notes or recordings. Your assistant explains the material from your sources, and never asks about what you have not studied.",
  },
  {
    title: "Say it in your own words",
    text: "A short summary or explanation. It shows what stuck, and it is your note for later.",
  },
  {
    title: "Practise",
    text: "Answer questions. Each answer is graded with the evidence from your material; when something is unsure, it says so.",
  },
  {
    title: "Reviews come by themselves",
    text: "RecallSpring decides what to review and when. Give it your exam date and the plan fits it. Nothing to manage by hand.",
  },
];

export function HowItWorks() {
  return (
    <ol className="how-it-works">
      {HOW_IT_WORKS.map((card, i) => (
        <li key={card.title} className="how-card">
          <span className="how-n" aria-hidden="true">
            {i + 1}
          </span>
          <span className="stack" style={{ gap: 4 }}>
            <strong className="how-title">{card.title}</strong>
            <span className="small">{card.text}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}
