import { type LatestCalls, type ListedCall, useApi } from "../api/api";
import { Sentence } from "../Sentence";
import { nextStep, readable } from "../words";
import { detailsOf } from "./details";
import { EarlierQuarters } from "./EarlierQuarters";
import { headline, heaviestFirst } from "./headline";
import { Numbers } from "./Numbers";
import { ReadWith, Signals } from "./Signals";
import { Waveform } from "./Waveform";
import "./lead.css";

export interface LeadStoryProps {
  call: ListedCall;
  listing: LatestCalls;
  /** The position the numbers of `call` are for. */
  positionUsd: number;
}

/** One Company's newest call. All but a few details stand in the list's answer already, so the
 * story is whole before its own two requests are answered, and when they fail. */
export function LeadStory({ call, listing, positionUsd }: LeadStoryProps) {
  const { weights, flag_score } = listing;
  const answer = useApi("/signals/calls/{ticker}", {
    path: { ticker: call.ticker },
    query: { position_usd: positionUsd },
  });
  const details = detailsOf(answer, call.fiscal_quarter);
  const next = nextStep(call);
  const signals = call.signals && heaviestFirst(call.signals, weights);
  return (
    <>
      <section className="lead" aria-labelledby="lead-company lead-title">
        {call.group === "watch" && <NotValidated />}
        <div className="band lead-opening">
          <div className="lead-words">
            <p className="lead-company">
              <strong id="lead-company">
                {call.name} ({call.ticker})
              </strong>{" "}
              <span>
                {readable(call.industry)}, {call.fiscal_quarter}
              </span>
            </p>
            <h1 id="lead-title">{headline(call, weights)}</h1>
            <p className="lead-standfirst">
              {/* A model's words are shown exactly, never through Sentence. */}
              {next ? (
                <Sentence text={next} />
              ) : (
                (signals?.[0]?.explanation ??
                "No warning was found in this call, so there is no quote to show.")
              )}
            </p>
          </div>
          <Score call={call} flagScore={flag_score} />
        </div>
        <Waveform call={call} />
        <div className="band lead-body">
          {signals && (
            <div>
              {signals.length > 0 && <h2>What was said</h2>}
              <ReadWith details={details} />
              <Signals signals={signals} details={details} heading="h3" firstIsExplained />
            </div>
          )}
          <div>
            <h2>The published numbers</h2>
            <Numbers
              announcedAt={call.announced_at}
              published={call.published}
              positionUsd={positionUsd}
              previousScore={call.previous_score}
              outlook={call.state === "read" ? details : undefined}
            />
          </div>
        </div>
      </section>
      {/* Keyed: another Company's quarters are closed at first too. */}
      <EarlierQuarters
        key={call.ticker}
        answer={answer}
        newest={call.fiscal_quarter}
        weights={weights}
      />
    </>
  );
}

function NotValidated() {
  return (
    <p className="band lead-notice" role="note">
      <strong>Signals for the watch group are not validated.</strong> These signals have not been
      tested against later share prices, and the validation page does not cover these companies.
    </p>
  );
}

function Score({ call, flagScore }: { call: ListedCall; flagScore: number }) {
  if (call.caution_score === null) {
    return (
      <div className="lead-score">
        <div className="lead-score-number lead-score-none" aria-hidden="true">
          –
        </div>
        <p>No score yet</p>
      </div>
    );
  }
  return (
    <div className="lead-score">
      <div className={call.flagged ? "lead-score-number flagged" : "lead-score-number"}>
        {call.caution_score}
      </div>
      <p>
        <strong>Caution score.</strong>
        <span>
          {call.flagged
            ? `Flagged: it is ${flagScore} or more.`
            : `Not flagged: it is below ${flagScore}.`}
        </span>
      </p>
    </div>
  );
}
