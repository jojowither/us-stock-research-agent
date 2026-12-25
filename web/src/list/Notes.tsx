import type { LatestCalls } from "../api/api";
import { Sentence } from "../Sentence";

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
        A reading is in time until the deadline, the close of the entry day. The reaction against
        peers is in percent. A dash stands there when the entry day is not over, the industry has
        fewer than 5 peers with prices, or a price is not stored.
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
