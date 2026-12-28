/** What a Release Reading says, as lines for the reader. */

import { epsRange, usd, usdRange } from "../amounts";
import type { EpsAgainstEstimate, EpsPairBasis, EpsPairNotShown, ReleaseNumbers } from "../api/api";
import { change, upperFirst } from "../words";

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

/** "revenue USD 38 to 42 million" and "EPS -0.12 to -0.10 GAAP". What was refused is named as not
 * known; what the release does not give is left out. */
export function expectedFigures(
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
  return [
    ...(revenue ? [`revenue ${usdRange(revenue)}`] : []),
    ...(isRefused("revenue") ? ["revenue not known"] : []),
    ...(eps.length > 0 ? [`EPS ${eps.join(", ")}`] : []),
  ];
}

/** "2027Q1: revenue USD 38 to 42 million; EPS -0.12 to -0.10 GAAP". */
export function expected(...given: Parameters<typeof expectedFigures>): string[] {
  const [outlook, prefix] = given;
  const figures = expectedFigures(...given);
  const period = outlook?.period ?? (prefix === "year" ? "The year" : "Next quarter");
  return figures.length > 0 ? [`${period}: ${figures.join("; ")}`] : [];
}

/** "-6.98% from the USD 43 million just reported to the middle of that outlook". `reported` names
 * the quarter the release is of, for a page on which it is not the newest news. */
export const changeToOutlook = (
  percent: number,
  revenue: ReleaseNumbers["revenue"],
  reported = "just reported",
) =>
  `${change(percent)} from the ${revenue ? usd(revenue.value) : "revenue"} ${reported} to the middle of that outlook`;

const NOT_COMPARED: Record<NonNullable<ReleaseNumbers["next_quarter_not_compared"]>, string> = {
  scope_changed:
    "it differs by more than 40%, so the scope has probably changed, for example by a merger",
};

/** Why an outlook with known figures has no difference; undefined when that is not the case. */
export const notCompared = ({ next_quarter_not_compared: reason }: ReleaseNumbers) =>
  reason ? `not compared: ${NOT_COMPARED[reason]}` : undefined;

/** The same as a line of a page, which names what it would be compared with. */
export const notComparedWith = (
  { next_quarter_not_compared: reason, revenue }: ReleaseNumbers,
  reported = "just reported",
): Stressed[] =>
  reason
    ? [
        {
          stressed: `Not compared with the ${revenue ? usd(revenue.value) : "revenue"} ${reported}: ${NOT_COMPARED[reason]}`,
        },
      ]
    : [];

function difference(release: ReleaseNumbers, reported = "just reported"): Line[] {
  const { next_quarter_change, next_quarter, revenue } = release;
  if (next_quarter_change == null) {
    if (release.next_quarter_not_compared) return notComparedWith(release, reported);
    if (!next_quarter?.revenue) return [];
    if (revenue && Number(revenue.value) === 0) {
      return [`The revenue ${reported} is zero, so the difference has no percentage.`];
    }
    return [`Difference to the revenue ${reported}: not known`];
  }
  return [
    { stressed: changeToOutlook(next_quarter_change, revenue, reported) },
    "This difference includes the season.",
  ];
}

const COMPARED: Partial<Record<ReleaseNumbers["outlook"], string>> = {
  raised: "raised",
  maintained: "maintained",
  lowered: "lowered",
  new_period: "New period, not compared with an earlier outlook",
};

const DIRECTION_NOT_KNOWN = "Whether it was raised or lowered is not known.";
const NOT_SETTLED = "Raised or lowered: not settled yet, the call is not read.";
/** As when it is about subscription revenue or the number of procedures. */
export const WITHOUT_TOTALS =
  "The release gives an outlook, but no total revenue or EPS was found in it.";

/** Why nothing is said of a release that was read once, unlike one that never was. */
export const outdatedReading = (release = "the release") =>
  `the reading of ${release} is outdated, and signals-update reads it again`;

export interface OutlookSaid {
  /** `none` and `not_known` are different answers; `given` is one nobody could compare. */
  state: "none" | "compared" | "given" | "not_known";
  /** The state in words, and what there is to add to it. */
  words: [string, ...string[]];
  /** False when a figure the release may give is not known. */
  figuresKnown: boolean;
}

/** The one place that decides what is known of an outlook. Only a read call can tell whether it
 * was raised or lowered. */
export function outlookSaid(release: ReleaseNumbers, isCallRead: boolean): OutlookSaid {
  const { outlook, next_quarter, year, refused, read_at, is_outdated, gives_outlook } = release;
  if (outlook === "none") {
    return {
      state: "none",
      words: ["none", "No outlook was found in the release."],
      figuresKnown: true,
    };
  }
  const isRead = read_at != null;
  const gives = (one: Outlook | null | undefined) =>
    [one?.revenue, one?.eps_gaap, one?.eps_non_gaap].some((figure) => figure != null);
  const isRefused = refused.some((name) => /^(next_quarter|year)_/.test(name));
  const nextRefused = refused.some((name) => name.startsWith("next_quarter_"));
  const figuresKnown =
    isRead && (gives(next_quarter) || (gives(year) && !nextRefused) || !isRefused);
  const compared = COMPARED[outlook];
  if (compared) {
    const words: OutlookSaid["words"] = [compared];
    if (is_outdated) words.push(`Its figures are not shown: ${outdatedReading()}.`);
    else if (!isRead) words.push("Its figures have not been read.");
    else if (!gives(next_quarter) && !gives(year) && !isRefused) {
      // It is about margins, or in words only.
      words.push("No revenue or EPS figure was found for the next quarter or the year.");
    }
    return { state: "compared", words, figuresKnown };
  }
  if (next_quarter || year) {
    return {
      state: "given",
      words: ["given", isCallRead ? DIRECTION_NOT_KNOWN : NOT_SETTLED],
      figuresKnown,
    };
  }
  if (gives_outlook && !isRefused) {
    return {
      state: "given",
      words: ["given", WITHOUT_TOTALS, isCallRead ? DIRECTION_NOT_KNOWN : NOT_SETTLED],
      figuresKnown,
    };
  }
  const why = isRead
    ? "The reading of the release does not settle it."
    : is_outdated
      ? `${upperFirst(outdatedReading())}.`
      : "There is no reading of a release for this call.";
  return { state: "not_known", words: [NOT_KNOWN, why], figuresKnown: false };
}

