import type { ComingCall } from "../api/api";
import {
  changeToOutlook,
  expected,
  expectedFigures,
  type Line,
  notComparedWith,
  outdatedReading,
  outlookSaid,
  WITHOUT_TOTALS,
} from "../lead/releaseWords";
import { upperFirst } from "../words";

export interface Guided {
  /** What nobody can tell of it, which is not the same as no outlook; null when nothing is. */
  missing: "outlook" | "figures" | null;
  lines: Line[];
}

/** What the last release said of the quarter now coming, the figures first. */
export function guided({ last_call, fiscal_quarter }: ComingCall): Guided {
  if (last_call === null) {
    return {
      missing: "outlook",
      lines: ["Not known", "The quarter before is not announced either."],
    };
  }
  const { release } = last_call;
  const { next_quarter, year, refused, next_quarter_change, revenue } = release;
  const { state, words, figuresKnown } = outlookSaid(release, last_call.state === "read");
  const [first, ...rest] = words;
  if (state === "none") return { missing: null, lines: [upperFirst(first), ...rest] };
  const figures = expectedFigures(next_quarter, "next_quarter", refused).map(upperFirst);
  if (state === "not_known") {
    const lines = [upperFirst(first), ...rest, ...figures, ...expected(year, "year", refused)];
    return { missing: "outlook", lines };
  }
  const missing = figuresKnown ? null : "figures";
  if (release.read_at == null) {
    const why = release.is_outdated
      ? `its figures are not shown: ${outdatedReading()}`
      : "its figures have not been read";
    return { missing, lines: [`${upperFirst(first)}, ${why}`] };
  }
  if (words.includes(WITHOUT_TOTALS)) {
    return { missing, lines: [WITHOUT_TOTALS] };
  }
  const compared = ["raised", "maintained", "lowered"].includes(release.outlook)
    ? [`Outlook ${first}`]
    : [];
  if (figures.length === 0) {
    const none = `No figure for ${fiscal_quarter} found in the release`;
    return { missing, lines: [none, ...expected(year, "year", refused), ...compared] };
  }
  const period = next_quarter?.period ?? fiscal_quarter;
  const reported = `of ${last_call.fiscal_quarter}`;
  return {
    missing,
    lines: [
      ...figures,
      ...(period === fiscal_quarter
        ? []
        : [{ stressed: `The release gives these figures for ${period}, not ${fiscal_quarter}` }]),
      ...(next_quarter_change == null
        ? notComparedWith(release, reported)
        : [`${changeToOutlook(next_quarter_change, revenue, reported)}, season included`]),
      ...compared,
    ],
  };
}
