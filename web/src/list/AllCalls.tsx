import { useRef } from "react";
import type { Group, LatestCalls, ListedCall, Quarters } from "../api/api";
import type { StoryLinks } from "../CallLink";
import type { Choices } from "../choices";
import type { CallsAnswer } from "../lead/leadCall";
import { Sentence } from "../Sentence";
import { useNow } from "../time";
import { CallRow } from "./CallRow";
import { asCsv } from "./csv";
import { Filters } from "./Filters";
import { Notes } from "./Notes";
import { industryIn, NO_FILTER, shownCalls } from "./shown";
import "./list.css";

const LISTS: Record<Quarters, string> = {
  newest: "Newest quarter",
  read: "Every read quarter",
  flagged: "Flagged only",
};
const EMPTY: Record<Quarters, string> = {
  newest: "No call is stored here yet.",
  read: "No call is read here yet.",
  flagged: "No read call is flagged here, in any quarter.",
};

export interface AllCallsProps {
  /** The calls of the chosen list. */
  answer: CallsAnswer;
  group: Group;
  leading: ListedCall | null;
  choices: Choices;
  choose: (change: Partial<Choices>) => void;
  links: StoryLinks;
}

export function AllCalls({ answer, group, leading, choices, choose, links }: AllCallsProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  const listing = answer.state === "ready" ? answer.data : null;
  // Not `choices.positionUsd`: these numbers may still be for the position before it.
  const positionUsd =
    (answer.state === "ready" && answer.params.query?.position_usd) || choices.positionUsd;
  const calls = listing ? shownCalls(listing, choices) : [];
  const clear = () => {
    choose(NO_FILTER);
    heading.current?.focus();
  };
  const isNewest = choices.quarters === "newest";
  // The page says it above when the newest calls, on which it stands, could not be loaded.
  const problem = answer.state !== "loading" && !isNewest ? answer.problem : null;
  return (
    <section className="band all-calls" aria-labelledby="list-title">
      <div className="list-head">
        <h2 id="list-title" ref={heading} tabIndex={-1}>
          All calls
        </h2>
        <fieldset aria-label="Which calls">
          {(Object.keys(LISTS) as Quarters[]).map((quarters) => (
            <button
              key={quarters}
              type="button"
              aria-pressed={quarters === choices.quarters}
              onClick={() => choose({ quarters })}
            >
              {LISTS[quarters]}
            </button>
          ))}
        </fieldset>
        {calls.length > 0 && (
          <a
            className="download"
            download={`earnings-signals-${group}${isNewest ? "" : `-${choices.quarters}`}.csv`}
            href={`data:text/csv;charset=utf-8,${encodeURIComponent(asCsv(calls, positionUsd))}`}
          >
            Download this list as CSV
          </a>
        )}
      </div>
      {answer.state === "loading" && <p role="status">Loading this list.</p>}
      {problem && (
        <p role="alert">
          <Sentence text={problem.text} />
          {listing && " What follows is from before this choice."}
        </p>
      )}
      {listing && (
        <>
          {listing.calls.length === 0 ? (
            <p>{EMPTY[listing.quarters]}</p>
          ) : (
            <>
              <Filters listing={listing} choices={choices} choose={choose} shown={calls.length} />
              {calls.length === 0 ? (
                <div className="nothing">
                  <p>No call fits these filters.</p>
                  <button type="button" onClick={clear}>
                    Clear the filters
                  </button>
                </div>
              ) : (
                <Table
                  calls={calls}
                  weights={listing.weights}
                  leading={leading}
                  links={links}
                  showCost={choices.sort === "cost"}
                />
              )}
            </>
          )}
          <Notes
            listing={listing}
            industry={industryIn(listing, choices)}
            positionUsd={positionUsd}
          />
        </>
      )}
    </section>
  );
}

function Table({
  calls,
  leading,
  ...rest
}: {
  calls: ListedCall[];
  weights: LatestCalls["weights"];
  leading: ListedCall | null;
  links: StoryLinks;
  showCost: boolean;
}) {
  const now = useNow();
  return (
    <table aria-labelledby="list-title">
      <thead>
        <tr>
          <th scope="col">Score</th>
          <th scope="col">Company</th>
          <th scope="col">Announced, US Eastern</th>
          <th scope="col">The call</th>
          <th scope="col">Deadline</th>
          <th scope="col">Reaction</th>
        </tr>
      </thead>
      <tbody>
        {calls.map((call) => (
          <CallRow
            key={`${call.ticker} ${call.fiscal_quarter}`}
            call={call}
            leads={
              call.ticker === leading?.ticker && call.fiscal_quarter === leading.fiscal_quarter
            }
            now={now}
            {...rest}
          />
        ))}
      </tbody>
    </table>
  );
}
