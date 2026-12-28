import { expect, test } from "vitest";
import type { ReleaseNumbers } from "../api/api";
import { nothingReleased } from "../testing/invented";
import { epsLines, type Line, outlookLines } from "./releaseWords";

const outlookOf = (release: ReleaseNumbers) => outlookLines(release, { isCallRead: true });

const words = (lines: Line[]) =>
  lines.map((line) => (typeof line === "string" ? line : `!${line.stressed}`));
const read = (changes: Partial<ReleaseNumbers> = {}): ReleaseNumbers => ({
  ...nothingReleased,
  read_at: "2027-01-27T09:00:00Z",
  ...changes,
});
const quote = "Made up words.";
const next_quarter = {
  period: "2027Q1",
  revenue: { low: "38000000", high: "42000000", quote },
  eps_gaap: { low: "-0.20", high: "-0.18", quote },
  eps_non_gaap: { low: "-0.12", high: "-0.12", quote },
};
const year = { period: "2027", revenue: { low: "180000000", high: "180000000", quote } };
const revenue = { value: "43000000", quote };

test("an outlook for a new period is shown with its difference, which includes the season", () => {
  const release = read({
    outlook: "new_period",
    next_quarter,
    year,
    revenue,
    next_quarter_change: -6.9767,
  });
  expect(words(outlookOf(release))).toEqual([
    "New period, not compared with an earlier outlook",
    "2027Q1: revenue USD 38 to 42 million; EPS -0.20 to -0.18 GAAP, -0.12 non-GAAP",
    "!-6.98% from the USD 43 million just reported to the middle of that outlook",
    "This difference includes the season.",
    "2027: revenue USD 180 million",
  ]);
});

test("a new period without a known difference says so", () => {
  expect(words(outlookOf(read({ outlook: "new_period", next_quarter })))).toContain(
    "Difference to the revenue just reported: not known",
  );
  // An outlook for the year alone has no such difference.
  expect(words(outlookOf(read({ outlook: "new_period", year })))).toEqual([
    "New period, not compared with an earlier outlook",
    "2027: revenue USD 180 million",
  ]);
});

test.each(["raised", "maintained", "lowered"] as const)("an outlook that is %s", (outlook) => {
  expect(words(outlookOf(read({ outlook, year })))).toEqual([
    outlook,
    "2027: revenue USD 180 million",
  ]);
  // The Call Reading knows this without a Release Reading.
  expect(words(outlookOf({ ...nothingReleased, outlook }))).toEqual([
    outlook,
    "Its figures have not been read.",
  ]);
});

test("an outdated reading of the release is not called a release never read", () => {
  const outdated = { ...nothingReleased, is_outdated: true };
  const why = "the reading of the release is outdated, and signals-update reads it again";
  expect(words(outlookOf({ ...outdated, outlook: "lowered" }))).toEqual([
    "lowered",
    `Its figures are not shown: ${why}.`,
  ]);
  expect(words(outlookOf(outdated))).toEqual([
    "not known",
    "The reading of the release is outdated, and signals-update reads it again.",
  ]);
  expect(words(epsLines(null, outdated, null)).at(-1)).toBe(
    "The company’s own figures: not known, the reading of its release is outdated, and signals-update reads it again",
  );
});

test.each(["new_period", "raised"] as const)("an outlook without a figure, %s", (outlook) => {
  // For margins, or in words only.
  expect(words(outlookOf(read({ outlook }))).slice(1)).toEqual([
    "No revenue or EPS figure was found for the next quarter or the year.",
  ]);
});

test("from a reported revenue of zero there is no percentage, which is not unknown", () => {
  const zero = { value: "0", quote };
  const lines = words(outlookOf(read({ outlook: "new_period", next_quarter, revenue: zero })));
  expect(lines).toContain(
    "The revenue just reported is zero, so the difference has no percentage.",
  );
  expect(lines.join()).not.toContain("not known");
});

test("an outlook that is too far away keeps its figures and says why it is not compared", () => {
  const release = read({
    outlook: "new_period",
    next_quarter,
    revenue,
    next_quarter_change: null,
    next_quarter_not_compared: "scope_changed",
  });
  expect(words(outlookOf(release))).toEqual([
    "New period, not compared with an earlier outlook",
    "2027Q1: revenue USD 38 to 42 million; EPS -0.20 to -0.18 GAAP, -0.12 non-GAAP",
    "!Not compared with the USD 43 million just reported: it differs by more than 40%, so the scope has probably changed, for example by a merger",
  ]);
});

test("no outlook at all and one that is not known are different answers", () => {
  expect(words(outlookOf(read({ outlook: "none" })))).toEqual([
    "none",
    "No outlook was found in the release.",
  ]);
  expect(words(outlookOf(nothingReleased))).toEqual([
    "not known",
    "There is no reading of a release for this call.",
  ]);
  expect(words(outlookOf(read()))).toEqual([
    "not known",
    "The reading of the release does not settle it.",
  ]);
});

