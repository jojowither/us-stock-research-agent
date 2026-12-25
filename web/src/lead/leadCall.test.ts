import { expect, test } from "vitest";
import { listedCall, unread } from "../testing/invented";
import { leadCall } from "./leadCall";

const waiting = listedCall({ ...unread("waiting_for_transcript"), ticker: "WAIT" });
const quiet = listedCall({ ticker: "QUIET" });
const flagged = listedCall({ ticker: "FLAG", caution_score: 3, flagged: true });
const older = listedCall({ ticker: "OLDER", caution_score: 5, flagged: true });

test("the chosen Company leads, else the newest flagged, read or announced call", () => {
  const calls = [waiting, quiet, flagged, older];
  expect(leadCall(calls, "QUIET")).toBe(quiet);
  expect(leadCall(calls, null)).toBe(flagged);
  expect(leadCall([waiting, quiet], null)).toBe(quiet);
  expect(leadCall([waiting], null)).toBe(waiting);
  expect(leadCall([], null)).toBeUndefined();
});

test("a Company that is not in the group does not lead", () => {
  expect(leadCall([quiet, flagged], "ELSE")).toBe(flagged);
});
