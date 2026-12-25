import { Answered } from "./Answered";
import { useApi } from "./api/api";
import { useChoices } from "./choices";
import { LeadStory } from "./lead/LeadStory";
import { leadCall } from "./lead/leadCall";
import { AllCalls } from "./list/AllCalls";
import { Controls } from "./list/Controls";
import { Masthead } from "./Masthead";
import { ScoreMeaning } from "./ScoreMeaning";

export function App() {
  const [choices, choose] = useChoices();
  const answer = useApi("/signals/calls", {
    query: { group: choices.group, position_usd: choices.positionUsd },
  });
  const lead = answer.state === "ready" ? leadCall(answer.data.calls, choices.company) : undefined;
  return (
    <>
      <Masthead />
      <main>
        {/* The lead story brings the page's heading; without one the page still has its own. */}
        {!lead && <h1 className="unseen">Earnings signals</h1>}
        <Controls choices={choices} choose={choose} />
        <Answered answer={answer} loading="Loading the calls.">
          {({ data: listing, params }) => {
            // Not `choices.positionUsd`: these numbers may still be for the position before it.
            const positionUsd = params.query.position_usd ?? choices.positionUsd;
            return (
              <>
                {lead && <LeadStory call={lead} listing={listing} positionUsd={positionUsd} />}
                <AllCalls
                  listing={listing}
                  positionUsd={positionUsd}
                  leading={lead?.ticker ?? null}
                  choices={choices}
                  choose={choose}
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
