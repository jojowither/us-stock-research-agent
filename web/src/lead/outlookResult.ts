/** What came against the outlook given one quarter before, as lines for the reader. */

import { epsRange, usd, usdRange } from "../amounts";
import type { FigureResult, OutlookResult } from "../api/api";
import { change } from "../words";
import { type Line, NOT_KNOWN } from "./releaseWords";

type Expected = NonNullable<FigureResult["expected"]>;
type Kept = FigureResult & { expected: Expected };

const list = new Intl.ListFormat("en-GB");
const NAMES: Record<FigureResult["figure"], string> = {
  revenue: "revenue",
  eps_gaap: "GAAP EPS",
  eps_non_gaap: "non-GAAP EPS",
};
const upperFirst = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/** The first line is the answer. `quarter` is the one that was reported. */
export function resultLines(quarter: string, result: OutlookResult | null): Line[] {
  if (result === null) return [NOT_KNOWN, "The announcement of this quarter is not stored."];
  const { figures, quarter_before: before, not_compared } = result;
  if (not_compared) return ["Not compared", withoutOutlook(not_compared, quarter, before)];
  const answers = figures.flatMap((figure) => answer(figure) ?? []);
  return [
    answers.length > 0 ? upperFirst(answers.join(", ")) : "Not compared",
    ...(figures.some((figure) => figure.not_compared === "scope_changed")
      ? [
          {
            stressed: `The outlook differed by more than 40% from the revenue of ${before}, so the scope has probably changed, for example by a merger`,
          },
        ]
      : []),
    ...(figures.some((figure) => figure.not_compared === "scope_not_checked")
      ? [
          `No revenue above zero is known for ${before}, so nobody can tell whether the outlook had the same scope`,
        ]
      : []),
    ...figures.map(bothSides),
    `Outlook from the release of ${before}`,
  ];
}

function withoutOutlook(
  why: NonNullable<OutlookResult["not_compared"]>,
  quarter: string,
  before: string,
): string {
  switch (why) {
    case "no_release_before":
      return `No earnings release of ${before} is stored.`;
    case "before_not_read":
      return `The release of ${before} has not been read, so its outlook is not known.`;
    case "no_outlook":
      return `No revenue or EPS outlook for ${quarter} was found in the release of ${before}.`;
  }
}

const isRange = ({ low, high }: Expected) => Number(low) !== Number(high);

/** "GAAP EPS within"; null when it was not compared. */
function answer({ figure, against, expected }: FigureResult): string | null {
  if (against === null) return null;
  // Nothing is within a single figure.
  const words = against === "within" && expected && !isRange(expected) ? "as expected" : against;
  return `${NAMES[figure]} ${words}`;
}

function bothSides(result: FigureResult): string {
  const { figure, expected, reported } = result;
  const name = upperFirst(NAMES[figure]);
  const amount = figure === "revenue" ? usd : (value: string) => value;
  const came = reported === null ? notReported(result, name) : `${name} ${amount(reported)}`;
  if (expected === null) {
    return `${came}, expected not known (the figure read did not match its quote)`;
  }
  const range = figure === "revenue" ? usdRange(expected) : epsRange(expected);
  return `${came}, expected ${range}${difference({ ...result, expected })}`;
}

function notReported({ figure, not_compared }: FigureResult, name: string): string {
  switch (not_compared) {
    case "result_not_read":
      return `${name} not known (the release has not been read)`;
    case "result_refused":
      return `${name} not known (the figure read did not match its quote)`;
    case "not_in_release":
      return `No ${NAMES[figure]} found in the release`;
    default:
      return `${name} not known`;
  }
}

/** Nothing when there is none to give, or when a single figure was met. */
function difference({ expected, percent_from_midpoint: percent, usd_from_midpoint }: Kept): string {
  const apart = percent ?? (usd_from_midpoint === null ? null : Number(usd_from_midpoint));
  if (apart === null || (apart === 0 && !isRange(expected))) return "";
  // The digits as they came.
  const words =
    percent === null ? `USD ${apart > 0 ? "+" : ""}${usd_from_midpoint}` : change(percent);
  return `: ${words} from ${isRange(expected) ? "the middle" : "it"}`;
}

/** The words that gave the outlook, each sentence once. */
export function resultQuotes(result: OutlookResult | null): { name: string; quote: string }[] {
  if (result === null) return [];
  const byQuote = new Map<string, string[]>();
  for (const { figure, expected } of result.figures) {
    if (expected) {
      byQuote.set(expected.quote, [...(byQuote.get(expected.quote) ?? []), NAMES[figure]]);
    }
  }
  return [...byQuote].map(([quote, names]) => ({
    name: `${upperFirst(list.format(names))}, expected in ${result.quarter_before}`,
    quote,
  }));
}
