import type { MouseEvent } from "react";
import type { LatestCalls, ListedCall } from "../api/api";
import { headline } from "../lead/headline";
import { day, newYorkDate, timeLeft } from "../time";
import { readable } from "../words";

const percent = new Intl.NumberFormat("en", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  signDisplay: "exceptZero",
});

export interface CallRowProps {
  call: ListedCall;
  weights: LatestCalls["weights"];
  leads: boolean;
  /** The page's address with this call as its lead story. */
  address: string;
  now: Date;
  lead: () => void;
}

/** One call, as a row whose link covers all of it. */
export function CallRow({ call, weights, leads, address, now, lead }: CallRowProps) {
  const { deadline, reaction_vs_peers: againstPeers } = call.published;
  const left = deadline ? timeLeft(deadline, now) : null;
  // The headline names one new signal, if there is any.
  const more = (call.signals ?? []).filter((signal) => signal.new_in_call).length - 1;
  const follow = (event: MouseEvent) => {
    // The browser opens a tab or a window itself.
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    lead();
  };
  return (
    <tr className={leads ? "leads" : undefined}>
      <td className={call.flagged ? "score warns" : "score"}>
        {call.caution_score ?? <Missing words="No score yet" />}
      </td>
      <th scope="row">
        <a href={address} aria-current={leads ? "true" : undefined} onClick={follow}>
          {call.name}
        </a>{" "}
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
        <small>{stateBeside(call)}</small>
      </td>
      <td className={left === null ? "deadline" : "deadline running"}>
        {left ?? (deadline ? "Passed" : <Missing words="Not known" />)}
      </td>
      <td className="peers">
        {againstPeers == null ? <Missing words="Not known" /> : `${percent.format(againstPeers)}%`}
      </td>
    </tr>
  );
}

/** The state next to the headline, which already says what an unread call waits for. */
function stateBeside({ state, flagged }: ListedCall): string {
  if (state === "read") return flagged ? "Read, flagged" : "Read";
  return state === "older_format" ? "To be read again" : "Not read yet";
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
