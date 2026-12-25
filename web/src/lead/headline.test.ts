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

test("the headline of an unread call is what it waits for", () => {
  expect(headline(listedCall(unread("waiting_for_transcript")), weights)).toBe(
    "Waits for its transcript",
  );
});
