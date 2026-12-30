import { expect, test } from "vitest";
import type { CheckResult, Improvement } from "../api/api";
import { madeUpReport } from "../testing/report";
import { compareChecks, readingOfIncrement, signed } from "./words";

const changed = (
  spread_change: number | null,
  low: number | null,
  high: number | null,
  newly_avoided = 14,
): Improvement => ({ weeks: "all", trading_days: 5, spread_change, low, high, newly_avoided });
const HELPED = changed(0.6, 0.1, 1.5);
const HURT = changed(-0.7, -1.5, 0.2);
const SMALL = changed(7.77, null, null, 2);
// The signals avoided other calls, and it made no difference at all.
const ZERO = changed(0, -0.5, 0.5);
const NOTHING_NEW = changed(0, null, null, 0);
const UNMEASURED = changed(null, null, null, 0);

const checks = (improvements: Improvement[], used = 7): CheckResult[] =>
  improvements.map((improvement) => ({
    check: "reaction_only",
    added_on: "2026-12-25",
    calls: 40,
    used,
    improvement,
  }));

test.each([
  [HELPED, [HELPED, HELPED, HELPED], "3 of the 3 that can be compared."],
  [HURT, [HURT, HURT, HURT], "3 of the 3 that can be compared."],
  [HURT, [HELPED, HURT, HELPED], "1 of the 3 that can be compared."],
  [HELPED, [HURT, HURT, HURT], "0 of the 3 that can be compared."],
  [HELPED, [HELPED, SMALL, HURT], "1 of the 2 that can be compared; 1 cannot."],
  [HELPED, [HURT, SMALL, NOTHING_NEW], "0 of the 1 that can be compared; 2 cannot."],
  [HELPED, [HELPED, ZERO, HURT], "1 of the 2 that can be compared; 1 cannot."],
])("one paragraph counts the checks that point the same way %#", (main, others, expected) => {
  const words = compareChecks(main, checks(others));
  expect(words).toContain(`Checks that point the same way as the main result: ${expected} `);
  expect(words).toContain("on the same side of zero");
  expect(words).toContain("mostly the same calls, so they do not confirm the result independently");
});

test.each([
  [HELPED, checks([SMALL, NOTHING_NEW, UNMEASURED]), "None of the checks can be compared"],
  [HELPED, checks([ZERO, ZERO, ZERO]), "or a change of exactly zero"],
  [HELPED, checks([HELPED, HELPED], 0), "each has tested nothing yet"],
  [ZERO, checks([HELPED, HURT, ZERO]), "The change in the main result is exactly zero"],
  [SMALL, checks([HELPED]), "The main result has too few calls"],
  [UNMEASURED, checks([HELPED]), "The main result has too few calls"],
  [undefined, checks([HELPED]), "The main result has too few calls"],
  [NOTHING_NEW, checks([HELPED]), "The signals changed nothing in the main result"],
])("without a direction on both sides nothing is compared %#", (main, others, expected) => {
  const words = compareChecks(main, others);
  expect(words).toContain(expected);
  expect(words).not.toContain("the same way");
});

const INCREMENT = madeUpReport().increment;
test.each([
  [{ flagged: 0 }, "which is not an increment of 0"],
  [{ flagged: 0, overlap: 0 }, "the signals flag no call"],
  [{ flagged: 9, value: null, low: null, high: null }, "Too few calls to tell."],
  [{ value: -3, low: -5, high: -1 }, "In this sample the flagged calls did better"],
  [{ value: 3, low: 1, high: 5 }, "In this sample the signals found laggards"],
  [{ value: 3, low: 0, high: 5 }, "No difference shown"],
])("an increment with %j is never claimed for more than it shows", (changes, expected) => {
  if (!INCREMENT) throw new Error("no increment");
  expect(readingOfIncrement({ ...INCREMENT, ...changes })).toContain(expected);
});

test("a figure always has its sign", () => {
  expect([0.6, -0.4, 0, -0].map(signed)).toEqual(["+0.60", "-0.40", "+0.00", "-0.00"]);
});
