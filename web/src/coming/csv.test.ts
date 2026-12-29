import { expect, test } from "vitest";
import type { ComingCall } from "../api/api";
import {
  comingCall,
  comingCalls,
  listedCall,
  milestoneDelay,
  nothingReleased,
  unread,
} from "../testing/invented";
import { asCsv } from "./csv";

/** The one row of a call, by the names of the columns. No cell here holds a comma or a quote. */
function row(call: ComingCall): Record<string, string> {
  const [names, values] = asCsv(comingCalls().weights, [call], []).trimEnd().split("\n");
  const cells = values?.split(",") ?? [];
  return Object.fromEntries(
    (names?.split(",") ?? []).map((name, index) => [name, cells[index] ?? ""]),
  );
}

const range = (low: string, high: string, quote: string) => ({ low, high, quote });
const reaction = {
  fiscal_quarter: "2026Q3",
  announced_at: "2026-10-27T20:05:00Z",
  reaction: -6.254,
  reaction_vs_peers: null,
  peers_with_prices: null,
  peers: null,
  reaction_days: 2,
  reported_earlier: true,
};

test("a row holds everything the page shows of a call, without rounding", () => {
  const cells = row(
    comingCall({
      last_call: listedCall({
        fiscal_quarter: "2026Q3",
        announced_at: "2026-10-27T20:05:00Z",
        caution_score: 2,
        flagged: true,
        signals: [milestoneDelay],
        release: {
          ...nothingReleased,
          read_at: "2026-10-29T09:00:00Z",
          outlook: "lowered",
          next_quarter: {
            period: "2026Q4",
            revenue: range("38000000", "42000000", "We expect $38 to $42 million."),
            eps_gaap: range("-0.20", "-0.20", "A loss of $0.20."),
          },
          next_quarter_change: -6.9767,
          refused: ["next_quarter_eps_non_gaap"],
        },
      }),
      past_reactions: [reaction],
    }),
  );
  expect(cells).toMatchObject({
    ticker: "KAT",
    name: "Kestrel Air Taxi",
    industry: "evtol",
    group: "validation",
    fiscal_quarter: "2026Q4",
    estimated_day: "2027-01-26",
    announced_last_year_on: "2026-01-27",
    estimated_day_has_passed: "False",
    last_fiscal_quarter: "2026Q3",
    last_announced_at: "2026-10-27T16:05:00-04:00",
    last_state: "read",
    last_caution_score: "2",
    last_flagged: "True",
    last_new_signals: "milestone_delay",
    last_known_signals: "none",
    last_quotes: "milestone_delay (call): We now expect the first flight in the fourth quarter.",
    last_read_at: "2027-01-27T04:00:00-05:00",
    last_model: "made-up-model",
    last_in_time: "True",
    last_read_with_previous_call: "True",
    last_read_with_release: "True",
    last_reading_standing: "counts",
    last_overwrote_an_earlier_reading: "False",
    last_held_transcript: "",
    release_read_at: "2026-10-29T05:00:00-04:00",
    outlook: "lowered",
    outlook_period: "2026Q4",
    outlook_revenue_low: "38000000",
    outlook_revenue_high: "42000000",
    outlook_eps_gaap_low: "-0.20",
    outlook_eps_non_gaap_low: "",
    outlook_change_percent: "-6.9767",
    outlook_not_compared: "",
    outlook_refused: "next_quarter_eps_non_gaap",
    outlook_quotes: "We expect $38 to $42 million. | A loss of $0.20.",
    reaction_1_fiscal_quarter: "2026Q3",
    reaction_1_announced_at: "2026-10-27T16:05:00-04:00",
    reaction_1_percent: "-6.254",
    reaction_1_vs_peers_percent: "",
    reaction_1_days: "2",
    reaction_1_reported_earlier: "True",
    reaction_2_percent: "",
    reaction_5_days: "",
  });
});

