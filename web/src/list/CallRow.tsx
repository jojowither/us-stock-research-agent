import type { LatestCalls, ListedCall } from "../api/api";
import { CallLink, type StoryLinks } from "../CallLink";
import { headline } from "../lead/headline";
import { DOUBTED_TRANSCRIPT, isOutdated, OUTDATED_READING } from "../ReadingNotes";
import { day, newYorkDate, timeLeft } from "../time";
import { timelinessInShort } from "../timeliness";
import { askedInWords, change, peersInShort, readable } from "../words";

export interface CallRowProps {
  call: ListedCall;
  weights: LatestCalls["weights"];
  leads: boolean;
  links: StoryLinks;
  now: Date;
  /** The list is sorted by the trading cost, so each row says it. */
  showCost: boolean;
}

/** One call, as a row whose link covers all of it. */
export function CallRow({ call, weights, leads, links, now, showCost }: CallRowProps) {
  const { deadline } = call.published;
  const left = deadline ? timeLeft(deadline, now) : null;
  // The headline names one new signal, if there is any.
  const more = (call.signals ?? []).filter((signal) => signal.new_in_call).length - 1;
  return (
    <tr className={leads ? "leads" : undefined}>
      <td className={call.flagged ? "score warns" : "score"}>
        {call.caution_score ?? <Missing words="No score yet" />}
      </td>
      <th scope="row">
        <CallLink ticker={call.ticker} quarter={call.fiscal_quarter} links={links} leads={leads}>
          {call.name}
          {/* A Company can have several rows. */}
          <span className="unseen">, {call.fiscal_quarter}</span>
        </CallLink>{" "}
        <small>
          {call.ticker}, {readable(call.industry)}
        </small>
      </th>
      <td className="announced">
        {call.announced_at === null ? "Unknown" : day(newYorkDate(call.announced_at))}{" "}
        <small>{call.fiscal_quarter}</small>
      </td>
      <td className="headline">
        {headline(call, weights)}{" "}
        {more > 0 && (
          <span className="more">
            and {more} more new {more === 1 ? "signal" : "signals"}{" "}
          </span>
        )}
        <small>{stateBeside(call, now)}</small>
        {call.previous_flagged && (
          <>
            {" "}
            <small className="warns">Previous quarter flagged</small>
          </>
        )}
      </td>
      <td className={left === null ? "deadline" : "deadline running"}>
        {left ?? (deadline ? "Passed" : <Missing words="Not known" />)}
      </td>
      <Reaction call={call} showCost={showCost} />
    </tr>
  );
}

/** The state next to the headline, which already says what an unread call waits for. */
function stateBeside(call: ListedCall, now: Date): string {
  switch (call.state) {
    case "read":
      return [
        ...(call.flagged ? ["Flagged"] : []),
        ...(call.doubt ? [DOUBTED_TRANSCRIPT] : []),
        ...(isOutdated(call) ? [OUTDATED_READING] : []),
        timelinessInShort(call, now) ?? "Read",
      ].join(". ");
    case "older_format":
    case "held_previous_transcript":
      return "To be read again";
    case "waiting_for_transcript":
    case "no_transcript_expected":
      return askedInWords(call.transcript_requests) || "Not read yet";
    default:
      return "Not read yet";
  }
}

/** The share's own reaction, and below it what it is compared with, always by name. */
function Reaction({ call: { published }, showCost }: Pick<CallRowProps, "call" | "showCost">) {
  const { reaction, reaction_vs_peers, reaction_vs_watch_group, reaction_days } = published;
  const cost = published.trading_cost;
  return (
    <td className="reaction">
      {reaction == null ? <Missing words="Not known" /> : change(reaction)}{" "}
      {reaction_vs_peers != null && (
        <small>
          {change(reaction_vs_peers)} vs {peersInShort(published)}{" "}
        </small>
      )}
      {reaction_vs_peers == null && reaction_vs_watch_group != null && (
        <small>{change(reaction_vs_watch_group)} vs Watch group </small>
      )}
      {reaction != null && reaction_days === 2 && <small className="days">Over 2 days </small>}
      {showCost && <small>{cost ? `Cost ${cost.percent.toFixed(2)}%` : "Cost not known"}</small>}
    </td>
  );
}

/** A dash for the eye, words for a screen reader. */
function Missing({ words }: { words: string }) {
  return (
    <>
      <span aria-hidden="true">–</span>
      <span className="unseen">{words}</span>
    </>
  );
}
