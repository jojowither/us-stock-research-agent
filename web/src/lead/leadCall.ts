import type { Answer, LatestCalls, ListedCall, Problem } from "../api/api";
import type { Choices } from "../choices";

/** The call that leads the page when the reader named none: the newest flagged one, else the
 * newest read one, else the newest. One whose transcript is in doubt leads only when every read
 * one is: its score may miss a part of the call. `calls` come newest first, as the API sends
 * them. */
export function leadCall(calls: ListedCall[]): ListedCall | undefined {
  const read = calls.filter((call) => call.state === "read");
  const sure = read.filter((call) => call.doubt === null);
  const from = sure.length > 0 ? sure : read;
  return from.find((call) => call.flagged) ?? from[0] ?? calls[0];
}

export type CallsAnswer = Answer<"/signals/calls">;

/** The group's calls as the API lists them. `flagged` and `read` hold every stored quarter. */
export interface Listings {
  newest: Extract<CallsAnswer, { state: "ready" }>;
  flagged: CallsAnswer;
  read: CallsAnswer;
}

export type Lead =
  | {
      state: "call";
      call: ListedCall;
      /** The position the numbers of `call` are for. */
      positionUsd: number | undefined;
      /** The Company's newest call when `call` is an earlier one. */
      newer: ListedCall | null;
    }
  /** The named quarter is on its way. */
  | { state: "looking" }
  | { state: "failed"; problem: Problem }
  /** The named Company is not in the group, or has no announcement, or no such read call. */
  | { state: "no_company" | "no_announcement" | "no_quarter" }
  /** The group has no call at all. */
  | { state: "none" };

type Named = Pick<Choices, "company" | "quarter">;

const isNamed =
  ({ company, quarter }: Named) =>
  (call: ListedCall) =>
    call.ticker === company && call.fiscal_quarter === quarter;

const callsOf = (answer: CallsAnswer) => (answer.state === "ready" ? answer.data.calls : []);

/** Whether only the list of every read quarter can have the named call. */
export function needsEveryQuarter(
  named: Named,
  { newest, flagged }: Pick<Listings, "newest" | "flagged">,
): boolean {
  if (named.company === null || named.quarter === null) return false;
  if (!newest.data.calls.some((call) => call.ticker === named.company)) return false;
  if (flagged.state === "loading") return false;
  return ![...newest.data.calls, ...callsOf(flagged)].some(isNamed(named));
}

export function findLead(named: Named, { newest, flagged, read }: Listings): Lead {
  const { calls, industries } = newest.data;
  if (named.company === null) {
    const call = leadCall(calls);
    return call
      ? { state: "call", call, positionUsd: positionOf(newest), newer: null }
      : { state: "none" };
  }
  const own = calls.find((call) => call.ticker === named.company);
  if (own === undefined) {
    const isKnown = industries.some(({ unannounced }) =>
      unannounced.includes(named.company as string),
    );
    return { state: isKnown ? "no_announcement" : "no_company" };
  }
  if (named.quarter === null || own.fiscal_quarter === named.quarter) {
    return { state: "call", call: own, positionUsd: positionOf(newest), newer: null };
  }
  for (const answer of [flagged, read]) {
    const call = callsOf(answer).find(isNamed(named));
    if (call) return { state: "call", call, positionUsd: positionOf(answer), newer: own };
  }
  if (flagged.state === "loading" || read.state === "loading") return { state: "looking" };
  const problem = read.problem;
  return problem ? { state: "failed", problem } : { state: "no_quarter" };
}

const positionOf = (answer: CallsAnswer) =>
  answer.state === "ready" ? answer.params.query?.position_usd : undefined;

/** `answer` when it is about this group; an answer about the last one counts as not there yet. */
export function ofGroup(answer: CallsAnswer, group: LatestCalls["group"]): CallsAnswer {
  if (answer.state !== "ready" || answer.data.group === group) return answer;
  return answer.problem ? { state: "failed", problem: answer.problem } : { state: "loading" };
}
