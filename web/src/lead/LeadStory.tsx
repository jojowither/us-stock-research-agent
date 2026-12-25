import type { LatestCalls, ListedCall } from "../api/api";

export interface LeadStoryProps {
  call: ListedCall;
  listing: LatestCalls;
  /** The position the numbers of `call` are for. */
  positionUsd: number;
}

export function LeadStory({ call }: LeadStoryProps) {
  return (
    <section className="band" aria-labelledby="lead-title">
      <h1 id="lead-title">
        {call.name} ({call.ticker})
      </h1>
    </section>
  );
}
