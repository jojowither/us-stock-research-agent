import type { LatestCalls } from "../api/api";
import type { Choices } from "../choices";
import { readable } from "../words";
import { industryIn } from "./shown";

export interface FiltersProps {
  listing: LatestCalls;
  choices: Choices;
  choose: (change: Partial<Choices>) => void;
}

export function Filters({ listing, choices, choose }: FiltersProps) {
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
            onClick={() => choose({ industry })}
          >
            {industry === null ? "All" : readable(industry)}{" "}
            <span className="read-count">
              {companies - unread} of {companies} read
            </span>
          </button>
        ))}
      </fieldset>
      <label>
        Announced on or after
        <input
          type="date"
          value={choices.since ?? ""}
          onChange={(event) => choose({ since: event.target.value || null })}
        />
      </label>
      <button
        type="button"
        aria-pressed={choices.unreadOnly}
        onClick={() => choose({ unreadOnly: !choices.unreadOnly })}
      >
        Not read yet
      </button>
    </div>
  );
}
