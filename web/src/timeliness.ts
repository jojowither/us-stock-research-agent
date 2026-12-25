/** Whether a reading was In Time. The API decides it; the page only says how late a backtest was. */

import type { PublishedNumbers } from "./api/api";

export interface ReadAt {
  read_at: string | null;
  in_time: boolean | null;
  published: Pick<PublishedNumbers, "deadline">;
}

const HOUR = 3_600_000;

const count = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"}`;

/** "6 days" from the deadline to the reading; null when that is not known or not after it. */
function late({ read_at, published: { deadline } }: ReadAt): string | null {
  if (!read_at || !deadline) return null;
  const hours = Math.floor((Date.parse(read_at) - Date.parse(deadline)) / HOUR);
  if (hours < 0) return null;
  if (hours < 1) return "under 1 hour";
  return hours < 24 ? count(hours, "hour") : count(Math.floor(hours / 24), "day");
}

/** "Backtest: read 6 days after the deadline"; null for a call that is not read. */
export function timeliness(call: ReadAt): string | null {
  if (call.read_at === null) return null;
  if (call.in_time === null) return "Not known whether in time";
  if (call.in_time) return "In time";
  const time = late(call);
  return time ? `Backtest: read ${time} after the deadline` : "Backtest";
}

/** The same for a row of a list: "Backtest, 6 days late". */
export function timelinessInShort(call: ReadAt): string | null {
  const time = call.in_time === false ? late(call) : null;
  return time ? `Backtest, ${time} late` : timeliness(call);
}
