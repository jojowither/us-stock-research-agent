/** Days as they are where the shares trade, and moments as they are in Taiwan. */

import { useEffect, useState } from "react";

const MINUTE = 60_000;

const partsIn = (timeZone: string) => {
  const format = new Intl.DateTimeFormat("en-GB", {
    timeZone,
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  return (moment: Date) =>
    Object.fromEntries(format.formatToParts(moment).map(({ type, value }) => [type, value]));
};
const inTaiwan = partsIn("Asia/Taipei");
const inUtc = partsIn("UTC");

/** Writes a moment's date in a time zone as YYYY-MM-DD, as this one common locale does. */
export function isoDateIn(timeZone: string): (moment: Date) => string {
  const format = new Intl.DateTimeFormat("en-CA", { timeZone });
  return (moment) => format.format(moment);
}
const inNewYork = isoDateIn("America/New_York");

/** The YYYY-MM-DD in New York of a moment from the API; a UTC date can be a day later. */
export const newYorkDate = (moment: string) => inNewYork(new Date(moment));

/** "Wed 27 Jan 2027" for a YYYY-MM-DD. */
export function day(date: string): string {
  const { weekday, day, month, year } = inUtc(new Date(`${date}T00:00Z`));
  return `${weekday?.slice(0, 3)} ${day} ${month?.slice(0, 3)} ${year}`;
}

/** "Thursday 28 January 2027, 21:00" in Taiwan. */
export function taiwanTime(moment: Date): string {
  const { weekday, day, month, year, hour, minute } = inTaiwan(moment);
  return `${weekday} ${day} ${month} ${year}, ${hour}:${minute}`;
}

/** "28 January 2027" in Taiwan, for a moment from the API. */
export function taiwanDay(moment: string): string {
  const { day, month, year } = inTaiwan(new Date(moment));
  return `${day} ${month} ${year}`;
}

/** "8 h left" until a moment from the API; null once it has passed. */
export function timeLeft(deadline: string, now: Date): string | null {
  const minutes = (Date.parse(deadline) - now.getTime()) / MINUTE;
  if (minutes <= 0) return null;
  if (minutes < 1) return "under 1 min left";
  if (minutes < 60) return `${Math.floor(minutes)} min left`;
  if (minutes < 48 * 60) return `${Math.floor(minutes / 60)} h left`;
  return `${Math.floor(minutes / 60 / 24)} days left`;
}

/** The time, kept current to the minute. */
export function useNow(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const untilNextMinute = MINUTE - (now.getTime() % MINUTE);
    const timer = setTimeout(() => setNow(new Date()), untilNextMinute);
    return () => clearTimeout(timer);
  }, [now]);
  return now;
}
