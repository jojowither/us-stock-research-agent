import type { JudgedExpectation } from "../api/api";
import { taiwanTime } from "../time";
import { CONFIDENCE, NEXT_OUTLOOK, RESULTS, STANDING } from "./words";
import "./expectations.css";

/** Entries as they were written, the last one first. */
export function Entries({
  entries,
  isAnnounced,
}: {
  entries: JudgedExpectation[];
  isAnnounced: boolean;
}) {
  return (
    <ol className="entries">
      {entries.map((entry) => (
        <li key={`${entry.written_at} ${entry.note}`}>
          <p>
            <strong>
              {entry.standing === "counts" && !isAnnounced
                ? "Counts, as far as is known now"
                : STANDING[entry.standing]}
            </strong>
          </p>
          <p>
            Results: {RESULTS[entry.results].toLowerCase()}. New outlook:{" "}
            {NEXT_OUTLOOK[entry.next_outlook].toLowerCase()}. How sure:{" "}
            {CONFIDENCE[entry.confidence].toLowerCase()}.
          </p>
          <Note text={entry.note} />
          <p className="entry-time">Written {taiwanTime(new Date(entry.written_at))} in Taiwan</p>
        </li>
      ))}
    </ol>
  );
}

/** The developer's own words, exactly: never through `Sentence`. */
export const Note = ({ text }: { text: string }) =>
  text === "" ? null : <p className="entry-note">{text}</p>;
