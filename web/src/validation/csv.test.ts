import { expect, test } from "vitest";
import type { SignalKind } from "../api/api";
// tests/test_shared_web_files.py works the rules' decisions out again from this file.
import expected from "../testing/measured-calls.csv?raw";
import { madeUpReport } from "../testing/report";
import { asCsv } from "./csv";

test("the CSV has every column with plain values", () => {
  expect(asCsv(madeUpReport().measured)).toBe(expected);
});

test("a signal the CSV has no column for is not dropped in silence", () => {
  const [call] = madeUpReport().measured;
  if (!call) throw new Error("no call");
  const signals = [{ kind: "made_up" as SignalKind, new_in_call: true }];
  expect(() => asCsv([{ ...call, signals }])).toThrow("made_up");
});
