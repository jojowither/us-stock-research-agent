import type { LatestCalls, ListedCall } from "../api/api";
import { readable, STATES } from "../words";

/** A call in a few words, by fixed rules: its heaviest new signal, else its heaviest known one,
 * else that there is none. An unread call says what it waits for. */
export function headline(call: ListedCall, weights: LatestCalls["weights"]): string {
  if (call.signals === null) return STATES[call.state];
  const byWeight = call.signals.toSorted(
    (a, b) =>
      Number(b.new_in_call) - Number(a.new_in_call) ||
      (weights[b.kind] ?? 0) - (weights[a.kind] ?? 0),
  );
  const heaviest = byWeight[0];
  if (heaviest === undefined) return "No warning in this call";
  return `${readable(heaviest.kind)}, ${heaviest.new_in_call ? "new in this call" : "already known"}`;
}