test("a text that a spreadsheet would run as a formula is guarded, a number is not", () => {
  const evidence = [{ source: "call" as const, quote: "-Orders remain slow." }];
  const cells = row(
    comingCall({
      name: "=1+1",
      last_call: listedCall({
        signals: [{ ...milestoneDelay, evidence }],
        release: {
          ...nothingReleased,
          read_at: "2026-10-29T09:00:00Z",
          next_quarter: {
            period: "2026Q4",
            eps_gaap: range("-0.20", "-0.10", "- A loss of $0.20 to $0.10."),
          },
          next_quarter_change: -6.9767,
        },
      }),
    }),
  );
  expect(cells).toMatchObject({
    name: "'=1+1",
    outlook_quotes: "'- A loss of $0.20 to $0.10.",
    outlook_eps_gaap_low: "-0.20",
    outlook_change_percent: "-6.9767",
  });
});

test("an outlook that is not compared has the reason in place of a percentage", () => {
  const release = {
    ...nothingReleased,
    next_quarter_change: null,
    next_quarter_not_compared: "scope_changed" as const,
  };
  const text = asCsv(
    comingCalls().weights,
    [comingCall({ last_call: listedCall({ release }) })],
    [],
  );
  expect(text).toContain(
    ',,"not compared: it differs by more than 40%, so the scope has probably changed, for example by a merger",',
  );
});

test.each(["=", "+", "-", "@", "\t", "\r"])("a text that starts with %j is guarded", (start) => {
  const nil = { ticker: "NIL", name: `${start}x`, industry: "space", group: "watch" as const };
  expect(asCsv(comingCalls().weights, [], [nil])).toMatch(`'${start}x`);
});

test("an unread last call has its state and no score, signal or record", () => {
  const cells = row(
    comingCall({ last_call: listedCall({ ...unread("not_asked_yet"), fiscal_quarter: "2026Q3" }) }),
  );
  expect(cells.last_state).toBe("not_asked_yet");
  for (const name of ["score", "flagged", "new_signals", "known_signals", "quotes", "read_at"]) {
    const full = `last_${name === "score" ? "caution_score" : name}`;
    expect([full, cells[full]]).toEqual([full, ""]);
  }
  expect(cells.outlook).toBe("");
});

test("the newest request for the last call's transcript has its time, answered or not", () => {
  const transcript_requests = {
    answered: 1,
    last_answered_at: "2026-12-24T00:00:00Z",
    failed: 1,
    last_failed_at: "2026-12-25T00:09:09Z",
  };
  const last_call = listedCall({ ...unread("waiting_for_transcript"), transcript_requests });
  expect(row(comingCall({ last_call })).last_transcript_asked_at).toBe("2026-12-24T19:09:09-05:00");
});

test("without a last call its cells are empty and the state says why", () => {
  expect(row(comingCall({ last_call: null }))).toMatchObject({
    last_fiscal_quarter: "",
    last_state: "not_announced",
    last_caution_score: "",
  });
});

test("a Company without an estimate has a row with nothing but its name", () => {
  const nil = { ticker: "NIL", name: "Nil Rockets", industry: "space", group: "watch" as const };
  const [, line] = asCsv(comingCalls().weights, [], [nil]).trimEnd().split("\n");
  expect(line).toMatch(/^NIL,Nil Rockets,space,watch,+$/);
});

test("the heaviest new signal comes first, as on the page", () => {
  const tone = {
    ...milestoneDelay,
    kind: "cautious_tone" as const,
    evidence: [{ source: "call" as const, quote: "Orders remain slow." }],
  };
  const cells = row(comingCall({ last_call: listedCall({ signals: [tone, milestoneDelay] }) }));
  expect(cells.last_new_signals).toBe("milestone_delay cautious_tone");
  expect(cells.last_quotes).toMatch(/^milestone_delay .* \| cautious_tone \(call\): Orders/);
});
