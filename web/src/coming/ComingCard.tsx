import { type ReactNode, useId } from "react";
import type { CallSignal, ComingCall, ComingCalls, ListedCall, PastReaction } from "../api/api";
import { heaviestFirst } from "../lead/headline";
import { shorten } from "../lead/Signals";
import { DOUBTED_TRANSCRIPT, missingThen } from "../ReadingNotes";
import { TimelinessTag } from "../TimelinessTag";
import { day } from "../time";
import { askedInWords, change, holdInWords, readable, stateInWords } from "../words";
import { ComingDetails, daysInWords, EarlierNote } from "./ComingDetails";
import { guided } from "./guided";
import { LastResult } from "./LastResult";
import { Lines } from "./Lines";
import { NO_RELEASE } from "./shown";

export interface ComingCardProps {
  call: ComingCall;
  weights: ComingCalls["weights"];
  headingId: string;
  isOpen: boolean;
  toggle: () => void;
  /** What the developer has written down so far, in a few words. */
  expectation?: string;
  /** Stands at the end of the details, and keeps what was typed in it while they are closed. */
  children?: ReactNode;
}

/** One Company, short enough to scan nine of them; what stands behind it opens below. */
export function ComingCard(props: ComingCardProps) {
  const { call, weights, headingId, isOpen, toggle, expectation, children } = props;
  const detailsId = useId();
  const { last_call, fiscal_quarter, past_reactions } = call;
  // Without a reading there is little to say, and in the season most of the page is such cards.
  const isShort = last_call?.state !== "read";
  return (
    <article
      className={isShort ? "coming-card coming-short" : "coming-card"}
      aria-labelledby={headingId}
    >
      <div className="coming-company">
        <h3 id={headingId}>{call.name}</h3>
        <p className="coming-ticker">
          {call.ticker}, {readable(call.industry)}, {fiscal_quarter}
        </p>
        {call.group === "watch" && <p className="timely">Watch group, not validated</p>}
        {expectation && <p className="coming-ticker">{expectation}</p>}
      </div>
      <dl>
        <Part name="when" label="When">
          <When call={call} isShort={isShort} />
        </Part>
        <Part
          name="last"
          label={last_call ? `Last call, ${last_call.fiscal_quarter}` : "Last call"}
        >
          {last_call ? (
            <LastCall call={last_call} weights={weights} withQuote={!isOpen} />
          ) : (
            <Lines lines={["Not known", "The quarter before is not announced either."]} />
          )}
        </Part>
        <Part
          name="guided"
          label={`Guided for ${fiscal_quarter}`}
          below={last_call && <LastResult call={last_call} />}
        >
          <Lines lines={guided(call).lines} />
        </Part>
        {/* The details have the same ones in a table, with more of each. */}
        {!(isOpen && past_reactions.length > 0) && (
          <Part name="reactions" label={reactionsLabel(past_reactions)}>
            {past_reactions.length > 0 ? (
              <Reactions reactions={past_reactions} />
            ) : (
              <Lines lines={["None known", "The prices or the announcements are not stored."]} />
            )}
          </Part>
        )}
      </dl>
      <button type="button" aria-expanded={isOpen} aria-controls={detailsId} onClick={toggle}>
        {isOpen ? "Close details" : isShort ? "Details" : "Quotes and details"}
        <span className="unseen"> of {call.name}</span>
      </button>
      <div id={detailsId} className="coming-details" hidden={!isOpen}>
        {isOpen && <ComingDetails call={call} weights={weights} />}
        {children}
      </div>
    </article>
  );
}

interface PartProps {
  name: string;
  label: string;
  children: ReactNode;
  /** More terms of the same part. */
  below?: ReactNode;
}

function Part({ name, label, children, below }: PartProps) {
  return (
    <div className={`coming-${name}`}>
      <dt>{label}</dt>
      <dd>{children}</dd>
      {below}
    </div>
  );
}

function When({
  call: { overdue, expected_on },
  isShort,
}: Pick<ComingCardProps, "call"> & { isShort: boolean }) {
  if (isShort) {
    return (
      <Lines
        lines={[`${overdue ? `${NO_RELEASE}, estimated` : "Estimated"} for ${day(expected_on)}`]}
      />
    );
  }
  const estimated = "Estimated from last year, usually within a week";
  return (
    <Lines
      lines={
        overdue ? [NO_RELEASE, `${estimated}: ${day(expected_on)}`] : [day(expected_on), estimated]
      }
    />
  );
}

