import type { LatestCalls, ListedCall } from "../api/api";
import { CallLink, type StoryLinks } from "../CallLink";
import { DOUBTED_TRANSCRIPT } from "../ReadingNotes";
import { Sentence } from "../Sentence";
import { TimelinessTag } from "../TimelinessTag";
import { day, newYorkDate } from "../time";
import { GROUPS, readable } from "../words";
import { heaviestFirst } from "./headline";
import type { CallsAnswer } from "./leadCall";
import "./strip.css";

const MOST = 5;

export interface FlaggedStripProps {
  /** The group's flagged calls of every quarter, newest first. */
  answer: CallsAnswer;
  leading: ListedCall | null;
  links: StoryLinks;
  /** Shows all of them in the list below. */
  showAll: () => void;
}

/** The newest flagged calls of any quarter, so that a warning stays on the front page after its
 * Company's next announcement. */
export function FlaggedStrip({ answer, leading, links, showAll }: FlaggedStripProps) {
  return (
    <section className="band strip" aria-labelledby="strip-title">
      <h2 id="strip-title">Newest flagged calls</h2>
      {answer.state === "loading" && <p>Loading the flagged calls.</p>}
      {answer.state !== "loading" && answer.problem && (
        <p>
          The flagged calls could not be loaded. <Sentence text={answer.problem.text} />
        </p>
      )}
      {answer.state === "ready" &&
        (answer.data.calls.length === 0 ? (
          <p>No read call of the {GROUPS[answer.data.group]} is flagged, in any quarter.</p>
        ) : (
          <>
            <ol>
              {answer.data.calls.slice(0, MOST).map((call) => (
                <li key={`${call.ticker} ${call.fiscal_quarter}`}>
                  <span className="strip-score">
                    <span className="unseen">Caution score </span>
                    {call.caution_score}
                  </span>
                  <div>
                    <CallLink
                      ticker={call.ticker}
                      quarter={call.fiscal_quarter}
                      links={links}
                      leads={
                        call.ticker === leading?.ticker &&
                        call.fiscal_quarter === leading.fiscal_quarter
                      }
                    >
                      {call.name}
                      {/* A Company can stand here twice. */}
                      <span className="unseen">, {call.fiscal_quarter}</span>
                    </CallLink>
                    <p>
                      {call.ticker} {call.fiscal_quarter},{" "}
                      <span className="unseen">announced </span>
                      {call.announced_at === null
                        ? "not known"
                        : day(newYorkDate(call.announced_at))}
                    </p>
                    {call.next_score != null && (
                      <p>
                        Next quarter: {call.next_score}
                        {call.next_flagged && ", flagged"}
                      </p>
                    )}
                    {call.doubt && <p>{DOUBTED_TRANSCRIPT}</p>}
                    <p className="strip-why">
                      <span>{why(call, answer.data.weights)}</span>
                      <TimelinessTag call={call} short />
                    </p>
                  </div>
                </li>
              ))}
            </ol>
            {answer.data.calls.length > MOST && (
              <button type="button" onClick={showAll}>
                All {answer.data.calls.length} flagged calls
              </button>
            )}
          </>
        ))}
    </section>
  );
}

/** The warning that weighs most. What flags a call is always new in it. */
function why({ signals }: ListedCall, weights: LatestCalls["weights"]): string {
  const heaviest = heaviestFirst(signals ?? [], weights)[0];
  return heaviest ? readable(heaviest.kind) : "";
}
