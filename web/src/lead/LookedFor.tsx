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
      <p className="read-with">{checkedInWords(hand_check)}</p>
    </div>
  );
}

const percent = new Intl.NumberFormat("en", { style: "percent" });
const finePercent = new Intl.NumberFormat("en", { style: "percent", minimumFractionDigits: 1 });

/** Never "100%" or "0%" for a share that only comes close. */
function share(of: number): string {
  const whole = percent.format(of);
  return ["0%", "100%"].includes(whole) && of > 0 && of < 1 ? finePercent.format(of) : whole;
}

const signals = (count: number) => `${count} ${count === 1 ? "signal" : "signals"}`;

function checkedInWords(check: LatestCalls["hand_check"]): string {
  if (check === null) return "How many warnings the readings miss has not been measured.";
  const { calls, agreed, flagged, flagged_agreed } = check;
  const parts =
    flagged === 0
      ? "The readings flag none of these calls."
      : `That is ${flagged_agreed} of the ${flagged} that the readings flag, and ` +
        `${agreed - flagged_agreed} of the ${calls - flagged} that they do not.`;
  return (
    `A person judged ${calls} ${calls === 1 ? "call" : "calls"} before seeing the readings, up ` +
    `to ${taiwanDay(check.checked_at)}, and agreed in ${agreed} on whether the call is flagged ` +
    `(95% interval ${share(check.agreed_low)} to ${share(check.agreed_high)}). ${parts} In these ` +
    `calls the readings missed ${signals(check.missed)} and listed ${signals(check.added)} that ` +
    "the person did not find. Flagged calls were sought out, so these are not the shares in all " +
    "calls."
  );
}
