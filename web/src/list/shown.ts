import type { LatestCalls, ListedCall } from "../api/api";
import type { Choices } from "../choices";
import { newYorkDate } from "../time";

export const NO_FILTER = {
  industry: null,
  since: null,
  unreadOnly: false,
} satisfies Partial<Choices>;

/** The chosen industry, or null when there is none or the listing does not have it. */
export const industryIn = ({ industries }: LatestCalls, { industry }: Choices) =>
  industries.some((known) => known.industry === industry) ? industry : null;

/** One in an older format was read, so reading new calls would not help it. */
const isUnread = ({ state }: ListedCall) => state !== "read" && state !== "older_format";

/** The calls that fit the reader's filters, in the order of the listing. */
export function shownCalls(listing: LatestCalls, choices: Choices): ListedCall[] {
  const industry = industryIn(listing, choices);
  const { since, unreadOnly } = choices;
  return listing.calls.filter(
    (call) =>
      (industry === null || call.industry === industry) &&
      (since === null || (call.announced_at !== null && newYorkDate(call.announced_at) >= since)) &&
      (!unreadOnly || isUnread(call)),
  );
}
