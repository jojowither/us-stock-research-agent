import type { ComingCall, ComingCalls, PastReaction } from "../api/api";
import { addressOfCall } from "../choices";
import { heaviestFirst } from "../lead/headline";
import { outlookLines, releaseQuotes } from "../lead/releaseWords";
import { Signals, shorten } from "../lead/Signals";
import { ReadingNotes } from "../ReadingNotes";
import { Sentence } from "../Sentence";
import { day, newYorkDate } from "../time";
import { change, lacksPeers, nextStep } from "../words";
import { Lines } from "./Lines";
import { outlookAlone } from "./outlookAlone";
import "../lead/lead.css";

/** What stands behind a coming call's short row: every quote, and how far to trust it. */
export function ComingDetails({
  call,
  weights,
}: Pick<ComingCalls, "weights"> & { call: ComingCall }) {
  const { last_call, last_year_on, past_reactions, group, ticker } = call;
  const next = last_call && nextStep(last_call);
  const quotes = last_call ? releaseQuotes(outlookAlone(last_call.release)) : [];
  return (
    <>
      {last_call && (
        <section>
          <h4>The last call, {last_call.fiscal_quarter}</h4>
          {next && (
            <p>
              <Sentence text={next} />
            </p>
          )}
          <ReadingNotes call={last_call} />
          {last_call.signals && (
            <Signals signals={heaviestFirst(last_call.signals, weights)} heading="h5" />
          )}
          <p className="coming-open">
            <a href={addressOfCall(group, ticker, last_call.fiscal_quarter)}>
              Open the {last_call.fiscal_quarter} call as the lead story
            </a>
          </p>
        </section>
      )}
      {last_call && (
        <section>
          <h4>The outlook in its release</h4>
          <div className="coming-lines">
            <Lines
              lines={outlookLines(last_call.release, {
                isCallRead: last_call.state === "read",
                reported: `of ${last_call.fiscal_quarter}`,
              })}
            />
          </div>
          {quotes.map(({ name, quote }) => (
            <figure key={quote}>
              <figcaption>{name}, word for word</figcaption>
              <blockquote>“{shorten(quote)}”</blockquote>
            </figure>
          ))}
        </section>
      )}
      <section>
        <h4>Past announcements</h4>
        <p>Last year it announced on {day(last_year_on)}, which gives the estimated day.</p>
        {past_reactions.length > 0 && <Reactions reactions={past_reactions} />}
      </section>
    </>
  );
}

/** Beside the first *, wherever one stands. */
export const EarlierNote = () => (
  <p className="read-with">
    * reported before the SEC accepted the release, so it may miss the first move
  </p>
);

export const daysInWords = (days: number) => (days === 1 ? "1 day" : `${days} days`);

function Reactions({ reactions }: { reactions: PastReaction[] }) {
  return (
    <>
      <table aria-label="Past reactions">
        <thead>
          <tr>
            <th scope="col">Quarter</th>
            <th scope="col">Announced</th>
            <th scope="col">Own move</th>
            <th scope="col">Against peers</th>
            <th scope="col">Over</th>
          </tr>
        </thead>
        <tbody>
          {reactions.map((past) => (
            <tr key={past.fiscal_quarter}>
              <th scope="row">{past.fiscal_quarter}</th>
              <td>{day(newYorkDate(past.announced_at))}</td>
              <td>
                {change(past.reaction)}
                {past.reported_earlier && "*"}
              </td>
              <td>
                {past.reaction_vs_peers === null ? "Not known" : change(past.reaction_vs_peers)}
                {lacksPeers(past) && ` (${past.peers_with_prices} of ${past.peers} peers)`}
              </td>
              <td>{daysInWords(past.reaction_days)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {reactions.some(({ reported_earlier }) => reported_earlier) && <EarlierNote />}
      <p className="read-with">
        An announcement without the prices it needs is left out. “Not known” against peers: fewer
        than 5 of them have prices.
      </p>
    </>
  );
}
