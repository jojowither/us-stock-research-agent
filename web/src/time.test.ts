import { act, renderHook } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { day, newYorkDate, taiwanTime, timeLeft, useNow } from "./time";

test("an announcement after the close is on that day in New York, in winter and summer", () => {
  expect(newYorkDate("2027-01-28T04:59:00Z")).toBe("2027-01-27");
  expect(newYorkDate("2027-01-28T05:00:00Z")).toBe("2027-01-28");
  expect(newYorkDate("2026-07-28T03:59:00Z")).toBe("2026-07-27");
  expect(newYorkDate("2026-07-28T04:00:00Z")).toBe("2026-07-28");
});

test("a date is written with its weekday", () => {
  expect(day("2027-01-27")).toBe("Wed 27 Jan 2027");
});

test("the close in New York is at 05:00 in Taiwan in winter and at 04:00 in summer", () => {
  expect(taiwanTime(new Date("2027-01-28T21:00:00Z"))).toBe("Friday 29 January 2027, 05:00");
  expect(taiwanTime(new Date("2026-07-28T20:00:00Z"))).toBe("Wednesday 29 July 2026, 04:00");
});

test.each([
  ["2027-01-25T21:00:00Z", "3 days left"],
  ["2027-01-26T21:00:01Z", "47 h left"],
  ["2027-01-28T13:00:00Z", "8 h left"],
  ["2027-01-28T20:00:01Z", "59 min left"],
  ["2027-01-28T20:59:30Z", "under 1 min left"],
  ["2027-01-28T21:00:00Z", null],
  ["2027-01-28T21:00:01Z", null],
])("at %s the time until the deadline is %j", (now, left) => {
  expect(timeLeft("2027-01-28T16:00:00-05:00", new Date(now))).toBe(left);
});

test("in summer time the close is an hour earlier in UTC", () => {
  const close = "2026-07-28T16:00:00-04:00";
  expect(timeLeft(close, new Date("2026-07-28T12:00:00Z"))).toBe("8 h left");
  expect(timeLeft(close, new Date("2026-07-28T19:59:00Z"))).toBe("1 min left");
  expect(timeLeft(close, new Date("2026-07-28T20:00:00Z"))).toBeNull();
});

test("the time moves on when the minute does", () => {
  vi.useFakeTimers({ now: new Date("2027-01-28T13:00:50Z") });
  try {
    const { result } = renderHook(useNow);
    act(() => vi.advanceTimersByTime(9_000));
    expect(result.current.toISOString()).toBe("2027-01-28T13:00:50.000Z");
    act(() => vi.advanceTimersByTime(1_000));
    expect(result.current.toISOString()).toBe("2027-01-28T13:01:00.000Z");
  } finally {
    vi.useRealTimers();
  }
});
