import type { LatestCalls } from "./api/api";
import { readable } from "./words";
import "./score-meaning.css";

/** What the Caution Score is made of, and what it is not. */
export function ScoreMeaning({ weights, flag_score }: Pick<LatestCalls, "weights" | "flag_score">) {
  return (
    <section className="band score-meaning" aria-labelledby="score-title">
      <h2 id="score-title">What the number means</h2>
      <div>
        <p>
          The caution score adds up the warnings management gave in the call that were in neither
          the earnings release nor the previous call. Each kind counts once, with its own weight:
        </p>
        <dl>
          {Object.entries(weights).map(([kind, weight]) => (
            <div key={kind}>
              <dt>{readable(kind)}</dt>
              <dd>{weight}</dd>
            </div>
          ))}
        </dl>
        <p>A company is flagged at {flag_score} or more.</p>
        <p>
          A model reads each call and quotes the words behind every signal. It never sees a price
          and never gives a score. The score is not a price forecast and not investment advice.
        </p>
        <p>
          As long as few calls have been measured, the validation page cannot tell whether the score
          helps.
        </p>
      </div>
    </section>
  );
}
