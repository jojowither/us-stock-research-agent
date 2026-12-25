import type { LatestCalls } from "../api/api";
import { Sentence } from "../Sentence";
import { holdInWords } from "../words";

export interface NotesProps {
  listing: LatestCalls;
  /** The industry the list is limited to. */
  industry: string | null;
  positionUsd: number;
}

/** What the list lacks, and why a value can be missing. */
export function Notes({ listing, industry, positionUsd }: NotesProps) {
  const unannounced = listing.industries
    .filter((one) => industry === null || one.industry === industry)
    .flatMap((one) => one.unannounced);
  const older = listing.unreadable;
  return (
    <div className="notes">
      {unannounced.length > 0 && (
        <p>
          <Sentence
            text={`No announcement is stored for ${unannounced.join(", ")}. \`uv run signals-update\` looks for new ones.`}
          />
        </p>
      )}
      {listing.held.length > 0 && (
        <p>
          <Sentence
            text={`Held transcripts, which are never used: ${listing.held.map(({ ticker, hold }) => `${ticker} ${hold.fiscal_quarter} (${holdInWords(hold)})`).join("; ")}.`}
          />
        </p>
      )}
      {older > 0 && (
        <p>
          <Sentence
            text={`${older === 1 ? "1 reading was" : `${older} readings were`} made in an older format. \`uv run signals-read --redo\` reads ${older === 1 ? "it" : "them"} again.`}
          />
        </p>
      )}
      <p>
        <Sentence text="`uv run signals-update` fetches what the unread calls wait for and reads those that are ready." />{" "}
        A dash for the score means that the call has no reading to show yet, which does not mean
        that it is without warnings.
      </p>
      <p>
        A reading is in time when it was stored before the deadline, the close of the entry day. A
        backtest was read later, so nobody could have acted on it.
      </p>
      <p>
        The reaction is in percent. A dash stands there when the entry day is not over or a price is
        not stored. It is compared with the company’s peers when at least 5 of them have prices. In
        the Watch group it is otherwise compared with the rest of that group, whose industries
        differ, so the two comparisons do not mean the same: sorted by them, those against peers
        come first. “Over 2 days” marks news from before a close: the reaction then covers two
        trading days. Calls without a value come last in every order.
      </p>
      <p>
        The trading cost, in the lead story and in the CSV, is in percent for buying and later
        selling USD {positionUsd.toLocaleString("en")}. It is an estimate from the share’s
        volatility and volume, and means little when the position is a large part of a day’s volume.
        It is missing when a price or a volume is not stored.
      </p>
    </div>
  );
}
