import type { Answer, CompanyCall, HeldCall, LatestCalls } from "../api/api";
import { CallLink, type StoryLinks } from "../CallLink";
import { ReadingNotes, TranscriptNote } from "../ReadingNotes";
import { Sentence } from "../Sentence";
import { day, newYorkDate, useNow } from "../time";
import { timeliness } from "../timeliness";
import { asSentence, holdInWords } from "../words";
import { heaviestFirst } from "./headline";
import { Numbers } from "./Numbers";
import { Signals } from "./Signals";

export interface EarlierQuartersProps {
  answer: Answer<"/signals/calls/{ticker}">;
  /** The fiscal quarter of the lead story, which is not among the others. */
  quarter: string;
  weights: LatestCalls["weights"];
  /** The Company's calls whose transcript is held, which `answer` does not have. */
  held: HeldCall[];
  /** The lead story is itself an earlier quarter, so newer ones can be among the others. */
  leadsEarlier: boolean;
  links: StoryLinks;
}

/** The Company's other read calls. Closed, it is one line whatever the answer is, so that the
 * list below does not move. */
export function EarlierQuarters(props: EarlierQuartersProps) {
  const { answer, quarter, weights, leadsEarlier, links } = props;
  const held = props.held.filter(({ hold }) => hold.fiscal_quarter !== quarter);
  const calls =
    answer.state === "ready" ? answer.data.filter((call) => call.fiscal_quarter !== quarter) : [];
  const problem = answer.state === "loading" ? null : answer.problem;
  const count =
    answer.state === "loading"
      ? "Loading"
      : problem
        ? "Could not be loaded"
        : calls.length === 0
          ? "None read"
          : `${calls.length} read`;
  const heldCount = held.length > 0 ? `, ${held.length} held` : "";
  return (
    <details className="band earlier">
      <summary>
        <h2>{leadsEarlier ? "Other" : "Earlier"} fiscal quarters</h2>
        <span>
          {count}
          {heldCount}
        </span>
      </summary>
      {problem && (
        <p>
          <Sentence text={problem.text} />
        </p>
      )}
      {answer.state === "ready" && !problem && calls.length === 0 && (
        <p>No {leadsEarlier ? "other" : "earlier"} call has been read.</p>
      )}
      {answer.state === "ready" &&
        calls.map((call) => (
          <Quarter
            key={call.fiscal_quarter}
            call={call}
            weights={weights}
            links={links}
            // The API's own default when the page did not name a position.
            positionUsd={answer.params.query?.position_usd ?? 1_000_000}
          />
        ))}
      {held.map(({ announced_at, hold }) => (
        <p key={hold.fiscal_quarter}>
          <strong>{hold.fiscal_quarter}</strong>, announced {day(newYorkDate(announced_at))}: held,
          so it has no score. <Sentence text={asSentence(holdInWords(hold))} />
        </p>
      ))}
    </details>
  );
}

function Quarter({
  call,
  weights,
  links,
  positionUsd,
}: {
  call: CompanyCall;
  links: StoryLinks;
  weights: LatestCalls["weights"];
  positionUsd: number;
}) {
  const now = useNow();
  const details = { state: "ready", call } as const;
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
        <span>{timeliness(call, now)}</span>
      </summary>
      <p>
        <CallLink ticker={call.ticker} quarter={call.fiscal_quarter} links={links}>
          Make {call.fiscal_quarter} the lead story
        </CallLink>
      </p>
      <TranscriptNote call={call} />
      <ReadingNotes call={call} />
      {call.signals.length === 0 && <p>No warning was found in this call.</p>}
      <Signals signals={heaviestFirst(call.signals, weights)} details={details} heading="h4" />
      <Numbers
        announcedAt={call.announced_at}
        group={call.group}
        published={call.published}
        release={call.release}
        isCallRead={true}
        positionUsd={positionUsd}
      />
    </details>
  );
}
