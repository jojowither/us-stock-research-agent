/** Invented answers of the API for tests. No Company, quote or number here is real. */

import type {
  CallSignal,
  ComingCall,
  ComingCalls,
  ExpectedCall,
  FigureResult,
  Freshness,
  Hold,
  JudgedExpectation,
  LatestCalls,
  ListedCall,
  OutlookResult,
  PublishedNumbers,
  ReleaseNumbers,
} from "../api/api";
import type { StoryLinks } from "../CallLink";

/** Links whose address names the call and which lead nowhere. */
export const noLinks: StoryLinks = {
  address: (ticker, quarter) => `/?company=${ticker}&quarter=${quarter}`,
  open: () => {},
};

export const allFresh: Freshness = {
  companies: 90,
  looked_for_at: "2027-01-27T00:10:00Z",
  not_looked_for: [],
  prices_until: "2027-01-26",
  prices_due_until: "2027-01-25",
  prices_behind: [],
  prices_checked_from: "2026-01-01",
  prices_with_gaps: [],
};

export const nothingPublished: PublishedNumbers = { reported_earlier: false };

/** What the API says of a release without a Release Reading. */
export const nothingReleased: ReleaseNumbers = {
  is_outdated: false,
  outlook: "not_known",
  eps_basis: "not_known",
  eps_basis_not_stated: [],
  refused: [],
};

/** A quarter whose release came without the one before it stored. */
export const nothingBefore: OutlookResult = {
  quarter_before: "2026Q3",
  figures: [],
  not_compared: "no_release_before",
};

/** Revenue of 43 million, for which 38 to 42 million were expected. */
export const revenueAbove: FigureResult = {
  figure: "revenue",
  expected: { low: "38000000", high: "42000000", quote: "We expected $38 to $42 million." },
  reported: "43000000",
  against: "above",
  percent_from_midpoint: 7.5,
  usd_from_midpoint: null,
  not_compared: null,
};

/** The only reading of its call, which counts. */
const onlyReading = {
  standing: "counts",
  readings_made: 1,
  migrated: false,
  overwrote_an_earlier_one: false,
} satisfies ListedCall["record"];

/** When and with what a read call was read. */
export const readBefore = {
  read_at: "2027-01-27T09:00:00Z",
  in_time: true,
  model: "made-up-model",
  instructions_hash: "made-up",
  had_previous_call: true,
  had_release: true,
  record: onlyReading,
} satisfies Partial<ListedCall>;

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
    hold: null,
    doubt: null,
    caution_score: 0,
    flagged: false,
    signals: [],
    ...readBefore,
    previous_score: null,
    previous_flagged: null,
    next_score: null,
    next_flagged: null,
    transcript_requests: {
      answered: 1,
      last_answered_at: "2027-01-27T08:00:00Z",
      failed: 0,
      last_failed_at: null,
    },
    published: nothingPublished,
    release: nothingReleased,
    outlook_result: nothingBefore,
    eps_pair_basis: null,
    eps_pair_not_shown: null,
    ...changes,
  };
}

export const doubt: NonNullable<ListedCall["doubt"]> = {
  reason: "no_closing_words",
  what: "the transcript may be cut off",
  why: "it has no closing words at its end",
};

export const HOLD: Hold = {
  fiscal_quarter: "2026Q4",
  reason: "no_prepared_remarks",
  what: "the source sent another call's transcript",
  why: "it has few words before the questions",
};

export const unread = (state: Exclude<ListedCall["state"], "read">): Partial<ListedCall> => ({
  state,
  caution_score: null,
  flagged: null,
  signals: null,
  read_at: null,
  in_time: null,
  model: null,
  instructions_hash: null,
  had_previous_call: null,
  had_release: null,
  record: null,
});

export function listing(changes: Partial<LatestCalls> = {}): LatestCalls {
  return {
    group: "validation",
    quarters: "newest",
    industries: [{ industry: "evtol", companies: 1, unread: 0, unannounced: [] }],
    flag_score: 2,
    weights: {
      guidance_cut: 3,
      customer_delay: 2,
      milestone_delay: 2,
      funding_pressure: 2,
      cautious_tone: 1,
    },
    looked_for: [
      "guidance_cut",
      "cautious_tone",
      "customer_delay",
      "milestone_delay",
      "funding_pressure",
    ],
    hand_check: null,
    unreadable: 0,
    held: [],
    calls: [listedCall()],
    ...changes,
  };
}

/** A call estimated for the Tuesday after `comingCalls` was asked for, whose last one was read
 * and holds no signal. */
export function comingCall(changes: Partial<ComingCall> = {}): ComingCall {
  const { ticker = "KAT", name = "Kestrel Air Taxi", industry = "evtol", group } = changes;
  return {
    ticker,
    name,
    industry,
    group: group ?? "validation",
    fiscal_quarter: "2026Q4",
    expected_on: "2027-01-26",
    last_year_on: "2026-01-27",
    overdue: false,
    last_call: listedCall({
      ticker,
      name,
      industry,
      group: group ?? "validation",
      fiscal_quarter: "2026Q3",
      announced_at: "2026-10-27T20:05:00Z",
    }),
    past_reactions: [],
    ...changes,
  };
}

export function comingCalls(changes: Partial<ComingCalls> = {}): ComingCalls {
  return {
    as_of: "2027-01-24",
    days_ahead: 14,
    days_overdue: 14,
    weights: listing().weights,
    flag_score: listing().flag_score,
    calls: [comingCall()],
    without_estimate: [],
    not_listed: [],
    ...changes,
  };
}

/** An entry that counts, written two days before `comingCall`'s estimated day. */
export function entry(changes: Partial<JudgedExpectation> = {}): JudgedExpectation {
  return {
    results: "above",
    next_outlook: "worse",
    confidence: "medium",
    note: "",
    written_at: "2027-01-24T01:00:00Z",
    standing: "counts",
    ...changes,
  };
}

/** What was expected of `comingCall`, which is not announced yet. */
export function expectedCall(changes: Partial<ExpectedCall> = {}): ExpectedCall {
  return {
    ticker: "KAT",
    name: "Kestrel Air Taxi",
    group: "validation",
    fiscal_quarter: "2026Q4",
    entries: [entry()],
    call: null,
    ...changes,
  };
}
