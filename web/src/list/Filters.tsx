import type { LatestCalls } from "../api/api";
import { type Choices, dateIn, SORTS, type Sort } from "../choices";
import { readable } from "../words";
import { industryIn } from "./shown";

const SORTED_BY: Record<Sort, string> = {
  announced: "Announcement",
  score: "Caution score",
  reaction: "Reaction",
  comparison: "Compared reaction",
  cost: "Trading cost",
};

export interface FiltersProps {
  listing: LatestCalls;
  choices: Choices;
  choose: (change: Partial<Choices>) => void;
  /** How many calls fit the choices. */
  shown: number;
}

export function Filters({ listing, choices, choose, shown }: FiltersProps) {
  const { industries } = listing;
  const chosen = industryIn(listing, choices);
  const sum = (of: "companies" | "unread") => industries.reduce((all, i) => all + i[of], 0);
  const options = [
    { industry: null, companies: sum("companies"), unread: sum("unread") },
    ...industries,
  ];
  return (
    <div className="filters">
      <label>
        Ticker or name
        <input
          type="search"
          value={choices.search ?? ""}
          onChange={(event) => choose({ search: event.target.value || null })}
        />
      </label>
      <div className="sort">
        <label>
          Sort by
          <select
            value={choices.sort}
            onChange={(event) => choose({ sort: event.target.value as Sort })}
          >
            {SORTS.map((sort) => (
              <option key={sort} value={sort}>
                {SORTED_BY[sort]}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          aria-label={`Order: ${directionOf(choices)}`}
          onClick={() => choose({ rising: !choices.rising })}
        >
          {directionOf(choices)}
        </button>
      </div>
      <p className="count" aria-live="polite">
        {shown} of {listing.calls.length} calls shown
      </p>
      <fieldset aria-label="Industry">
        {options.map(({ industry, companies, unread }) => (
          <button
            key={industry}
            type="button"
            aria-pressed={industry === chosen}
            onClick={() =>
              // While another group is on its way, an industry of this one goes back to it.
              choose(industry === null ? { industry } : { group: listing.group, industry })
            }
          >
            {industry === null ? "All" : readable(industry)}{" "}
            {/* They count newest calls, also in an answer that lists others. */}
            {listing.quarters === "newest" && (
              <>
                <span className="read-count" aria-hidden="true">
                  {companies - unread}/{companies}
                  {industry === null && " read"}
                </span>
                <span className="unseen">
                  {companies - unread} of {companies} read
                </span>
              </>
            )}
          </button>
        ))}
      </fieldset>
      <label>
        Announced on or after
        <input
          type="date"
          // Without it, the year takes six digits.
          max="9999-12-31"
          value={choices.since ?? ""}
          onChange={(event) => choose({ since: dateIn(event.target.value) })}
        />
      </label>
      {/* The other lists hold read calls only. */}
      {listing.quarters === "newest" && (
        <button
          type="button"
          aria-pressed={choices.unreadOnly}
          onClick={() => choose({ unreadOnly: !choices.unreadOnly })}
        >
          Not read yet
        </button>
      )}
    </div>
  );
}

/** The direction the list has now; a click on it turns it round. */
function directionOf({ sort, rising }: Choices): string {
  if (sort === "announced") return rising ? "Oldest first" : "Newest first";
  return rising ? "Lowest first" : "Highest first";
}
