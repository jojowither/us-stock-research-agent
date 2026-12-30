import type { Increment, ValidationReport } from "../api/api";
import { Sentence } from "../Sentence";
import { Part } from "./Part";
import { Table, type TableColumn } from "./Table";
import {
  endsOf,
  inSentence,
  interval,
  isInterim,
  OLDER_REPORT,
  points,
  readingOfIncrement,
} from "./words";

interface Row {
  calls: string;
  increment: Increment;
  /** What stands behind an interval that decides nothing. */
  mark?: string;
}

const COLUMNS: TableColumn<Row>[] = [
  { name: "Calls", cell: ({ calls }) => calls },
  { name: "Flagged", cell: ({ increment }) => increment.flagged },
  { name: "In weeks", cell: ({ increment }) => increment.flagged_weeks },
  { name: "Not flagged", cell: ({ increment }) => increment.unflagged },
  { name: "Overlap", cell: ({ increment }) => increment.overlap },
  {
    name: "Increment",
    cell: ({ increment }) =>
      increment.flagged === 0 ? "Nothing to measure" : points(increment.value),
  },
  {
    name: "95% interval",
    cell: ({ increment, mark }) =>
      (increment.flagged === 0 ? "–" : interval(endsOf(increment))) +
      (mark && endsOf(increment) ? ` (${mark})` : ""),
  },
];

/** What the signals add among the calls that the published numbers keep. */
export function IncrementPart({
  report: { increment, card },
}: {
  report: Pick<ValidationReport, "increment" | "card">;
}) {
  const title = "What the signals add to the published numbers";
  if (!increment) {
    return (
      <Part title={title} hint="Not in this report">
        <p>
          <Sentence text={OLDER_REPORT} />
        </p>
      </Part>
    );
  }
  const rows: Row[] = [{ calls: "All measured", increment }];
  if (card) {
    rows.push({
      calls: `Announced after ${card.counted_after}`,
      increment: card.increment,
      mark: isInterim(card) ? "interim, no decision" : "decides nothing now",
    });
  }
  return (
    <Part
      title={title}
      hint="The increment: one more check, which does not replace the main result"
    >
      <ul>
        {rows.map((row, index) => (
          <li key={row.calls}>
            {index === 0 ? "All measured calls" : row.calls}:{" "}
            {inSentence(readingOfIncrement(row.increment))}
          </li>
        ))}
      </ul>
      <Table label="Increment" columns={COLUMNS} rows={rows} />
      <p className="explained">
        Increment: among the calls that the published numbers keep, the average return of those not
        flagged minus that of the flagged ones, in points relative to peers. Above zero, the signals
        found laggards that the numbers had missed. Overlap: calls that both the numbers avoid and
        the signals flag; they are in neither group. An interval needs 10 flagged calls in 4
        different weeks and 5 that are not flagged. This check was added on 2026-12-25, after 11
        calls had been seen. It does not replace the main result, and only calls announced after
        that date are an honest test of it.
      </p>
    </Part>
  );
}
