import type { ReactNode } from "react";
import { type LatestCalls, type ListedCall, useApi } from "../api/api";
import { CallLink, type StoryLinks } from "../CallLink";
import { ExpectedOfCall } from "../expectations/ExpectedOfCall";
import { ReadingNotes } from "../ReadingNotes";
import { Sentence } from "../Sentence";
import { TimelinessTag } from "../TimelinessTag";
import { nextStep, readable } from "../words";
import { detailsOf } from "./details";
import { EarlierQuarters } from "./EarlierQuarters";
import { headline, heaviestFirst } from "./headline";
import { LookedFor } from "./LookedFor";
import { Numbers } from "./Numbers";
import { Signals } from "./Signals";
import { Waveform } from "./Waveform";
import "./lead.css";

export interface LeadStoryProps {
  call: ListedCall;
  listing: LatestCalls;
  /** The position the numbers of `call` are for. */
  positionUsd: number;
  /** The Company's newest call when `call` is an earlier one. */
  newer?: ListedCall | null;
  links: StoryLinks;
  /** What stands between the headline and the rest of the story. */
  children?: ReactNode;
}

/** One call. All but a few details stand in the list's answer already, so the
 * story is whole before its own two requests are answered, and when they fail. */
export function LeadStory(props: LeadStoryProps) {
  const { call, listing, positionUsd, newer = null, links, children } = props;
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
            {newer && (
              <p className="lead-newer">
                An earlier quarter.{" "}
                <CallLink ticker={newer.ticker} quarter={newer.fiscal_quarter} links={links}>
                  Go to the newest one, {newer.fiscal_quarter}
                </CallLink>
              </p>
            )}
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
        {children}
        <Waveform call={call} />
        <div className="band lead-body">
          {signals && (
            <div>
              {call.caution_score === 0 && <LookedFor signals={signals} listing={listing} />}
              {signals.length > 0 && <h2>What was said</h2>}
              <ReadingNotes call={call} />
              <Signals signals={signals} details={details} heading="h3" firstIsExplained />
            </div>
          )}
          <div>
            <h2>The published numbers</h2>
            <Numbers
              announcedAt={call.announced_at}
              group={call.group}
              published={call.published}
              release={call.release}
              quarter={call.fiscal_quarter}
              outlookResult={call.outlook_result}
              isCallRead={call.state === "read"}
              positionUsd={positionUsd}
              previousScore={call.previous_score}
            />
            <ExpectedOfCall ticker={call.ticker} quarter={call.fiscal_quarter} />
          </div>
        </div>
      </section>
      {/* Keyed: another call's quarters are closed at first too. */}
      <EarlierQuarters
        key={`${call.ticker} ${call.fiscal_quarter}`}
        answer={answer}
        quarter={call.fiscal_quarter}
        weights={weights}
        leadsEarlier={newer !== null}
        links={links}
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
        <TimelinessTag call={call} />
      </p>
    </div>
  );
}
