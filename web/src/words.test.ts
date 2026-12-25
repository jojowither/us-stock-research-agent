import { expect, test } from "vitest";
import type { CallState } from "./api/api";
import { headline } from "./lead/headline";
import { listedCall, unread } from "./testing/invented";
import { change, nextStep, readable } from "./words";

test("names from the API are readable", () => {
  expect(["guidance_cut", "evtol", "nuclear"].map(readable)).toEqual([
    "Guidance cut",
    "eVTOL",
    "Nuclear",
  ]);
});

test("an unread call says what it waits for and what to run, a read one nothing", () => {
  expect(nextStep(listedCall())).toBeNull();
  expect(nextStep(listedCall(unread("ready_to_read")))).toContain("`uv run signals-update`");
  expect(nextStep(listedCall(unread("not_asked_yet")))).toContain("has not been asked for yet");
  expect(headline(listedCall(unread("not_asked_yet")), {})).toBe("Transcript not asked for yet");
  expect(nextStep(listedCall({ ...unread("left_out"), ticker: "ABC" }))).toContain(
    "`uv run signals-read ABC --quarter 2026Q4`",
  );
});

test("a state this page does not know is not taken for a read call", () => {
  const call = { ...listedCall(unread("left_out")), state: "new_state" as CallState };
  expect(nextStep(call)).toContain("does not know the state");
  expect(headline(call, {})).toBe("State not known");
});

test("a change has a sign, but zero has none", () => {
  expect([1.2, -6.413, 0, -0.001].map(change)).toEqual(["+1.20%", "-6.41%", "0.00%", "0.00%"]);
});
