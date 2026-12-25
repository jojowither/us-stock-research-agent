import { expect, test } from "vitest";
import { listedCall, unread } from "./testing/invented";
import { nextStep, readable } from "./words";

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
  expect(nextStep(listedCall({ ...unread("left_out"), ticker: "ABC" }))).toContain(
    "`uv run signals-read ABC --quarter 2026Q4`",
  );
});