/** The first line is the state. */
export function outlookLines(
  release: ReleaseNumbers,
  { isCallRead, reported }: { isCallRead: boolean; reported?: string },
): Line[] {
  const { next_quarter, year, refused, read_at } = release;
  const { state, words } = outlookSaid(release, isCallRead);
  if (state === "none" || read_at == null) return words;
  return [
    ...words,
    ...expected(next_quarter, "next_quarter", refused),
    // Beside the quarter it follows from.
    ...difference(release, reported),
    ...expected(year, "year", refused),
  ];
}

/** Whether the source's two figures are on one basis. As in ui/signals_page.py. */
const PAIR: Record<EpsPairBasis, string> = {
  same: "Both are on the company’s non-GAAP basis.",
  different: "The two are on different bases, so they are not compared.",
  not_shown: "Whether the two are on one basis is not shown, so they are not compared.",
};

/** To stand after a colon. As in ui/signals_page.py. */
const WHY_NOT_SHOWN: Record<EpsPairNotShown, string> = {
  release_not_read: "the release of this quarter has no current reading",
  before_not_read: "the release of the quarter before has no current reading",
  no_non_gaap_eps: "no non-GAAP figure is known from the release",
  no_outlook: "no non-GAAP outlook is known from the release of the quarter before",
  reported_not_settled: "the release does not tell which of its figures the reported one is",
  may_be_split: "the shares were split since the quarter before, or the prices do not tell",
  estimate_away: "the estimate is too far from the company’s own outlook to tell",
  neither: "neither is on the company’s non-GAAP basis",
};

const BASIS: Record<ReleaseNumbers["eps_basis"], Line> = {
  gaap: `${SOURCE}’s figure is the GAAP one.`,
  non_gaap: `${SOURCE}’s figure is the non-GAAP one.`,
  both: `${SOURCE}’s figure is the same as both.`,
  neither: `${SOURCE}’s figure is not one of these.`,
  not_known: `Which of them ${SOURCE} gives is not known.`,
};

/** For a figure that only the model calls GAAP or non-GAAP. */
function notStated({ eps_basis_not_stated: names }: ReleaseNumbers): Stressed[] {
  if (names.length === 0) return [];
  const figures = names.map((name) => (name === "eps_gaap" ? "GAAP" : "non-GAAP"));
  return [
    {
      stressed: `The basis of the ${list.format(figures)} figure is the model’s word alone: the release does not state it.`,
    },
  ];
}

/** The source's figure beside its estimate, whether the two can be compared, and the Company's own
 * two. */
export function epsLines(
  eps: EpsAgainstEstimate | null | undefined,
  release: ReleaseNumbers,
  pairBasis: EpsPairBasis | null | undefined,
  notShown?: EpsPairNotShown | null,
): Line[] {
  const { eps_gaap, eps_non_gaap, eps_basis, refused, read_at, is_outdated } = release;
  const lines: Line[] = eps
    ? pairLines(eps, pairBasis, notShown)
    : [NOT_KNOWN, "No reported figure with an estimate is known for this announcement."];
  if (read_at == null) {
    const why = is_outdated ? outdatedReading("its release") : "without a reading of its release";
    return [...lines, `The company’s own figures: not known, ${why}`];
  }
  const own = (figure: typeof eps_gaap, name: Refused) =>
    figure?.value ?? (refused.includes(name) ? NOT_KNOWN : "none found in the release");
  return [
    ...lines,
    `The company’s own, as a model read them: GAAP ${own(eps_gaap, "eps_gaap")}, non-GAAP ${own(eps_non_gaap, "eps_non_gaap")}`,
    ...(eps ? [BASIS[eps_basis]] : []),
    ...notStated(release),
  ];
}

function pairLines(...given: Parameters<typeof epsInShort>): Line[] {
  const [figure, estimate, basis] = epsInShort(...given);
  return [figure, estimate, given[1] === "different" ? { stressed: basis } : basis];
}

/** The reported figure, what the estimate says of it, and whether the two can be compared. */
export function epsInShort(
  eps: EpsAgainstEstimate,
  pairBasis: EpsPairBasis | null | undefined,
  notShown?: EpsPairNotShown | null,
): [string, string, string] {
  const basis = PAIR[pairBasis ?? "not_shown"];
  const why = notShown ? `${basis.slice(0, -1)}: ${WHY_NOT_SHOWN[notShown]}.` : basis;
  return [...besideEstimate(eps, pairBasis), why];
}

/** Above or below only when both are shown to be on one basis. */
function besideEstimate(
  { reported, estimated }: EpsAgainstEstimate,
  pairBasis: EpsPairBasis | null | undefined,
): [string, string] {
  if (pairBasis !== "same") return [reported, `the estimate is ${estimated}, both from ${SOURCE}`];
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
