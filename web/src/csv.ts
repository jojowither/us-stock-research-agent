/** How a value and a file are written as CSV: ISO dates, numbers without a unit or rounding, and
 * an empty cell for what is not known. */

import type { ListedCall, SignalKind } from "./api/api";
import { holdInWords } from "./words";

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
export function inNewYork(moment: string): string {
  const parts = newYork.formatToParts(new Date(moment));
  const of = (type: Intl.DateTimeFormatPartTypes) => parts.find((p) => p.type === type)?.value;
  const offset = of("timeZoneName")?.replace("GMT", "");
  return `${of("year")}-${of("month")}-${of("day")}T${of("hour")}:${of("minute")}:${of("second")}${fractionOf(moment)}${offset}`;
}

/** A Date has no microseconds. Python writes all six digits, or none for a whole second. */
function fractionOf(moment: string): string {
  const digits = /\.(\d+)/.exec(moment)?.[1]?.padEnd(6, "0") ?? "";
  return Number(digits) === 0 ? "" : `.${digits}`;
}

/** "2027-01-28T01:20:00+00:00" for a moment from the API. */
export const inUtc = (moment: string) =>
  `${new Date(moment).toISOString().slice(0, 19)}${fractionOf(moment)}+00:00`;

/** A number that is a float in the API, as Python writes it: 1.0, -0.0, 5e-05. JSON.parse keeps
 * none of that. Beyond 1e16 the two differ, which no percent reaches. */
function float(value: number): string {
  if (Object.is(value, -0)) return "-0.0";
  if (Number.isInteger(value)) return `${value}.0`;
  if (Math.abs(value) >= 1e-4) return String(value);
  return value.toExponential().replace(/e-(\d)$/, "e-0$1");
}

export const floatOrNull = (value: number | null | undefined) =>
  value == null ? null : float(value);

export function kinds(call: ListedCall, isNew: boolean): string | null {
  if (call.signals === null) return null;
  const found = call.signals.filter((signal) => signal.new_in_call === isNew);
  return [...new Set<SignalKind>(found.map((signal) => signal.kind))].join(" ") || "none";
}

/** "2026Q4: the source sent another call's transcript, as it ...", when that keeps the score away. */
export const held = ({ hold }: ListedCall): string | null =>
  hold && `${hold.fiscal_quarter}: ${holdInWords(hold)}`;

export const truth = (value: boolean) => (value ? "True" : "False");
export const truthOrNull = (value: boolean | null) => (value === null ? null : truth(value));
export const known = (value: string) => (value === "not_known" ? null : value);

export type Cell = string | number | null | undefined;

export type Column<Row> = [name: string, cell: (row: Row) => Cell];

const NUMBER = /^[+-]?[0-9]+(\.[0-9]+)?(e[+-]?[0-9]+)?$/i;

/** A spreadsheet runs a text that starts like this as a formula, unless a ' stands before it. A
 * number stays as it is, also one that is kept as text. */
const guarded = (text: string) =>
  /^[=+\-@\t\r]/.test(text) && !NUMBER.test(text) ? `'${text}` : text;

const quoted = (cell: Cell) => {
  const text = guarded(String(cell ?? ""));
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
};

/** One line of names, then one for each row. */
export function csvOf<Row>(columns: Column<Row>[], rows: Row[]): string {
  const lines = [
    columns.map(([name]) => name),
    ...rows.map((row) => columns.map(([, cell]) => cell(row))),
  ];
  return lines.map((line) => `${line.map(quoted).join(",")}\n`).join("");
}

/** The address of a link that downloads `text`. */
export const csvAddress = (text: string) =>
  `data:text/csv;charset=utf-8,${encodeURIComponent(text)}`;
