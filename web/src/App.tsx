import { useEffect, useRef } from "react";
import { Answered } from "./Answered";
import type { StoryLinks } from "./CallLink";
import { addressOf, useChoices } from "./choices";
import { goTo } from "./goTo";
import { FlaggedStrip } from "./lead/FlaggedStrip";
import { LeadStory } from "./lead/LeadStory";
import { findLead } from "./lead/leadCall";
import { NoStory } from "./lead/NoStory";
import { AllCalls } from "./list/AllCalls";
import { Controls } from "./list/Controls";
import { useListings } from "./listings";
import { Masthead } from "./Masthead";
import { ScoreMeaning } from "./ScoreMeaning";

export function App() {
  const [choices, choose] = useChoices();
  const { newest, listings } = useListings(choices);
  // While another group is on its way, the address says nothing about the calls that still stand.
  const group = listings?.newest.data.group;
  const named = group === choices.group ? choices : { company: null, quarter: null };
  const lead = listings && findLead(named, listings);

  const chosenHere = useRef(false);
  // After each render, since the story of the chosen call is only there then.
  useEffect(() => {
    if (!chosenHere.current || !lead || lead.state === "looking") return;
    chosenHere.current = false;
    goTo("lead-title");
  });
  // While another group is on its way, a call chosen from the old lists goes back to its group.
  const of = (company: string, quarter: string) => ({
    ...(group && { group }),
    company,
    quarter,
  });
  const links: StoryLinks = {
    address: (ticker, quarter) => addressOf({ ...choices, ...of(ticker, quarter) }),
    open: (ticker, quarter) => {
      chosenHere.current = true;
      choose(of(ticker, quarter));
    },
  };
  return (
    <>
      <Masthead />
      <main>
        {/* The lead story brings the page's heading; without one the page still has its own. */}
        {(!lead || lead.state === "none") && <h1 className="unseen">Earnings signals</h1>}
        <Controls choices={choices} choose={choose} />
        <Answered answer={newest} loading="Loading the calls.">
          {({ data: listing }) => {
            if (!listings || !lead) return null;
            const strip = (
              <FlaggedStrip
                answer={listings.flagged}
                leading={lead.state === "call" ? lead.call : null}
                links={links}
                showAll={() => {
                  choose({ quarters: "flagged" });
                  goTo("list-title");
                }}
              />
            );
            return (
              <>
                {lead.state === "call" && (
                  <LeadStory
                    call={lead.call}
                    listing={listing}
                    // Not `choices.positionUsd`: the numbers may still be for the one before it.
                    positionUsd={lead.positionUsd ?? choices.positionUsd}
                    newer={lead.newer}
                    links={links}
                  >
                    {strip}
                  </LeadStory>
                )}
                {lead.state !== "call" && lead.state !== "none" && (
                  <NoStory lead={lead} group={listing.group} choices={choices} />
                )}
                {lead.state !== "call" && strip}
                <AllCalls
                  answer={listings[choices.quarters]}
                  group={listing.group}
                  leading={lead.state === "call" ? lead.call : null}
                  choices={choices}
                  choose={choose}
                  links={links}
                />
                <ScoreMeaning weights={listing.weights} flag_score={listing.flag_score} />
              </>
            );
          }}
        </Answered>
      </main>
    </>
  );
}
