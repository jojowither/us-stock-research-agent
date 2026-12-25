import { isOutdated, OUTDATED_READING, type ReadCall } from "./ReadingNotes";
import { useNow } from "./time";
import { type ReadAt, timeliness, timelinessInShort } from "./timeliness";
import "./timeliness.css";

/** "In time" on a light ground, anything else in a dashed frame: told apart without the accent,
 * which only marks what management said. */
export function TimelinessTag({
  call,
  short = false,
}: {
  call: ReadAt & Pick<ReadCall, "record">;
  short?: boolean;
}) {
  const now = useNow();
  const outdated = isOutdated(call);
  const words = short ? timelinessInShort(call, now) : timeliness(call, now);
  if (words === null) return null;
  return (
    <>
      {outdated && <span className="timely">{OUTDATED_READING}</span>}
      <span className={call.in_time ? "timely in-time" : "timely"}>{words}</span>
    </>
  );
}
