/** The coming calls as a CSV file: one row for a Company, with the figures, states and
 * quotes that the page shows of it. The explanations of the signals are left to the page. */

import type { ComingCall, ComingCalls, ComingCompany, ListedCall, PastReaction } from "../api/api";
import {
  type Cell,
  type Column,
  csvOf,
  floatOrNull,
  held,
  inNewYork,
  kinds,
  known,
  truth,
  truthOrNull,
} from "../csv";
import { heaviestFirst } from "../lead/headline";
import { notCompared, releaseQuotes } from "../lead/releaseWords";
import { shorten } from "../lead/Signals";
import { outlookAlone } from "./outlookAlone";

/** `call` is null for a Company without an estimate. */
interface Row {
  company: ComingCompany;
  call: ComingCall | null;
}

const last =
  (cell: (call: ListedCall) => Cell) =>
  ({ call }: Row): Cell =>
    call?.last_call && cell(call.last_call);

const quotes = ({ signals }: ListedCall) =>
  signals
    ?.flatMap(({ kind, evidence }) =>
      evidence.map(({ source, quote }) => `${kind} (${source}): ${shorten(quote)}`),
    )
    .join(" | ");

/** As many as the API sends at most. */
const REACTIONS = 5;

function reactionColumns(index: number): Column<Row>[] {
  const of =
    (cell: (reaction: PastReaction) => Cell) =>
    ({ call }: Row): Cell => {
      const reaction = call?.past_reactions[index];
      return reaction && cell(reaction);
    };
  const name = `reaction_${index + 1}`;
  return [
    [`${name}_fiscal_quarter`, of((r) => r.fiscal_quarter)],
    [`${name}_announced_at`, of((r) => inNewYork(r.announced_at))],
    [`${name}_percent`, of((r) => floatOrNull(r.reaction))],
    [`${name}_vs_peers_percent`, of((r) => floatOrNull(r.reaction_vs_peers))],
    [`${name}_days`, of((r) => r.reaction_days)],
    [`${name}_reported_earlier`, of((r) => truth(r.reported_earlier))],
  ];
}

const COLUMNS: Column<Row>[] = [
  ["ticker", ({ company }) => company.ticker],
  ["name", ({ company }) => company.name],
  ["industry", ({ company }) => company.industry],
  ["group", ({ company }) => company.group],
  ["fiscal_quarter", ({ call }) => call?.fiscal_quarter],
  ["estimated_day", ({ call }) => call?.expected_on],
  ["announced_last_year_on", ({ call }) => call?.last_year_on],
  ["estimated_day_has_passed", ({ call }) => call && truth(call.overdue)],
  ["last_fiscal_quarter", last((call) => call.fiscal_quarter)],
  ["last_announced_at", last((call) => call.announced_at && inNewYork(call.announced_at))],
  ["last_state", ({ call }) => call && (call.last_call?.state ?? "not_announced")],
  [
    "last_transcript_asked_at",
    last(({ transcript_requests: { last_answered_at, last_failed_at } }) => {
      // Moments of one form, so their texts sort by time.
      const newest = [last_answered_at, last_failed_at]
        .filter((at) => at !== null)
        .toSorted()
        .at(-1);
      return newest && inNewYork(newest);
    }),
  ],
  ["last_caution_score", last((call) => call.caution_score)],
  ["last_flagged", last((call) => truthOrNull(call.flagged))],
  ["last_new_signals", last((call) => kinds(call, true))],
  ["last_known_signals", last((call) => kinds(call, false))],
  ["last_quotes", last(quotes)],
  ["last_read_at", last((call) => call.read_at && inNewYork(call.read_at))],
  ["last_model", last((call) => call.model)],
  ["last_in_time", last((call) => truthOrNull(call.in_time))],
  ["last_read_with_previous_call", last((call) => truthOrNull(call.had_previous_call))],
  ["last_read_with_release", last((call) => truthOrNull(call.had_release))],
  ["last_reading_standing", last((call) => call.record?.standing)],
  [
    "last_overwrote_an_earlier_reading",
    last((call) => call.record && truth(call.record.overwrote_an_earlier_one)),
  ],
  ["last_held_transcript", last(held)],
  ["release_read_at", last(({ release }) => release.read_at && inNewYork(release.read_at))],
  ["outlook", last(({ release }) => known(release.outlook))],
  ["outlook_period", last(({ release }) => release.next_quarter?.period)],
  ["outlook_revenue_low", last(({ release }) => release.next_quarter?.revenue?.low)],
  ["outlook_revenue_high", last(({ release }) => release.next_quarter?.revenue?.high)],
  ["outlook_eps_gaap_low", last(({ release }) => release.next_quarter?.eps_gaap?.low)],
  ["outlook_eps_gaap_high", last(({ release }) => release.next_quarter?.eps_gaap?.high)],
  ["outlook_eps_non_gaap_low", last(({ release }) => release.next_quarter?.eps_non_gaap?.low)],
  ["outlook_eps_non_gaap_high", last(({ release }) => release.next_quarter?.eps_non_gaap?.high)],
  ["outlook_change_percent", last(({ release }) => floatOrNull(release.next_quarter_change))],
  ["outlook_not_compared", last(({ release }) => notCompared(release))],
  ["outlook_year", last(({ release }) => release.year?.period)],
  ["outlook_year_revenue_low", last(({ release }) => release.year?.revenue?.low)],
  ["outlook_year_revenue_high", last(({ release }) => release.year?.revenue?.high)],
  ["outlook_year_eps_gaap_low", last(({ release }) => release.year?.eps_gaap?.low)],
  ["outlook_year_eps_gaap_high", last(({ release }) => release.year?.eps_gaap?.high)],
  ["outlook_year_eps_non_gaap_low", last(({ release }) => release.year?.eps_non_gaap?.low)],
  ["outlook_year_eps_non_gaap_high", last(({ release }) => release.year?.eps_non_gaap?.high)],
  ["outlook_refused", last(({ release }) => release.refused.join(" "))],
  [
    "outlook_quotes",
    last(({ release }) =>
      releaseQuotes(outlookAlone(release))
        .map(({ quote }) => shorten(quote))
        .join(" | "),
    ),
  ],
  ...Array.from({ length: REACTIONS }, (_, index) => reactionColumns(index)).flat(),
];

/** With the signals in the order of the page. */
function ordered(call: ComingCall, weights: ComingCalls["weights"]): ComingCall {
  const { last_call } = call;
  if (!last_call?.signals) return call;
  return {
    ...call,
    last_call: { ...last_call, signals: heaviestFirst(last_call.signals, weights) },
  };
}

export const asCsv = (
  weights: ComingCalls["weights"],
  calls: ComingCall[],
  withoutEstimate: ComingCompany[],
): string =>
  csvOf(COLUMNS, [
    ...calls.map((call) => ({ company: call, call: ordered(call, weights) })),
    ...withoutEstimate.map((company) => ({ company, call: null })),
  ]);
