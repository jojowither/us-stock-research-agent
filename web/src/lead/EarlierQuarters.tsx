import type { Answer, CompanyCall, LatestCalls } from "../api/api";
import { Sentence } from "../Sentence";
import { day, newYorkDate } from "../time";
import { heaviestFirst } from "./headline";
import { Numbers } from "./Numbers";
import { ReadWith, Signals } from "./Signals";

export interface EarlierQuartersProps {
  answer: Answer<"/signals/calls/{ticker}">;
  /** The fiscal quarter of the lead story, which is not an earlier one. */
  newest: string;
  weights: LatestCalls["weights"];
}

/** The Company's other read calls. Closed, it is one line whatever the answer is, so that the
 * list below does not move. */
export function EarlierQuarters({ answer, newest, weights }: EarlierQuartersProps) {
  const calls =
    answer.state === "ready" ? answer.data.filter((call) => call.fiscal_quarter !== newest) : [];
  const problem = answer.state === "loading" ? null : answer.problem;
  const count =
    answer.state === "loading"
      ? "Loading"
      : problem
        ? "Could not be loaded"
        : calls.length === 0
          ? "None read"
          : `${calls.length} read`;
  return (
    <details className="band earlier">
      <summary>
        <h2>Earlier fiscal quarters</h2>
        <span>{count}</span>
      </summary>
      {problem && (
        <p>
          <Sentence text={problem.text} />
        </p>
      )}
      {answer.state === "ready" && !problem && calls.length === 0 && (
        <p>No earlier call has been read.</p>
      )}
      {answer.state === "ready" &&
        calls.map((call) => (
          <Quarter
            key={call.fiscal_quarter}
            call={call}
            weights={weights}
            // The API's own default when the page did not name a position.
            positionUsd={answer.params.query?.position_usd ?? 1_000_000}
          />
        ))}
    </details>
  );
}

function Quarter({
  call,
  weights,
  positionUsd,
}: {
  call: CompanyCall;
  weights: LatestCalls["weights"];
  positionUsd: number;
}) {
  const announced = call.announced_at ? day(newYorkDate(call.announced_at)) : "not known";
  return (
    <details className="quarter">
      <summary>
        <h3>{call.fiscal_quarter}</h3>
        <span>Announced {announced}</span>
        <span className={call.flagged ? "flagged" : undefined}>
          Caution score {call.caution_score}
          {call.flagged && ", flagged"}
        </span>
      </summary>
      <ReadWith details={call} />
      {call.signals.length === 0 && <p>No warning was found in this call.</p>}
      <Signals
        signals={heaviestFirst(call.signals, weights)}
        earlierOutlookAsked={call.earlier_outlook_asked}
        heading="h4"
      />
      <Numbers
        announcedAt={call.announced_at}
        published={call.published}
        positionUsd={positionUsd}
        outlook={{ guidance: call.release_guidance, had_release: call.had_release }}
      />
    </details>
  );
}
