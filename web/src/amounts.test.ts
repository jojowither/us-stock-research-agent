import { expect, test } from "vitest";
import { epsRange, usd, usdRange } from "./amounts";

test("revenue is in words, whatever its size", () => {
  expect(["44062000000", "393100000", "950000", "4.1E+8", "0"].map(usd)).toEqual([
    "USD 44.062 billion",
    "USD 393.1 million",
    "USD 950 thousand",
    "USD 410 million",
    "USD 0",
  ]);
});

test("a range names its unit once, unless its ends have two", () => {
  expect(usdRange({ low: "38000000", high: "42000000" })).toBe("USD 38 to 42 million");
  expect(usdRange({ low: "980000000", high: "1020000000" })).toBe(
    "USD 980 million to 1.02 billion",
  );
  expect(usdRange({ low: "42000000", high: "42000000" })).toBe("USD 42 million");
});

test("the digits of an EPS stay as they are", () => {
  expect(epsRange({ low: "-0.12", high: "-0.10" })).toBe("-0.12 to -0.10");
  expect(epsRange({ low: "0.10", high: "0.1" })).toBe("0.10");
});
