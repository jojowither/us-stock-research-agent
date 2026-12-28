/** The list as a CSV file, with the same columns as the Streamlit page's (ui/listed_calls.py). */

import type { ListedCall } from "../api/api";
import {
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
import { notCompared } from "../lead/releaseWords";

const columnsFor = (positionUsd: number): Column<ListedCall>[] => [
  ["ticker", (call) => call.ticker],
  ["name", (call) => call.name],
  ["industry", (call) => call.industry],
  ["fiscal_quarter", (call) => call.fiscal_quarter],
  ["announced_at", (call) => call.announced_at && inNewYork(call.announced_at)],
  ["state", (call) => call.state],
  ["caution_score", (call) => call.caution_score],
  ["flagged", (call) => truthOrNull(call.flagged)],
  ["previous_score", (call) => call.previous_score],
  ["new_signals", (call) => kinds(call, true)],
  ["known_signals", (call) => kinds(call, false)],
  ["reported_eps", (call) => call.published.eps?.reported],
  ["estimated_eps", (call) => call.published.eps?.estimated],
  ["reaction_from", (call) => call.published.reaction_from],
  ["entry_day", (call) => call.published.entry_day],
  ["deadline", ({ published }) => published.deadline && inNewYork(published.deadline)],
  ["reaction_percent", (call) => floatOrNull(call.published.reaction)],
  ["reaction_vs_peers_percent", (call) => floatOrNull(call.published.reaction_vs_peers)],
  // Only the EPS result says when the results were reported.
  ["reported_earlier", ({ published }) => published.eps && truth(published.reported_earlier)],
  ["position_usd", () => positionUsd],
  ["cost_percent", (call) => floatOrNull(call.published.trading_cost?.percent)],
  [
    "position_percent_of_volume",
    (call) => floatOrNull(call.published.trading_cost?.share_of_volume),
  ],
  ["read_at", (call) => call.read_at && inNewYork(call.read_at)],
  ["in_time", (call) => truthOrNull(call.in_time)],
  ["model", (call) => call.model],
  ["instructions_hash", (call) => call.instructions_hash],
  ["reaction_days", (call) => call.published.reaction_days],
  ["opening_gap_percent", (call) => floatOrNull(call.published.opening_gap)],
  [
    "reaction_vs_watch_group_percent",
    (call) => floatOrNull(call.published.reaction_vs_watch_group),
  ],
  ["outlook", (call) => known(call.release.outlook)],
  ["next_quarter_change_percent", (call) => floatOrNull(call.release.next_quarter_change)],
  ["next_quarter_not_compared", (call) => notCompared(call.release)],
  ["eps_basis", (call) => known(call.release.eps_basis)],
  ["eps_pair_basis", (call) => call.eps_pair_basis],
  ["read_with_previous_call", (call) => truthOrNull(call.had_previous_call)],
  ["read_with_release", (call) => truthOrNull(call.had_release)],
  ["reading_standing", ({ record }) => record?.standing],
  ["readings_made", ({ record }) => record?.readings_made],
  ["made_by_a_version_keeping_one_reading", ({ record }) => record && truth(record.migrated)],
  [
    "overwrote_an_earlier_reading",
    ({ record }) => record && truth(record.overwrote_an_earlier_one),
  ],
  ["held_transcript", held],
];

/** Every column of every call. */
export const asCsv = (calls: ListedCall[], positionUsd: number): string =>
  csvOf(columnsFor(positionUsd), calls);
