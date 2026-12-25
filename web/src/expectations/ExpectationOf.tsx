import type { ComingCall } from "../api/api";
import { Sentence } from "../Sentence";
import { Entries } from "./Entries";
import { ExpectationForm } from "./ExpectationForm";
import { type Expectations, expectedOf } from "./useExpectations";

/** What the developer expects of one coming call: what is written down, and the form for more. */
export function ExpectationOf({
  call: { ticker, fiscal_quarter },
  expectations: { answer, calls, add },
}: {
  call: ComingCall;
  expectations: Expectations;
}) {
  const entries = expectedOf(calls, { ticker, fiscal_quarter })?.entries;
  return (
    <section className="expectation">
      <h4>What you expect of {fiscal_quarter}</h4>
      {answer.state === "failed" && (
        <p>
          What you wrote before could not be loaded. <Sentence text={answer.problem.text} />
        </p>
      )}
      {entries && <Entries entries={entries} isAnnounced={false} />}
      <p className="read-with">
        An entry keeps the server’s time and is never changed. To change your mind, write another:
        the last one before the results counts. One written when the results may have been out is
        late and never counts, also when this page learns of them only days later.
      </p>
      <ExpectationForm ticker={ticker} quarter={fiscal_quarter} written={add} />
    </section>
  );
}
