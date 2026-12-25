import type { ComingCall, Group } from "../api/api";
import { addressOfCall } from "../choices";
import { type Expectations, expectedOf } from "./useExpectations";
import { WhatCame } from "./WhatCame";

/** Every call with an entry that is no longer among the coming ones, so that none is lost from
 * view. Only the entries: a count of hits would say nothing with so few. */
export function PastExpectations({
  expectations: { calls },
  coming,
  group,
  industry,
}: {
  expectations: Expectations;
  coming: ComingCall[];
  group: Group | null;
  industry: string | null;
}) {
  const past = calls.filter(
    (one) =>
      !coming.some((call) => expectedOf([one], call)) &&
      (group === null || one.group === group) &&
      (industry === null || one.call === null || one.call.industry === industry),
  );
  if (past.length === 0) return null;
  return (
    <section className="band coming-week past-expectations" aria-labelledby="past-expectations">
      <h2 id="past-expectations">What you expected, and what came</h2>
      {past.map(({ ticker, name, group: of, fiscal_quarter, entries, call }) => (
        <article key={`${ticker} ${fiscal_quarter}`} aria-label={`${name}, ${fiscal_quarter}`}>
          <h3>
            {name}, {fiscal_quarter}
          </h3>
          <WhatCame entries={entries} call={call} />
          {call && (
            <p>
              <a href={addressOfCall(of, ticker, fiscal_quarter)}>
                Open the {fiscal_quarter} call as the lead story
              </a>
            </p>
          )}
        </article>
      ))}
    </section>
  );
}
