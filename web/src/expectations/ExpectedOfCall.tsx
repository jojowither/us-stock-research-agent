import { useApi } from "../api/api";
import { Sentence } from "../Sentence";
import { expectedOf } from "./useExpectations";
import { WhatCame } from "./WhatCame";

/** On the page of a call: what the developer expected of it. Nothing without an entry. */
export function ExpectedOfCall({ ticker, quarter }: { ticker: string; quarter: string }) {
  const answer = useApi("/signals/expectations", {});
  if (answer.state === "loading") return null;
  if (answer.state === "failed") {
    return (
      <p className="read-with">
        What you expected could not be loaded. <Sentence text={answer.problem.text} />
      </p>
    );
  }
  const found = expectedOf(answer.data.calls, { ticker, fiscal_quarter: quarter });
  return (
    found && (
      <section className="expected-of-call" aria-label="What you expected">
        <h2>What you expected</h2>
        <WhatCame entries={found.entries} call={found.call} />
      </section>
    )
  );
}
