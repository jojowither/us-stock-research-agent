import type { Group } from "../api/api";
import { addressOf, type Choices } from "../choices";
import { Sentence } from "../Sentence";
import { GROUPS } from "../words";
import type { Lead } from "./leadCall";
import "./lead.css";

type Without = Exclude<Lead, { state: "call" | "none" }>;

/** What stands in place of the lead story when the address names a call that is not there. It
 * never shows another Company instead. */
export function NoStory({
  lead,
  group,
  choices,
}: {
  lead: Without;
  group: Group;
  choices: Choices;
}) {
  const { company, quarter } = choices;
  const other: Group = group === "watch" ? "validation" : "watch";
  const start = { ...choices, group, company: null, quarter: null };
  return (
    <section className="lead band no-story" aria-labelledby="lead-title">
      <h1 id="lead-title">{title(lead, company, quarter)}</h1>
      {lead.state === "failed" && (
        <p role="alert">
          <Sentence text={lead.problem.text} />
        </p>
      )}
      {lead.state === "no_announcement" && (
        <p>
          <Sentence text="It is in this group, but no announcement of it is stored. `uv run signals-update` looks for new ones." />
        </p>
      )}
      {lead.state === "no_quarter" && (
        <p>
          <a href={addressOf({ ...choices, group, quarter: null })}>
            Go to the newest call of {company}
          </a>
        </p>
      )}
      {lead.state === "no_company" && (
        <p>
          This list is the {GROUPS[group]}.{" "}
          <a href={addressOf({ ...choices, group: other, industry: null })}>
            Look for {company} in the {GROUPS[other]}
          </a>
        </p>
      )}
      {lead.state !== "looking" && (
        <p>
          <a href={addressOf(start)}>Go to the front page of the {GROUPS[group]}</a>
        </p>
      )}
    </section>
  );
}

function title({ state }: Without, company: string | null, quarter: string | null): string {
  switch (state) {
    case "looking":
      return `Loading ${company}, ${quarter}`;
    case "failed":
      return `${company}, ${quarter} could not be loaded`;
    case "no_company":
      return `No Company ${company} in this list`;
    case "no_announcement":
      return `No call of ${company} yet`;
    case "no_quarter":
      return `No read call of ${company} for ${quarter}`;
  }
}
