/** The list as a CSV file, with the same columns as the Streamlit page's (ui/listed_calls.py). */

import type { ListedCall, SignalKind } from "../api/api";

const newYork = new Intl.DateTimeFormat("en-GB", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
  timeZoneName: "longOffset",
});

/** "2027-01-27T20:20:00-05:00" for a moment from the API. */
function inNewYork(moment: string): string {
  const parts = newYork.formatToParts(new Date(moment));
  const of = (type: Intl.DateTimeFormatPartTypes) => parts.find((p) => p.type === type)?.value;
  const offset = of("timeZoneName")?.replace("GMT", "");
  // A Date has no microseconds. Python writes all six digits, or none for a whole second.
  const digits = /\.(\d+)/.exec(moment)?.[1]?.padEnd(6, "0") ?? "";
  const fraction = Number(digits) === 0 ? "" : `.${digits}`;
  return `${of("year")}-${of("month")}-${of("day")}T${of("hour")}:${of("minute")}:${of("second")}${fraction}${offset}`;
}

/** A number that is a float in the API, as Python writes it: 1.0, -0.0, 5e-05. JSON.parse keeps
 * none of that. Beyond 1e16 the two differ, which no percent reaches. */
function float(value: number): string {
  if (Object.is(value, -0)) return "-0.0";
  if (Number.isInteger(value)) return `${value}.0`;
  if (Math.abs(value) >= 1e-4) return String(value);
  return value.toExponential().replace(/e-(\d)$/, "e-0$1");
}

const floatOrNull = (value: number | null | undefined) => (value == null ? null : float(value));

function kinds(call: ListedCall, isNew: boolean): string | null {
  if (call.signals === null) return null;
  const found = call.signals.filter((signal) => signal.new_in_call === isNew);
  return [...new Set<SignalKind>(found.map((signal) => signal.kind))].join(" ") || "none";
}

const truth = (value: boolean) => (value ? "True" : "False");
const truthOrNull = (value: boolean | null) => (value === null ? null : truth(value));
const known = (value: string) => (value === "not_known" ? null : value);

type Cell = string | number | null | undefined;

const COLUMNS: [name: string, cell: (call: ListedCall, positionUsd: number) => Cell][] = [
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
  ["position_usd", (_, positionUsd) => positionUsd],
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
  ["eps_basis", (call) => known(call.release.eps_basis)],
];

const quoted = (cell: Cell) => {
  const text = String(cell ?? "");
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
};

/** Every column of every call: ISO dates, numbers without a unit or rounding, and an empty cell
 * for what is not known. */
export function asCsv(calls: ListedCall[], positionUsd: number): string {
  const rows = [
    COLUMNS.map(([name]) => name),
    ...calls.map((call) => COLUMNS.map(([, cell]) => cell(call, positionUsd))),
  ];
  return rows.map((row) => `${row.map(quoted).join(",")}\n`).join("");
}
