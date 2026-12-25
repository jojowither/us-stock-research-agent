import { type ReadAt, timeliness, timelinessInShort } from "./timeliness";
import "./timeliness.css";

/** "In time" on a light ground, anything else in a dashed frame: told apart without the accent,
 * which only marks what management said. */
export function TimelinessTag({ call, short = false }: { call: ReadAt; short?: boolean }) {
  const words = short ? timelinessInShort(call) : timeliness(call);
  if (words === null) return null;
  return <span className={call.in_time ? "timely in-time" : "timely"}>{words}</span>;
}
