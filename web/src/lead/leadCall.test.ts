import { expect, test } from "vitest";
import type { LatestCalls, ListedCall, Quarters } from "../api/api";
import { doubt, listedCall, listing, unread } from "../testing/invented";
import {
  type CallsAnswer,
  findLead,
  type Listings,
  leadCall,
  needsEveryQuarter,
  ofGroup,
} from "./leadCall";

const waiting = listedCall({ ...unread("waiting_for_transcript"), ticker: "WAIT" });
const quiet = listedCall({ ticker: "QUIET" });
const flagged = listedCall({ ticker: "FLAG", caution_score: 3, flagged: true });
const older = listedCall({ ticker: "OLDER", caution_score: 5, flagged: true });

test("without a choice the newest flagged, read or announced call leads", () => {
  expect(leadCall([waiting, quiet, flagged, older])).toBe(flagged);
  expect(leadCall([waiting, quiet])).toBe(quiet);
  expect(leadCall([waiting])).toBe(waiting);
  expect(leadCall([])).toBeUndefined();
});

test("a call whose transcript is in doubt leads only when every read call is one", () => {
  const cutOff = listedCall({ ticker: "CUT", doubt });
  const warned = { ...flagged, doubt };
  expect(leadCall([cutOff, quiet])).toBe(quiet);
  expect(leadCall([warned, cutOff, quiet])).toBe(quiet);
  expect(leadCall([warned, quiet, older])).toBe(older);
  // An unread call has no score to doubt, and never leads instead of a read one.
  expect(leadCall([waiting, cutOff, warned])).toBe(warned);
  expect(leadCall([waiting, cutOff])).toBe(cutOff);
  expect(leadCall([{ ...waiting, doubt }, quiet])).toBe(quiet);
});

function answered(
  quarters: Quarters,
  calls: ListedCall[],
  position_usd = 1_000_000,
  changes: Partial<LatestCalls> = {},
): Listings["newest"] {
  const query = { group: "validation" as const, position_usd, quarters };
  const data = listing({ quarters, calls, ...changes });
  return { state: "ready", data, params: { query }, stale: false, problem: null };
}
const LOADING: CallsAnswer = { state: "loading" };
const problem = { kind: "unavailable" as const, text: "No data." };

const before = listedCall({ ticker: "QUIET", fiscal_quarter: "2026Q3", flagged: true });
const first = listedCall({ ticker: "QUIET", fiscal_quarter: "2026Q2" });
const newest = answered("newest", [waiting, quiet], 1_000_000, {
  industries: [{ industry: "space", companies: 3, unread: 1, unannounced: ["NIL"] }],
});
const lists: Listings = {
  newest,
  flagged: answered("flagged", [before], 20_000),
  read: LOADING,
};
const named = (company: string, quarter: string | null = null) => ({ company, quarter });

test("a Company without a quarter means its newest call", () => {
  expect(findLead(named("QUIET"), lists)).toMatchObject({ call: quiet, newer: null });
});

test("a named quarter leads with the position its own list is for", () => {
  expect(findLead(named("QUIET", "2026Q4"), lists)).toMatchObject({ call: quiet, newer: null });
  expect(findLead(named("QUIET", "2026Q3"), lists)).toEqual({
    state: "call",
    call: before,
    positionUsd: 20_000,
    newer: quiet,
  });
});

test("every read quarter is asked for only when no other list has the named call", () => {
  expect(needsEveryQuarter(named("QUIET"), lists)).toBe(false);
  expect(needsEveryQuarter(named("QUIET", "2026Q4"), lists)).toBe(false);
  expect(needsEveryQuarter(named("QUIET", "2026Q3"), lists)).toBe(false);
  expect(needsEveryQuarter(named("QUIET", "2026Q2"), lists)).toBe(true);
  // The flagged calls may still bring it.
  expect(needsEveryQuarter(named("QUIET", "2026Q2"), { newest, flagged: LOADING })).toBe(false);
  expect(needsEveryQuarter(named("ELSE", "2026Q2"), lists)).toBe(false);
  expect(findLead(named("QUIET", "2026Q2"), lists)).toEqual({ state: "looking" });
  const read = answered("read", [quiet, before, first]);
  expect(findLead(named("QUIET", "2026Q2"), { ...lists, read })).toMatchObject({ call: first });
});

test("what is not there never becomes another call", () => {
  const read = answered("read", [quiet, before]);
  expect(findLead(named("ZZZZ"), lists)).toEqual({ state: "no_company" });
  expect(findLead(named("ZZZZ", "2026Q3"), lists)).toEqual({ state: "no_company" });
  expect(findLead(named("NIL"), lists)).toEqual({ state: "no_announcement" });
  expect(findLead(named("QUIET", "2025Q1"), { ...lists, read })).toEqual({ state: "no_quarter" });
  expect(
    findLead(named("QUIET", "2025Q1"), { ...lists, read: { state: "failed", problem } }),
  ).toEqual({ state: "failed", problem });
});

test("an answer about another group is not there yet, or has failed", () => {
  const answer = answered("flagged", [before]);
  expect(ofGroup(answer, "validation")).toBe(answer);
  expect(ofGroup(answer, "watch")).toEqual(LOADING);
  expect(ofGroup({ ...answer, problem }, "watch")).toEqual({ state: "failed", problem });
});
