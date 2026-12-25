/** The group's calls, as the front page needs them. */

import { type Quarters, useApi } from "./api/api";
import type { Choices } from "./choices";
import { type CallsAnswer, type Listings, needsEveryQuarter, ofGroup } from "./lead/leadCall";

export interface Asked {
  /** The newest call of each Company, on which the rest of the page stands. */
  newest: CallsAnswer;
  /** All of them, about the same group as `newest`; null until that is there. */
  listings: Listings | null;
}

/** Every read quarter is only asked for when the list or the named call needs it. */
export function useListings(choices: Choices): Asked {
  const query = (quarters: Quarters) => ({
    query: { group: choices.group, position_usd: choices.positionUsd, quarters },
  });
  const newest = useApi("/signals/calls", query("newest"));
  const flagged = useApi("/signals/calls", query("flagged"));
  const known =
    newest.state === "ready" ? { newest, flagged: ofGroup(flagged, newest.data.group) } : null;
  const needsRead =
    choices.quarters === "read" || (known !== null && needsEveryQuarter(choices, known));
  const read = useApi("/signals/calls", needsRead ? query("read") : null);
  return {
    newest,
    listings: known && { ...known, read: ofGroup(read, known.newest.data.group) },
  };
}