test("an outlook whose direction is not known is still shown", () => {
  expect(words(outlookOf(read({ year })))).toEqual([
    "given",
    "Whether it was raised or lowered is not known.",
    "2027: revenue USD 180 million",
  ]);
});

test("a refused figure is not known, and one the release lacks is left out", () => {
  const release = read({
    outlook: "new_period",
    next_quarter: { period: "2027Q1", eps_non_gaap: next_quarter.eps_non_gaap },
    refused: ["next_quarter_revenue", "next_quarter_eps_gaap", "year_revenue", "year_eps_non_gaap"],
  });
  expect(words(outlookOf(release))).toEqual([
    "New period, not compared with an earlier outlook",
    "2027Q1: revenue not known; EPS GAAP not known, -0.12 non-GAAP",
    "The year: revenue not known; EPS non-GAAP not known",
  ]);
});

const eps = { reported: "-0.12", estimated: "-0.10" };
const gaap = { value: "-0.15", quote };
const nonGaap = { value: "-0.12", quote };

test.each([
  ["gaap", "Alpha Vantage’s figure is the GAAP one."],
  ["non_gaap", "Alpha Vantage’s figure is the non-GAAP one."],
  ["both", "Alpha Vantage’s figure is the same as both."],
  ["neither", "Alpha Vantage’s figure is not one of these."],
  ["not_known", "Which of them Alpha Vantage gives is not known."],
] as const)("the source’s EPS stays first, and its basis is %s", (eps_basis, basis) => {
  const release = read({ eps_gaap: gaap, eps_non_gaap: nonGaap, eps_basis });
  expect(words(epsLines(eps, release, "same"))).toEqual([
    "-0.12",
    "below the estimate of -0.10, both from Alpha Vantage",
    "Both are on the company’s non-GAAP basis.",
    "The company’s own, as a model read them: GAAP -0.15, non-GAAP -0.12",
    basis,
  ]);
});

test.each([
  ["same", "-0.12", "below the estimate of -0.10", "Both are on the company’s non-GAAP basis."],
  ["same", "-0.08", "above the estimate of -0.10", "Both are on the company’s non-GAAP basis."],
  ["same", "-0.1", "as estimated", "Both are on the company’s non-GAAP basis."],
  [
    "different",
    "-0.12",
    "the estimate is -0.10",
    "!The two are on different bases, so they are not compared.",
  ],
  [
    "not_shown",
    "-0.1",
    "the estimate is -0.10",
    "Whether the two are on one basis is not shown, so they are not compared.",
  ],
] as const)("a pair whose basis is %s, %s: %s", (basis, reported, said, why) => {
  const pair = { ...eps, reported };
  expect(words(epsLines(pair, nothingReleased, basis)).slice(0, 3)).toEqual([
    reported,
    `${said}, both from Alpha Vantage`,
    why,
  ]);
});

test("a basis that is not shown has its reason beside it", () => {
  expect(words(epsLines(eps, nothingReleased, "not_shown", "estimate_away"))[2]).toBe(
    "Whether the two are on one basis is not shown, so they are not compared: the estimate is too far from the company’s own outlook to tell.",
  );
});

test("a figure only the model gives a basis is said to be one", () => {
  const named = (names: ReleaseNumbers["eps_basis_not_stated"]) =>
    words(
      epsLines(
        eps,
        read({ eps_gaap: gaap, eps_basis: "gaap", eps_basis_not_stated: names }),
        "same",
      ),
    );
  expect(named(["eps_gaap"]).at(-1)).toBe(
    "!The basis of the GAAP figure is the model’s word alone: the release does not state it.",
  );
  expect(named([]).at(-1)).toBe("Alpha Vantage’s figure is the GAAP one.");
});

test("without a reported figure and its estimate the page does not say why", () => {
  expect(words(epsLines(null, nothingReleased, null))).toEqual([
    "not known",
    "No reported figure with an estimate is known for this announcement.",
    "The company’s own figures: not known, without a reading of its release",
  ]);
});

test("a refused EPS is not known, and another one is none found in the release", () => {
  const own = (release: ReleaseNumbers) => words(epsLines(null, release, null)).at(-1);
  expect(own(read({ eps_gaap: gaap, refused: ["eps_non_gaap"] }))).toBe(
    "The company’s own, as a model read them: GAAP -0.15, non-GAAP not known",
  );
  expect(own(read({ eps_gaap: gaap }))).toBe(
    "The company’s own, as a model read them: GAAP -0.15, non-GAAP none found in the release",
  );
});
