import type { LatestCalls, ListedCall } from "../api/api";
import type { Choices, Sort } from "../choices";
import { newYorkDate } from "../time";

export const NO_FILTER = {
  industry: null,
  since: null,
  unreadOnly: false,
  search: null,
} satisfies Partial<Choices>;

/** The chosen industry, or null when there is none or the listing does not have it. */
export const industryIn = ({ industries }: LatestCalls, { industry }: Choices) =>
  industries.some((known) => known.industry === industry) ? industry : null;

/** One in an older format was read, so reading new calls would not help it. */
const isUnread = ({ state }: ListedCall) => state !== "read" && state !== "older_format";

const VALUES: Record<Sort, (call: ListedCall) => number | null> = {
  announced: (call) => (call.announced_at === null ? null : Date.parse(call.announced_at)),
  score: (call) => call.caution_score,
  reaction: (call) => call.published.reaction ?? null,
  // Against the Peers, or against the Watch Group where there are too few of them.
  comparison: ({ published }) =>
    published.reaction_vs_peers ?? published.reaction_vs_watch_group ?? null,
  cost: (call) => call.published.trading_cost?.percent ?? null,
};

/** The two comparisons do not mean the same, so they are never ranked against each other. */
const isLesser = ({ published }: ListedCall, sort: Sort) =>
  sort === "comparison" && published.reaction_vs_peers == null;

/** Calls without a value come last in both directions; equal ones keep the API's order. */
export function sorted(calls: ListedCall[], { sort, rising }: Pick<Choices, "sort" | "rising">) {
  const valued = calls.map((call) => ({ call, value: VALUES[sort](call) }));
  const known = valued.filter(
    (one): one is { call: ListedCall; value: number } => one.value !== null,
  );
  return [
    ...known.toSorted(
      (a, b) =>
        Number(isLesser(a.call, sort)) - Number(isLesser(b.call, sort)) ||
        (rising ? a.value - b.value : b.value - a.value),
    ),
    ...valued.filter(({ value }) => value === null),
  ].map(({ call }) => call);
}

/** The calls that fit the reader's filters, in the chosen order. */
export function shownCalls(listing: LatestCalls, choices: Choices): ListedCall[] {
  const industry = industryIn(listing, choices);
  const { since, unreadOnly } = choices;
  const search = choices.search?.trim().toLowerCase() ?? "";
  const fitting = listing.calls.filter(
    (call) =>
      (industry === null || call.industry === industry) &&
      (since === null || (call.announced_at !== null && newYorkDate(call.announced_at) >= since)) &&
      // The other lists hold read calls, and those that a held transcript keeps from being read.
      (!unreadOnly || listing.quarters !== "newest" || isUnread(call)) &&
      (call.ticker.toLowerCase().includes(search) || call.name.toLowerCase().includes(search)),
  );
  return sorted(fitting, choices);
}
