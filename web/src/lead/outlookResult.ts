/** What came against the outlook given one quarter before, as lines for the reader. */

import { epsRange, usd, usdRange } from "../amounts";
import type { FigureResult, ListedCall, OutlookResult } from "../api/api";
import { change, upperFirst } from "../words";
import { type Line, NOT_KNOWN, outdatedReading } from "./releaseWords";

type Expected = NonNullable<FigureResult["expected"]>;
type Kept = FigureResult & { expected: Expected };

const list = new Intl.ListFormat("en-GB");
const NAMES: Record<FigureResult["figure"], string> = {
  revenue: "revenue",
  eps_gaap: "GAAP EPS",
  eps_non_gaap: "non-GAAP EPS",
};

/** "Revenue above, GAAP EPS within", or that nothing was compared. */
export function resultAnswer(result: OutlookResult | null): string {
  if (result === null) return NOT_KNOWN;
  const answers = result.figures.flatMap((figure) => answer(figure) ?? []);
  return answers.length > 0 ? upperFirst(answers.join(", ")) : "Not compared";
}

/** The first line is the answer, the others are both sides or the reason. */
export function resultLines({
  fiscal_quarter,
  outlook_result: result,
}: Pick<ListedCall, "fiscal_quarter" | "outlook_result">): Line[] {
  const first = resultAnswer(result);
  if (result === null) return [first, "The announcement of this quarter is not stored."];
  const { figures, quarter_before: before, not_compared } = result;
  if (not_compared) return [first, withoutOutlook(not_compared, fiscal_quarter, before)];
  const isLeftOut = (why: FigureResult["not_compared"]) =>
    figures.some((figure) => figure.not_compared === why);
  return [
    first,
    ...(isLeftOut("scope_changed")
      ? [
          {
            stressed: `The outlook differed by more than 40% from the revenue of ${before}, so the scope has probably changed, for example by a merger`,
          },
        ]
      : []),
    ...(isLeftOut("scope_not_checked")
      ? [
          `The release of ${before} lacks a known revenue or revenue outlook, so nobody can tell whether the outlook had the same scope`,
        ]
      : []),
    ...(isLeftOut("share_split")
      ? [
          `The shares were split after the release of ${before}, so the two EPS figures are not for the same share`,
        ]
      : []),
    ...(isLeftOut("split_not_checked")
      ? ["EPS is not compared: the stored prices do not show whether the shares were split"]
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
    case "before_outdated":
      return `The outlook is not known: ${outdatedReading(`the release of ${before}`)}.`;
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
    case "result_outdated":
      return `${name} not known (${outdatedReading()})`;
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
