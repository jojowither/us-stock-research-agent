import type { LatestCalls } from "../api/api";
import type { Choices } from "../choices";

export interface AllCallsProps {
  listing: LatestCalls;
  /** The position the numbers in `listing` are for. */
  positionUsd: number;
  /** The ticker of the lead story; null when there is no call. */
  leading: string | null;
  choices: Choices;
  choose: (change: Partial<Choices>) => void;
}

export function AllCalls({ listing }: AllCallsProps) {
  return (
    <section className="band" aria-labelledby="list-title">
      <h2 id="list-title">All calls</h2>
      {listing.calls.length === 0 && <p>No call is stored here yet.</p>}
    </section>
  );
}
