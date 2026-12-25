import { useEffect, useRef } from "react";
import type { LatestCalls } from "../api/api";
import { addressOf, type Choices } from "../choices";
import { useNow } from "../time";
import { GROUPS } from "../words";
import { CallRow } from "./CallRow";
import { asCsv } from "./csv";
import { Filters } from "./Filters";
import { Notes } from "./Notes";
import { industryIn, NO_FILTER, shownCalls } from "./shown";
import "./list.css";

export interface AllCallsProps {
  listing: LatestCalls;
  /** The position the numbers in `listing` are for. */
  positionUsd: number;
  /** The ticker of the lead story; null when there is no call. */
  leading: string | null;
  choices: Choices;
  choose: (change: Partial<Choices>) => void;
}

/** Scrolls to the lead story and moves the focus to its heading. */
function goToStory() {
  const title = document.getElementById("lead-title");
  if (title === null) return;
  title.tabIndex = -1;
  title.focus({ preventScroll: true });
  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  (title.closest("section") ?? title).scrollIntoView({ behavior: still ? "auto" : "smooth" });
}

export function AllCalls({ listing, positionUsd, leading, choices, choose }: AllCallsProps) {
  const now = useNow();
  const heading = useRef<HTMLHeadingElement>(null);
  const chosenHere = useRef(false);
  // After each render, since the story of the chosen Company is only there then.
  useEffect(() => {
    if (chosenHere.current) goToStory();
    chosenHere.current = false;
  });
  // While another group is on its way, a choice from this list goes back to its group.
  const ofThisList = { group: listing.group };
  const lead = (company: string) => {
    if (company === leading) goToStory();
    else chosenHere.current = true;
    choose({ ...ofThisList, company });
  };
  const clear = () => {
    choose(NO_FILTER);
    heading.current?.focus();
  };

  const calls = shownCalls(listing, choices);
  const { company, group } = choices;
  // While another group is on its way, this listing says nothing about its Companies.
  const isUnlisted =
    company !== null &&
    group === listing.group &&
    !listing.calls.some((call) => call.ticker === company);
  return (
    <section className="band all-calls" aria-labelledby="list-title">
      <div className="list-head">
        <h2 id="list-title" ref={heading} tabIndex={-1}>
          All calls
        </h2>
        {calls.length > 0 && (
          <a
            className="download"
            download={`earnings-signals-${listing.group}.csv`}
            href={`data:text/csv;charset=utf-8,${encodeURIComponent(asCsv(calls, positionUsd))}`}
          >
            Download this list as CSV
          </a>
        )}
      </div>
      {isUnlisted && (
        <p>
          The {GROUPS[group]} has no call of {company}
          {leading === null ? "." : ", so another company leads."}
        </p>
      )}
      {listing.calls.length === 0 ? (
        <p>No call is stored here yet.</p>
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
            <table aria-labelledby="list-title">
              <thead>
                <tr>
                  <th scope="col">Score</th>
                  <th scope="col">Company</th>
                  <th scope="col">Announced, US Eastern</th>
                  <th scope="col">The call</th>
                  <th scope="col">Deadline</th>
                  <th scope="col">Against peers</th>
                </tr>
              </thead>
              <tbody>
                {calls.map((call) => (
                  <CallRow
                    key={call.ticker}
                    call={call}
                    weights={listing.weights}
                    leads={call.ticker === leading}
                    address={addressOf({ ...choices, ...ofThisList, company: call.ticker })}
                    now={now}
                    lead={() => lead(call.ticker)}
                  />
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
      <Notes listing={listing} industry={industryIn(listing, choices)} positionUsd={positionUsd} />
    </section>
  );
}
