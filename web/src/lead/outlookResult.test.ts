import { expect, test } from "vitest";
import type { FigureResult, OutlookResult } from "../api/api";
import { revenueAbove } from "../testing/invented";
import { resultLines, resultQuotes } from "./outlookResult";

const eps: FigureResult = {
  figure: "eps_gaap",
  expected: { low: "-0.12", high: "-0.10", quote: "We expected a loss of $0.10 to $0.12." },
  reported: "-0.08",
  against: "above",
  percent_from_midpoint: null,
  usd_from_midpoint: "0.03",
  not_compared: null,
};
const uncompared = (figure: FigureResult, not_compared: FigureResult["not_compared"]) => ({
  ...figure,
  against: null,
  percent_from_midpoint: null,
  usd_from_midpoint: null,
  not_compared,
});
const result = (...figures: FigureResult[]): OutlookResult => ({
  quarter_before: "2026Q2",
  figures,
  not_compared: null,
});
const lines = (...figures: FigureResult[]) =>
  resultLines({ fiscal_quarter: "2026Q3", outlook_result: result(...figures) });

test("the first line says how each figure came in, and the others give both sides", () => {
  const nonGaap: FigureResult = {
    ...eps,
    figure: "eps_non_gaap",
    reported: "-0.13",
    against: "below",
    usd_from_midpoint: "-0.02",
  };
  expect(lines(revenueAbove, eps, nonGaap)).toEqual([
    "Revenue above, GAAP EPS above, non-GAAP EPS below",
    "Revenue USD 43 million, expected USD 38 to 42 million: +7.50% from the middle",
    "GAAP EPS -0.08, expected -0.12 to -0.10: USD +0.03 from the middle",
    "Non-GAAP EPS -0.13, expected -0.12 to -0.10: USD -0.02 from the middle",
    "Outlook from the release of 2026Q2",
  ]);
});

test("a single figure has no middle, and one that was met no difference", () => {
  const point = { low: "0.40", high: "0.40", quote: "Made up." };
  expect(lines({ ...eps, expected: point, reported: "0.45", usd_from_midpoint: "0.05" })[1]).toBe(
    "GAAP EPS 0.45, expected 0.40: USD +0.05 from it",
  );
  const met: FigureResult = {
    ...eps,
    expected: point,
    reported: "0.40",
    against: "within",
    usd_from_midpoint: "0.00",
  };
  expect(lines(met)).toEqual([
    "GAAP EPS as expected",
    "GAAP EPS 0.40, expected 0.40",
    "Outlook from the release of 2026Q2",
  ]);
});

test.each<[string, FigureResult, string]>([
  [
    "a refused outlook",
    { ...uncompared(revenueAbove, "outlook_refused"), expected: null },
    "Revenue USD 43 million, expected not known (the figure read did not match its quote)",
  ],
  [
    "a refused result",
    { ...uncompared(revenueAbove, "result_refused"), reported: null },
    "Revenue not known (the figure read did not match its quote), expected USD 38 to 42 million",
  ],
  [
    "no figure on the same basis",
    { ...uncompared(eps, "not_in_release"), reported: null },
    "No GAAP EPS found in the release, expected -0.12 to -0.10",
  ],
  [
    "an outdated reading",
    { ...uncompared(eps, "result_outdated"), reported: null },
    "GAAP EPS not known (the reading of the release is outdated, and signals-update reads it again), expected -0.12 to -0.10",
  ],
  [
    "a release not read",
    { ...uncompared(eps, "result_not_read"), reported: null },
    "GAAP EPS not known (the release has not been read), expected -0.12 to -0.10",
  ],
])("%s is named as the reason", (_, figure, words) => {
  expect(lines(figure)).toEqual(["Not compared", words, "Outlook from the release of 2026Q2"]);
});

test("what is not compared does not hide what is", () => {
  const refused = { ...uncompared(eps, "result_refused"), reported: null };
  const [first, ...rest] = lines(revenueAbove, refused);
  expect(first).toBe("Revenue above");
  expect(rest).toHaveLength(3);
});

test("another scope is said once for all figures, and stressed", () => {
  expect(
    lines(uncompared(revenueAbove, "scope_changed"), uncompared(eps, "scope_changed")),
  ).toEqual([
    "Not compared",
    {
      stressed:
        "The outlook differed by more than 40% from the revenue of 2026Q2, so the scope has probably changed, for example by a merger",
    },
    "Revenue USD 43 million, expected USD 38 to 42 million",
    "GAAP EPS -0.08, expected -0.12 to -0.10",
    "Outlook from the release of 2026Q2",
  ]);
});

test("an outlook whose scope cannot be checked shows both sides and the reason", () => {
  expect(lines(uncompared(revenueAbove, "scope_not_checked"))).toEqual([
    "Not compared",
    "The release of 2026Q2 lacks a known revenue or revenue outlook, so nobody can tell whether the outlook had the same scope",
    "Revenue USD 43 million, expected USD 38 to 42 million",
    "Outlook from the release of 2026Q2",
  ]);
});

test.each<[FigureResult["not_compared"], string]>([
  [
    "share_split",
    "The shares were split after the release of 2026Q2, so the two EPS figures are not for the same share",
  ],
  [
    "split_not_checked",
    "EPS is not compared: the stored prices do not show whether the shares were split",
  ],
])("EPS left out for %s is explained beside the revenue that was compared", (why, words) => {
  const [first, reason] = lines(revenueAbove, uncompared(eps, why));
  expect([first, reason]).toEqual(["Revenue above", words]);
});

test.each<[OutlookResult["not_compared"], string]>([
  ["no_release_before", "No earnings release of 2026Q2 is stored."],
  ["before_not_read", "The release of 2026Q2 has not been read, so its outlook is not known."],
  [
    "before_outdated",
    "The outlook is not known: the reading of the release of 2026Q2 is outdated, and signals-update reads it again.",
  ],
  ["no_outlook", "No revenue or EPS outlook for 2026Q3 was found in the release of 2026Q2."],
])("without an outlook, %s, the reason is given", (not_compared, words) => {
  expect(
    resultLines({
      fiscal_quarter: "2026Q3",
      outlook_result: { quarter_before: "2026Q2", figures: [], not_compared },
    }),
  ).toEqual(["Not compared", words]);
});

test("the words of the outlook are quoted once, with what they give", () => {
  const same = { ...revenueAbove.expected, low: "1", high: "2", quote: "One sentence." };
  const refused = { ...uncompared(eps, "outlook_refused"), expected: null };
  expect(
    resultQuotes(result({ ...revenueAbove, expected: same }, { ...eps, expected: same }, refused)),
  ).toEqual([{ name: "Revenue and GAAP EPS, expected in 2026Q2", quote: "One sentence." }]);
  expect(resultQuotes(null)).toEqual([]);
});
