import type { LatestCalls } from "../api/api";
import { type Choices, dateIn } from "../choices";
import { readable } from "../words";
import { industryIn } from "./shown";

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
            <span className="read-count" aria-hidden="true">
              {companies - unread}/{companies}
              {industry === null && " read"}
            </span>
            <span className="unseen">
              {companies - unread} of {companies} read
            </span>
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
      <button
        type="button"
        aria-pressed={choices.unreadOnly}
        onClick={() => choose({ unreadOnly: !choices.unreadOnly })}
      >
        Not read yet
      </button>
      <p className="count" aria-live="polite">
        {shown} of {listing.calls.length} calls shown
      </p>
    </div>
  );
}
