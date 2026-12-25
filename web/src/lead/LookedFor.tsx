import type { CallSignal, LatestCalls } from "../api/api";
import { taiwanDay } from "../time";
import { readable } from "../words";
import "./looked-for.css";

export interface LookedForProps {
  signals: CallSignal[];
  listing: Pick<LatestCalls, "looked_for" | "hand_check">;
}

/** What a score of 0 says: which kinds were looked for, and how far the reading can be trusted. */
export function LookedFor({ signals, listing: { looked_for, hand_check } }: LookedForProps) {
  return (
    <div className="looked-for">
      <h2>What a score of 0 means</h2>
      <p>
        The reading looked for {looked_for.length} kinds of warning and found none that is new in
        this call.
      </p>
      <ul>
        {looked_for.map((kind) => {
          const isFound = signals.some((signal) => signal.kind === kind);
          return (
            <li key={kind} className={isFound ? "found" : undefined}>
              <strong>{readable(kind)}</strong>{" "}
              <span>{isFound ? "found, but already known: not counted" : "not found"}</span>
            </li>
          );
        })}
      </ul>
      <p className="read-with">{missedInWords(hand_check)}</p>
    </div>
  );
}

function missedInWords(check: LatestCalls["hand_check"]): string {
  if (check === null) return "How many warnings the readings miss has not been measured.";
  const { calls, missed, checked_at } = check;
  return (
    `A person checked ${calls} ${calls === 1 ? "call" : "calls"} by hand up to ` +
    `${taiwanDay(checked_at)}: the readings had missed ${missed} ` +
    `${missed === 1 ? "signal" : "signals"}. The calls were not chosen at random, so this is not ` +
    "the share missed in all calls."
  );
}
