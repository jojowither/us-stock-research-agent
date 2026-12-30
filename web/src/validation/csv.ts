/** The measured calls as a CSV file: every column, and what each rule decided on. */

import type { MeasuredCall, SignalKind, ValidationRule } from "../api/api";
import { type Column, csvOf, floatOrNull, inUtc, truth, truthOrNull } from "../csv";
import { notCompared } from "../lead/releaseWords";

/** Every kind has its columns, found or not, so that a file does not depend on what was found. */
const KINDS = [
  "guidance_cut",
  "cautious_tone",
  "customer_delay",
  "milestone_delay",
  "funding_pressure",
] as const satisfies SignalKind[];
const RULES = [
  "baseline",
  "baseline_plus_signals",
  "signals_only",
] as const satisfies ValidationRule[];

/** Two columns of each kind, so that a model can use them as they are. A kind found more than once
 * is new when one of them is, as the caution score counts it. */
const signalColumns = KINDS.flatMap((kind): Column<MeasuredCall>[] => [
  [`signal_${kind}`, ({ signals }) => truth(signals.some((s) => s.kind === kind))],
  [
    `signal_${kind}_new`,
    ({ signals }) => truth(signals.some((s) => s.kind === kind && s.new_in_call)),
  ],
]);

const COLUMNS: Column<MeasuredCall>[] = [
  ["ticker", (call) => call.ticker],
  ["fiscal_quarter", (call) => call.fiscal_quarter],
  ["announced_at", (call) => inUtc(call.announced_at)],
  ["entry_day", (call) => call.entry_day],
  ["trading_days", ({ main }) => main.trading_days],
  ["exit_day", ({ main }) => main.exit_day],
  ["return_percent", ({ main }) => floatOrNull(main.own)],
  ["peers_mean_percent", ({ main }) => floatOrNull(main.peers_mean)],
  ["relative_percent", ({ main }) => floatOrNull(main.relative)],
  ["relative_without_announcing_percent", (call) => floatOrNull(call.relative_without_announcing)],
  ["beta", (call) => floatOrNull(call.beta)],
  ["relative_beta_adjusted_percent", (call) => floatOrNull(call.relative_beta_adjusted)],
  ["later_trading_days", ({ secondary }) => secondary?.trading_days],
  ["later_exit_day", ({ secondary }) => secondary?.exit_day],
  ["later_return_percent", ({ secondary }) => floatOrNull(secondary?.own)],
  ["later_peers_mean_percent", ({ secondary }) => floatOrNull(secondary?.peers_mean)],
  ["later_relative_percent", ({ secondary }) => floatOrNull(secondary?.relative)],
  ["own_eps_basis", (call) => call.eps_condition.basis],
  ["own_eps_reported", (call) => call.eps_condition.reported],
  ["own_eps_outlook_low", (call) => call.eps_condition.low],
  ["own_eps_outlook_high", (call) => call.eps_condition.high],
  ["own_eps_not_known", (call) => call.eps_condition.not_known],
  ["source_eps_reported", ({ eps }) => eps?.reported],
  ["source_eps_estimated", ({ eps }) => eps?.estimated],
  ["eps_pair_basis", (call) => call.eps_pair_basis],
  ["release_guidance", (call) => call.release_guidance],
  ["outlook", (call) => call.outlook],
  ["next_quarter_change_percent", (call) => floatOrNull(call.next_quarter_change)],
  ["next_quarter_not_compared", notCompared],
  ["reaction_percent", (call) => floatOrNull(call.reaction)],
  ["reaction_vs_peers_percent", (call) => floatOrNull(call.reaction_vs_peers)],
  ...signalColumns,
  ["caution_score", (call) => call.caution_score],
  ...RULES.map(
    (rule): Column<MeasuredCall> => [
      `avoided_by_${rule}`,
      (call) => truth(call.avoided_by.includes(rule)),
    ],
  ),
  ["avoided_by_old_definition", (call) => truthOrNull(call.avoided_by_old_definition)],
  ["avoided_with_new_period_outlook", (call) => truthOrNull(call.avoided_with_new_period_outlook)],
  ["avoided_with_analysts_estimate", (call) => truth(call.avoided_with_analysts_estimate)],
  ["read_at", (call) => inUtc(call.read_at)],
  ["in_time", (call) => truth(call.in_time)],
  ["opening_gap_percent", (call) => floatOrNull(call.opening_gap)],
  ["cost_percent", (call) => floatOrNull(call.cost_percent)],
  ["peers", ({ peers }) => peers.map((peer) => peer.ticker).join(" ")],
  [
    "peers_announced",
    ({ peers }) =>
      peers
        .filter((peer) => peer.announced)
        .map((peer) => peer.ticker)
        .join(" "),
  ],
];

export function asCsv(calls: MeasuredCall[]): string {
  const unknown = calls
    .flatMap((call) => call.signals)
    .find(({ kind }) => !(KINDS as readonly string[]).includes(kind));
  // A file that leaves it out would look complete.
  if (unknown) throw new Error(`no column for the signal ${unknown.kind}`);
  return csvOf(COLUMNS, calls);
}
