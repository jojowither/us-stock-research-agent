import type { ListedCall, ReadingRecord } from "./api/api";
import { taiwanDay } from "./time";
import { holdInWords } from "./words";

/** A call's reading, as `ListedCall` and `CompanyCall` both have it. */
export type ReadCall = Pick<
  ListedCall,
  "read_at" | "model" | "had_previous_call" | "had_release" | "record"
>;

/** Why no reading of a call counts and an outdated one is shown. */
const OUTDATED: Record<Exclude<ReadingRecord["standing"], "counts">, string> = {
  other_model: "another model made it",
  other_instructions: "it was made under other instructions",
  release_replaced: "the release it was read with has been replaced",
  missed_a_text: "a text it was made without is stored by now",
  // The API never shows these two.
  held_transcript: "it was made from a held transcript",
  held_previous_transcript: "the transcript of the previous call is held",
  older_format: "it is stored in an older format",
};

export const OUTDATED_READING = "Outdated reading";

/** The same as `TranscriptNote`, where a score stands in a list. */
export const DOUBTED_TRANSCRIPT = "Transcript in doubt";

export const isOutdated = ({ record }: Pick<ReadCall, "record">) =>
  record != null && record.standing !== "counts";

/** What the reader should know of a reading before trusting it: when it was made, what was
 * missing then, and whether it is the one that counts. Nothing for an unread call. */
export function ReadingNotes({ call }: { call: ReadCall }) {
  if (call.read_at === null) return null;
  return (
    <>
      <p className="read-by">
        Read on {taiwanDay(call.read_at)} by {call.model}.
      </p>
      <p className="read-with">{readWith(call)}</p>
      {call.record &&
        recordInWords(call.record).map((note) => (
          <p key={note} className="read-with">
            {note}
          </p>
        ))}
    </>
  );
}

/** That something speaks against the call's transcript, which is used all the same. */
export function TranscriptNote({
  call: { doubt },
  className = "read-with",
}: {
  call: Pick<ListedCall, "doubt">;
  className?: string;
}) {
  if (doubt === null) return null;
  return (
    <p className={className}>
      <strong>Look at the transcript.</strong> It is used, but {holdInWords(doubt)}.
    </p>
  );
}

/** "previous call or the earnings release"; null when the call was read with both. */
export function missingThen({ had_previous_call, had_release }: ReadCall): string | null {
  const missing = [
    ...(had_previous_call === false ? ["previous call"] : []),
    ...(had_release === false ? ["earnings release"] : []),
  ];
  return missing.length > 0 ? missing.join(" or the ") : null;
}

function readWith(call: ReadCall): string {
  const missing = missingThen(call);
  return missing === null
    ? "Read with the earnings release and the previous call."
    : `Read without the ${missing}, so “new in the call” is less certain.`;
}

function recordInWords(record: ReadingRecord): string[] {
  const { standing, readings_made, migrated, overwrote_an_earlier_one } = record;
  const stored = readings_made > 1 ? [`${readings_made} readings of this call are stored.`] : [];
  if (standing === "counts" && readings_made > 1) {
    stored.push(
      "This is the one that counts: the earliest by the validated model, under the current instructions and with every text stored by now.",
    );
  }
  return [
    ...(standing === "counts"
      ? []
      : [
          `Outdated: ${OUTDATED[standing] ?? "it does not count"}. It is shown until the call is read again, and is not measured.`,
        ]),
    ...(stored.length > 0 ? [stored.join(" ")] : []),
    ...(overwrote_an_earlier_one
      ? [
          "An earlier reading of this call was overwritten before 25 December 2026, and the time it was made is lost.",
        ]
      : migrated
        ? [
            "It was made by a version that kept only one reading of each call. Whether it replaced an earlier one is not known.",
          ]
        : []),
  ];
}
