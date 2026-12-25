import { Answered } from "./Answered";
import { useApi } from "./api/api";
import { useChoices } from "./choices";
import { LeadStory } from "./lead/LeadStory";
import { leadCall } from "./lead/leadCall";
import { AllCalls } from "./list/AllCalls";
import { Masthead } from "./Masthead";
import { ScoreMeaning } from "./ScoreMeaning";

export function App() {
  const [choices, choose] = useChoices();
  const answer = useApi("/signals/calls", {
    query: { group: choices.group, position_usd: choices.positionUsd },
  });
  return (
    <>
      <Masthead />
      <main>
        <Answered answer={answer} loading="Loading the calls.">
          {({ data: listing, params }) => {
            const lead = leadCall(listing.calls, choices.company);
            // Not `choices.positionUsd`: while a new position loads, the numbers are the old one's.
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