function LastCall({
  call,
  weights,
  withQuote,
}: {
  call: ListedCall;
  weights: ComingCalls["weights"];
  withQuote: boolean;
}) {
  const { signals, caution_score } = call;
  if (signals === null || caution_score === null) {
    return (
      <>
        <span className="unseen">No score. </span>
        <div>
          <Lines lines={[whyUnread(call), whatWasAsked(call)].filter(Boolean)} />
        </div>
      </>
    );
  }
  const ordered = heaviestFirst(signals, weights);
  const added = ordered.filter((signal) => signal.new_in_call);
  const quote = added[0]?.evidence[0]?.quote;
  const without = missingThen(call);
  return (
    <>
      <span className={call.flagged ? "coming-score flagged" : "coming-score"}>
        {caution_score}
      </span>
      <div>
        <Lines lines={found(added, ordered.slice(added.length))} />
        {withQuote && quote && <blockquote>“{shorten(quote)}”</blockquote>}
        <p className="coming-read">
          {call.flagged && <strong>Flagged</strong>}
          <TimelinessTag call={call} short />
          {call.doubt && (
            <span>
              {DOUBTED_TRANSCRIPT}: {holdInWords(call.doubt)}
            </span>
          )}
          {without && <span>Read without the {without}</span>}
        </p>
      </div>
    </>
  );
}

/** Nothing once the transcript is stored: the answered request then found one. */
const whatWasAsked = ({ state, hold, transcript_requests }: ListedCall): string =>
  hold
    ? `The transcript of ${hold.fiscal_quarter}: ${holdInWords(hold)}`
    : state === "waiting_for_transcript" || state === "no_transcript_expected"
      ? askedInWords(transcript_requests)
      : "";

/** "Last call not read: waits for its transcript". */
function whyUnread(call: ListedCall): string {
  const { state, hold } = call;
  if (hold) return stateInWords(call);
  if (state === "older_format") return "Not shown: the reading is in an older format";
  const why = stateInWords(call);
  return `Last call not read: ${why.charAt(0).toLowerCase()}${why.slice(1)}`;
}

function found(added: CallSignal[], before: CallSignal[]): string[] {
  const [first, also] = [inWords(added), inWords(before)];
  if (first) {
    return [
      first,
      "New in that call",
      ...(also ? [`Also ${also.toLowerCase()}, already known`] : []),
    ];
  }
  return also ? [also, "Already known, not counted"] : ["No warning found in that call"];
}

/** "Guidance cut, customer delay", each kind once. */
const inWords = (signals: CallSignal[]) =>
  [...new Set(signals.map(({ kind }) => readable(kind)))]
    .map((kind, index) => (index === 0 ? kind : kind.toLowerCase()))
    .join(", ");

const hasPeersIn = (reactions: PastReaction[]) =>
  reactions.some(({ reaction_vs_peers }) => reaction_vs_peers !== null);

/** The Trading Days that all of them cover; null when they differ. */
function daysOf(reactions: PastReaction[]): number | null {
  const [days, ...others] = new Set(reactions.map(({ reaction_days }) => reaction_days));
  return days !== undefined && others.length === 0 ? days : null;
}

/** "Reactions over 1 day, own and against peers": what the bare figures under it are. */
function reactionsLabel(reactions: PastReaction[]): string {
  if (reactions.length === 0) return "Last reactions";
  const days = daysOf(reactions);
  const over = days === null ? "" : ` over ${daysInWords(days)}`;
  return `Reactions${over}, ${hasPeersIn(reactions) ? "own and against peers" : "against peers not known"}`;
}

function Reactions({ reactions }: { reactions: PastReaction[] }) {
  const hasPeers = hasPeersIn(reactions);
  const isMixed = daysOf(reactions) === null;
  return (
    <>
      <ol>
        {reactions.map(({ fiscal_quarter, reaction, reaction_vs_peers, ...past }) => (
          <li key={fiscal_quarter}>
            <strong>
              {change(reaction)}
              {past.reported_earlier && "*"}
            </strong>{" "}
            {hasPeers && (
              <span>
                <span className="unseen">against peers </span>
                {reaction_vs_peers === null ? (
                  <>
                    <span className="unseen">not known</span>
                    <i aria-hidden="true">–</i>
                  </>
                ) : (
                  change(reaction_vs_peers)
                )}
              </span>
            )}{" "}
            <span>{fiscal_quarter}</span>{" "}
            {isMixed && (
              <span className={past.reaction_days === 2 ? "stressed" : undefined}>
                {daysInWords(past.reaction_days)}
              </span>
            )}
          </li>
        ))}
      </ol>
      {reactions.some(({ reported_earlier }) => reported_earlier) && <EarlierNote />}
    </>
  );
}
