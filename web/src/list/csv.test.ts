import { expect, test } from "vitest";
import type { LatestCalls } from "../api/api";
// The file is made by the Streamlit page's own code: tests/test_listed_calls_csv.py checks that.
import expected from "../testing/listed-calls.csv?raw";
import body from "../testing/listed-calls.json?raw";
import { asCsv } from "./csv";

test("the CSV is the one the Streamlit page gives, byte for byte", () => {
  const { calls }: LatestCalls = JSON.parse(body);
  expect(asCsv(calls, 250_000)).toBe(expected);
});
