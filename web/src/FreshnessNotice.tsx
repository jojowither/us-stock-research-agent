import { type Freshness, useApi } from "./api/api";
import { Sentence } from "./Sentence";
import { day, taiwanTime } from "./time";
import "./freshness.css";

/** When announcements were last looked for and until when prices are stored: quietly while both are
 * as they should be, and as a warning for the one that is not. */
export function FreshnessNotice() {
  const answer = useApi("/signals/freshness", {});
  // The place is kept, so that the page does not jump when the answer comes.
  if (answer.state === "loading") return <p className="band freshness"> </p>;
  if (answer.state === "failed") {
    return <p className="band freshness">Not known: how old the data on this page is.</p>;
  }
  return (
    <p className="band freshness">
      {[announcements(answer.data), prices(answer.data), ...gaps(answer.data)].map(
        ({ text, isOld }) =>
          isOld ? (
            <strong key={text}>
              <Sentence text={text} />{" "}
            </strong>
          ) : (
            <span key={text}>{text} </span>
          ),
      )}
    </p>
  );
}

interface Said {
  text: string;
  isOld: boolean;
}

function announcements(found: Freshness): Said {
  const { companies, looked_for_at, not_looked_for: old } = found;
  const command = "Run `uv run signals-update`.";
  if (looked_for_at === null) {
    return {
      text: `New announcements may be missing: when they were last looked for is not known. ${command}`,
      isOld: true,
    };
  }
  const last = `${taiwanTime(new Date(looked_for_at))} in Taiwan`;
  if (old.length === 0) return { text: `Announcements last looked for: ${last}.`, isOld: false };
  const since =
    old.length === companies
      ? `they were last looked for on ${last}, over 24 hours ago`
      : `those of ${some(old, companies)} were not looked for in the last 24 hours`;
  return { text: `New announcements may be missing: ${since}. ${command}`, isOld: true };
}

function prices(found: Freshness): Said {
  const { companies, prices_until, prices_due_until, prices_behind: behind } = found;
  const command = "Run `uv run stock-ingest-prices`.";
  if (prices_until === null) {
    return { text: `No share prices are stored. ${command}`, isOld: true };
  }
  const due = day(prices_due_until);
  if (behind.length === 0) return { text: `Share prices up to ${due}.`, isOld: false };
  const which =
    behind.length === companies
      ? `Share prices end on ${day(prices_until)}, but trading went on until ${due}`
      : `Share prices of ${some(behind, companies)} end before ${due}, the last finished trading day`;
  return { text: `${which}. ${command}`, isOld: true };
}

function gaps({ companies, prices_with_gaps, prices_checked_from }: Freshness): Said[] {
  if (prices_with_gaps.length === 0) return [];
  const which = some(prices_with_gaps, companies);
  return [
    {
      text: `Share prices of ${which} lack a trading day since ${day(prices_checked_from)}, so a number may be missing.`,
      isOld: true,
    },
  ];
}

/** Beyond this many the names would fill a phone's screen. */
const NAMED = 5;

const some = (tickers: string[], companies: number) =>
  `${tickers.length} of ${companies} companies${tickers.length > NAMED ? "" : ` (${tickers.join(", ")})`}`;
