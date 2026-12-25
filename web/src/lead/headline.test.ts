import { expect, test } from "vitest";
import type { CallSignal } from "../api/api";
import { listedCall, listing, milestoneDelay, unread } from "../testing/invented";
import { headline } from "./headline";

const { weights } = listing();
const of = (...signals: CallSignal[]) => headline(listedCall({ signals }), weights);
const tone: CallSignal = { ...milestoneDelay, kind: "cautious_tone" };
const knownCut: CallSignal = { ...milestoneDelay, kind: "guidance_cut", new_in_call: false };

test("the headline names the heaviest new signal, whatever is known already", () => {
  expect(of(knownCut, tone, milestoneDelay)).toBe("Milestone delay, new in this call");
  expect(of({ ...tone, new_in_call: false }, knownCut)).toBe("Guidance cut, already known");
  expect(of()).toBe("No warning in this call");
});

test.each([
  ["ready_to_read", "Ready to read"],
  ["waiting_for_previous_transcript", "Waits for the previous transcript"],
  ["waiting_for_transcript", "Waits for its transcript"],
  ["no_transcript_expected", "No transcript expected"],
  ["left_out", "Left out"],
  ["older_format", "Older format"],
] as const)("the headline of a call that is %s is %j", (state, words) => {
  expect(headline(listedCall(unread(state)), weights)).toBe(words);
});
