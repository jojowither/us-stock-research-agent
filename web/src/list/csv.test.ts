import { expect, test } from "vitest";
import type { LatestCalls } from "../api/api";
// tests/test_shared_web_files.py checks that the API could send the listing.
import expected from "../testing/listed-calls.csv?raw";
import body from "../testing/listed-calls.json?raw";
import { asCsv } from "./csv";

test("the CSV has every column with plain values", () => {
  const { calls }: LatestCalls = JSON.parse(body);
  expect(asCsv(calls, 250_000)).toBe(expected);
});
