import { useState } from "react";
import { type Answer, type ExpectedCall, useApi } from "../api/api";
import { day, newYorkDate } from "../time";

export interface Expectations {
  answer: Answer<"/signals/expectations">;
  /** Every call with an entry, those written on this page included. */
  calls: ExpectedCall[];
  /** Takes the place of what was known of the same call. */
  add: (call: ExpectedCall) => void;
}

type Named = Pick<ExpectedCall, "ticker" | "fiscal_quarter">;

const isSame = (a: Named, b: Named) =>
  a.ticker === b.ticker && a.fiscal_quarter === b.fiscal_quarter;

export const expectedOf = (calls: ExpectedCall[], call: Named) =>
  calls.find((one) => isSame(one, call));

export function useExpectations(): Expectations {
  const answer = useApi("/signals/expectations", {});
  const [added, setAdded] = useState<ExpectedCall[]>([]);
  const stored = answer.state === "ready" ? answer.data.calls : [];
  return {
    answer,
    calls: [...added, ...stored.filter((call) => !expectedOf(added, call))],
    add: (call) => setAdded((before) => [call, ...before.filter((one) => !isSame(one, call))]),
  };
}

/** "Your expectation: written Sat 23 Jan 2027", for the short row; nothing until the log is there. */
export function inShort({ answer, calls }: Expectations, call: Named): string | undefined {
  const entries = expectedOf(calls, call)?.entries;
  if (!entries) return answer.state === "ready" ? "Your expectation: none written yet" : undefined;
  const counting = entries.find(({ standing }) => standing === "counts");
  return counting
    ? `Your expectation: written ${day(newYorkDate(counting.written_at))}`
    : "Your expectation: written too late";
}
