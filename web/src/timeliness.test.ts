import { expect, test } from "vitest";
import type { ReadAt } from "./timeliness";
import * as words from "./timeliness";

const now = new Date("2027-01-24T20:00:00Z");
const timeliness = (call: ReadAt, at = now) => words.timeliness(call, at);
const timelinessInShort = (call: ReadAt, at = now) => words.timelinessInShort(call, at);

const read = (read_at: string | null, in_time: boolean | null, deadline?: string): ReadAt => ({
  read_at,
  in_time,
  published: { deadline },
});
const DEADLINE = "2027-01-27T16:00:00-05:00";

test.each([
  ["2027-02-03T10:00:00Z", "Backtest: read 6 days after the deadline", "Backtest, 6 days late"],
  ["2027-01-28T21:00:00Z", "Backtest: read 1 day after the deadline", "Backtest, 1 day late"],
  ["2027-01-28T20:59:00Z", "Backtest: read 23 hours after the deadline", "Backtest, 23 hours late"],
  [
    "2027-01-27T21:00:00Z",
    "Backtest: read under 1 hour after the deadline",
    "Backtest, under 1 hour late",
  ],
])("a backtest read at %s says how late it was", (at, words, short) => {
  expect(timeliness(read(at, false, DEADLINE))).toBe(words);
  expect(timelinessInShort(read(at, false, DEADLINE))).toBe(short);
});

test("the API decides what is in time, not the page's own look at the deadline", () => {
  const late = "2027-02-03T10:00:00Z";
  expect(timeliness(read(late, true, DEADLINE))).toBe("In time, 3 days left");
  expect(timelinessInShort(read(late, true, DEADLINE))).toBe("In time, 3 days left");
  expect(timeliness(read("2027-01-27T10:00:00Z", false, DEADLINE))).toBe("Backtest");
});

test("a reading in time says whether there is still time to act", () => {
  const call = read("2027-01-26T10:00:00Z", true, DEADLINE);
  expect(timeliness(call, new Date("2027-01-27T20:59:00Z"))).toBe("In time, 1 min left");
  expect(timeliness(call, new Date("2027-01-27T21:00:00Z"))).toBe("In time, deadline passed");
  expect(timelinessInShort(call, new Date("2027-01-27T21:00:00Z"))).toBe(
    "In time, deadline passed",
  );
  expect(timeliness(read("2027-01-26T10:00:00Z", true))).toBe("In time");
});

test("what is not known is said, and an unread call says nothing", () => {
  expect(timeliness(read("2027-02-03T10:00:00Z", null))).toBe("Not known whether in time");
  expect(timelinessInShort(read("2027-02-03T10:00:00Z", null))).toBe("Not known whether in time");
  expect(timeliness(read(null, null, DEADLINE))).toBeNull();
});
