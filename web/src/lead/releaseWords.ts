/** What a Release Reading says, as lines for the reader. */

import { epsRange, usd, usdRange } from "../amounts";
import type { EpsAgainstEstimate, ReleaseNumbers } from "../api/api";
import { change } from "../words";

/** A line that the reader should not pass over. */
export interface Stressed {
  stressed: string;
}
export type Line = string | Stressed;

export const NOT_KNOWN = "not known";
/** Where the reported EPS, the estimate and the transcripts come from. */
const SOURCE = "Alpha Vantage";

type Outlook = NonNullable<ReleaseNumbers["next_quarter"]>;
type Refused = ReleaseNumbers["refused"][number];

const list = new Intl.ListFormat("en-GB");

/** "2027Q1: revenue USD 38 to 42 million; EPS -0.12 to -0.10 GAAP". What was refused is named as
 * not known; what the release does not give is left out. */
function expected(
  outlook: Outlook | null | undefined,
  prefix: "next_quarter" | "year",
  refused: Refused[],
): string[] {
  const isRefused = (figure: "revenue" | "eps_gaap" | "eps_non_gaap") =>
    refused.includes(`${prefix}_${figure}`);
  const { revenue, eps_gaap, eps_non_gaap } = outlook ?? {};
  const eps = [
    ...(eps_gaap ? [`${epsRange(eps_gaap)} GAAP`] : []),
    ...(isRefused("eps_gaap") ? ["GAAP not known"] : []),
    ...(eps_non_gaap ? [`${epsRange(eps_non_gaap)} non-GAAP`] : []),
    ...(isRefused("eps_non_gaap") ? ["non-GAAP not known"] : []),
  ];
  const parts = [
    ...(revenue ? [`revenue ${usdRange(revenue)}`] : []),
    ...(isRefused("revenue") ? ["revenue not known"] : []),
    ...(eps.length > 0 ? [`EPS ${eps.join(", ")}`] : []),
  ];
  const period = outlook?.period ?? (prefix === "year" ? "The year" : "Next quarter");
  return parts.length > 0 ? [`${period}: ${parts.join("; ")}`] : [];
}

function difference({ next_quarter_change, next_quarter, revenue }: ReleaseNumbers): Line[] {
  if (next_quarter_change == null) {
    if (!next_quarter?.revenue) return [];
    if (revenue && Number(revenue.value) === 0) {
      return ["The revenue just reported is zero, so the difference has no percentage."];
    }
    return ["Difference to the revenue just reported: not known"];
  }
  const reported = revenue
    ? `the ${usd(revenue.value)} just reported`
    : "the revenue just reported";
  return [
    { stressed: `${change(next_quarter_change)} from ${reported} to the middle of that outlook` },
    "This difference includes the season.",
  ];
}

const COMPARED: Partial<Record<ReleaseNumbers["outlook"], string>> = {
  raised: "raised",
  maintained: "maintained",
  lowered: "lowered",
  new_period: "New period, not compared with an earlier outlook",
};

/** The first line is the state; `none` and `not known` are different answers. */
export function outlookLines(release: ReleaseNumbers): Line[] {
  const { outlook, next_quarter, year, refused, read_at } = release;
  if (outlook === "none") return ["none", "No outlook was found in the release."];
  const figures = [
    ...expected(next_quarter, "next_quarter", refused),
    // Beside the quarter it follows from.
    ...difference(release),
    ...expected(year, "year", refused),
  ];
  const compared = COMPARED[outlook];
  if (compared) {
    if (read_at == null) return [compared, "Its figures have not been read."];
    if (figures.length > 0) return [compared, ...figures];
    // It is about margins, or in words only.
    return [compared, "No revenue or EPS figure was found for the next quarter or the year."];
  }
  if (next_quarter || year) {
    return ["given", "Whether it was raised or lowered is not known.", ...figures];
  }
  return [
    NOT_KNOWN,
    read_at == null
      ? "There is no reading of a release for this call."
      : "The reading of the release does not settle it.",
    ...figures,
  ];
}

const BASIS: Record<ReleaseNumbers["eps_basis"], Line> = {
  gaap: `${SOURCE}’s figure is the GAAP one.`,
  non_gaap: `${SOURCE}’s figure is the non-GAAP one.`,
  both: `${SOURCE}’s figure is the same as both.`,
  neither: { stressed: `${SOURCE}’s figure is not one of these.` },
  not_known: `Which of them ${SOURCE} gives is not known.`,
};

/** The source's figure against its estimate, and the Company's own two beside it. */
export function epsLines(
  eps: EpsAgainstEstimate | null | undefined,
  release: ReleaseNumbers,
): Line[] {
  const { eps_gaap, eps_non_gaap, eps_basis, refused, read_at } = release;
  const lines: Line[] = eps
    ? againstEstimate(eps)
    : [NOT_KNOWN, "No reported figure with an estimate is known for this announcement."];
  if (read_at == null) {
    return [...lines, "The company’s own figures: not known, without a reading of its release"];
  }
  const own = (figure: typeof eps_gaap, name: Refused) =>
    figure?.value ?? (refused.includes(name) ? NOT_KNOWN : "none found in the release");
  return [
    ...lines,
    `The company’s own, as a model read them: GAAP ${own(eps_gaap, "eps_gaap")}, non-GAAP ${own(eps_non_gaap, "eps_non_gaap")}`,
    ...(eps ? [BASIS[eps_basis]] : []),
  ];
}

function againstEstimate({ reported, estimated }: EpsAgainstEstimate): Line[] {
  // Texts, so that no digit is lost; as numbers only to compare them.
  const surprise = Number(reported) - Number(estimated);
  const words =
    surprise === 0
      ? "as estimated"
      : `${surprise > 0 ? "above" : "below"} the estimate of ${estimated}`;
  return [reported, `${words}, both from ${SOURCE}`];
}

/** Every figure's own words in the release, each with what it gives. */
export function releaseQuotes(release: ReleaseNumbers): { name: string; quote: string }[] {
  const { revenue, eps_gaap, eps_non_gaap, next_quarter, year } = release;
  const all = [
    { name: "Revenue", quote: revenue?.quote },
    { name: "GAAP EPS", quote: eps_gaap?.quote },
    { name: "Non-GAAP EPS", quote: eps_non_gaap?.quote },
    ...[next_quarter, year].flatMap((outlook) =>
      outlook
        ? [
            { name: `${outlook.period} revenue`, quote: outlook.revenue?.quote },
            { name: `${outlook.period} GAAP EPS`, quote: outlook.eps_gaap?.quote },
            { name: `${outlook.period} non-GAAP EPS`, quote: outlook.eps_non_gaap?.quote },
          ]
        : [],
    ),
  ];
  // One sentence often gives several figures.
  const byQuote = new Map<string, string[]>();
  for (const { name, quote } of all) {
    if (quote) byQuote.set(quote, [...(byQuote.get(quote) ?? []), name]);
  }
  return [...byQuote].map(([quote, names]) => ({ name: list.format(names), quote }));
}
