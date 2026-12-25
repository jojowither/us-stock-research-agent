/** Invented answers of the API for tests. No Company, quote or number here is real. */

import type { CallSignal, LatestCalls, ListedCall, PublishedNumbers } from "../api/api";

export const nothingPublished: PublishedNumbers = { reported_earlier: false };

export const milestoneDelay: CallSignal = {
  kind: "milestone_delay",
  new_in_call: true,
  explanation: "The first flight moves by two quarters.",
  evidence: [{ source: "call", quote: "We now expect the first flight in the fourth quarter." }],
};

/** A read call without a signal; `unread` makes one that has no reading. */
export function listedCall(changes: Partial<ListedCall> = {}): ListedCall {
  return {
    ticker: "KAT",
    name: "Kestrel Air Taxi",
    industry: "evtol",
    group: "validation",
    fiscal_quarter: "2026Q4",
    announced_at: "2027-01-26T21:05:00Z",
    state: "read",
    caution_score: 0,
    flagged: false,
    signals: [],
    previous_score: null,
    published: nothingPublished,
    ...changes,
  };
}

export const unread = (state: Exclude<ListedCall["state"], "read">): Partial<ListedCall> => ({
  state,
  caution_score: null,
  flagged: null,
  signals: null,
});

export function listing(changes: Partial<LatestCalls> = {}): LatestCalls {
  return {
    group: "validation",
    industries: [{ industry: "evtol", companies: 1, unread: 0, unannounced: [] }],
    flag_score: 2,
    weights: {
      guidance_cut: 3,
      customer_delay: 2,
      milestone_delay: 2,
      funding_pressure: 2,
      cautious_tone: 1,
    },
    unreadable: 0,
    calls: [listedCall()],
    ...changes,
  };
}
