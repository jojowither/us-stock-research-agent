import { expect, test } from "vitest";
import type { CallState } from "./api/api";
import { headline } from "./lead/headline";
import { HOLD, listedCall, unread } from "./testing/invented";
import { askedInWords, change, nextStep, peersInShort, peersInWords, readable } from "./words";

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

const NONE = { answered: 0, last_answered_at: null, failed: 0, last_failed_at: null };
const [first, later] = ["2026-12-25T02:00:00Z", "2027-01-24T17:00:00Z"];

test.each([
  // Already the 25th in Taiwan.
  [
    { ...NONE, answered: 1, last_answered_at: "2026-12-24T17:00:00Z" },
    "Asked once, on 25 December 2026; the source had none.",
  ],
  [
    { ...NONE, answered: 2, last_answered_at: later },
    "Asked 2 times, last on 25 January 2027; the source had none.",
  ],
  [
    { answered: 1, last_answered_at: first, failed: 1, last_failed_at: later },
    "Asked once, on 25 December 2026; the source had none. A later request, on 25 January 2027, got no usable answer.",
  ],
  // A failure from before the last answer says nothing.
  [
    { answered: 1, last_answered_at: first, failed: 3, last_failed_at: null },
    "Asked once, on 25 December 2026; the source had none.",
  ],
  [
    { ...NONE, failed: 1, last_failed_at: first },
    "Asked once, on 25 December 2026, without a usable answer.",
  ],
  [NONE, ""],
])("requests %j read: %s", (requests, words) => {
  expect(askedInWords(requests)).toBe(words);
});

test("a call that waits or is given up says how often it was asked for, and the rule", () => {
  const transcript_requests = { ...NONE, answered: 2, last_answered_at: later };
  const step = (state: CallState) => nextStep(listedCall({ state, transcript_requests })) ?? "";
  const asked = "Asked 2 times, last on 25 January 2027; the source had none.";
  expect(step("waiting_for_transcript")).toContain(`It waits for its transcript. ${asked} `);
  expect(step("no_transcript_expected")).toBe(
    `No transcript is expected any more. ${asked} The source is not asked again after at least two empty answers, the last of them 30 days or more after the announcement.`,
  );
  // Its own transcript is there: only the one before it is missing.
  expect(step("waiting_for_previous_transcript")).not.toContain("Asked");
});

test("a call whose transcript is of another call says so, and whether the source is asked again", () => {
  const call = (state: Exclude<CallState, "read">) => listedCall({ ...unread(state), hold: HOLD });
  const held = "Held: the source sent another call's transcript";
  const why =
    "The transcript of 2026Q4 is held: the source sent another call's transcript, as it has few words before the questions.";
  expect(headline(call("held_transcript"), {})).toBe(held);
  expect(nextStep(call("held_transcript"))).toBe(
    `${why} \`uv run signals-update\` asks the source for the right one.`,
  );
  expect(headline(call("held_for_good"), {})).toBe(held);
  expect(nextStep(call("held_for_good"))).toContain(`${why} The source kept sending`);
});

test("a call read with a held transcript as the previous one says why it has no score", () => {
  const call = listedCall({ ...unread("held_previous_transcript"), hold: HOLD });
  expect(headline(call, {})).toBe("Score not shown: the previous call's transcript is held");
  expect(nextStep(call)).toContain("The transcript of 2026Q4 is held: the source sent another");
  expect(nextStep(call)).toContain("`uv run signals-update` reads the call again.");
});

test("a transcript that is not checked yet names the command that checks it", () => {
  const call = listedCall(unread("transcript_not_checked"));
  expect(headline(call, {})).toBe("Transcript not checked yet");
  expect(nextStep(call)).toContain("`uv run signals-update` checks it.");
});

test("a state this page does not know is not taken for a read call", () => {
  const call = { ...listedCall(unread("left_out")), state: "new_state" as CallState };
  expect(nextStep(call)).toContain("does not know the state");
  expect(headline(call, {})).toBe("State not known");
});

test("a change has a sign, but zero has none", () => {
  expect([1.2, -6.413, 0, -0.001].map(change)).toEqual(["+1.20%", "-6.41%", "0.00%", "0.00%"]);
});

test("a comparison says how many peers lack a price", () => {
  expect(peersInWords({ peers_with_prices: 48, peers: 55 })).toBe(
    "48 of its 55 peers, the others lack a price",
  );
  expect(peersInShort({ peers_with_prices: 48, peers: 55 })).toBe("48 of 55 peers");
  for (const all of [{ peers_with_prices: 55, peers: 55 }, {}]) {
    expect(peersInWords(all)).toBe("its peers");
    expect(peersInShort(all)).toBe("peers");
  }
});
