import type { Coverage, Improvement, ValidationReport } from "../api/api";
import { Sentence } from "../Sentence";
import { readable } from "../words";
import { Part } from "./Part";
import { RuleTable } from "./Result";
import { Table, type TableColumn } from "./Table";
import { changeCells, improvementIn, mainOf, OLDER_REPORT, partsOf, resultsIn } from "./words";

const CHANGES: TableColumn<{ title: string; improvement: Improvement }>[] = [
  { name: "Calls", cell: ({ title }) => title },
  { name: "Change in spread", cell: ({ improvement }) => changeCells(improvement).change },
  { name: "95% interval", cell: ({ improvement }) => changeCells(improvement).interval },
  { name: "Newly avoided", cell: ({ improvement }) => improvement.newly_avoided },
];

/** The same results in other weeks and over more days. */
export function OtherResults({ report }: { report: ValidationReport }) {
  const main = mainOf(report);
  const parts = partsOf(report);
  const others = parts.flatMap(({ title, ...where }) => {
    const improvement = improvementIn(report, where);
    const isMain = where.weeks === main.weeks && where.days === main.days;
    return improvement && !isMain ? [{ title, improvement }] : [];
  });
  return (
    <Part title="Every rule, by weeks and days" hint="Weeks with news from the Fed, and later days">
      {others.length > 0 && (
        <>
          <h3>What adding the signals changed elsewhere</h3>
          <Table label="Changes elsewhere" columns={CHANGES} rows={others} />
        </>
      )}
      {parts.map(({ title, ...where }) => {
        const results = resultsIn(report, where);
        if (results.length === 0) return null;
        return (
          <section key={title}>
            <h3>{title}</h3>
            <RuleTable label={title} results={results} />
          </section>
        );
      })}
    </Part>
  );
}

interface CoverageRow extends Pick<Coverage, "announced" | "read" | "in_time"> {
  week: string;
  industry: string;
}

const COVERED: TableColumn<CoverageRow>[] = [
  { name: "Week of", cell: ({ week }) => week },
  { name: "Industry", cell: ({ industry }) => readable(industry) },
  { name: "Announced", cell: ({ announced }) => announced },
  { name: "Read", cell: ({ read }) => read },
  { name: "In time", cell: ({ in_time }) => in_time },
];

/** Each industry's sums, then its weeks, the newest first. */
function coverageRows(coverage: Coverage[]): CoverageRow[] {
  const industries = [...new Set(coverage.map(({ industry }) => industry))].sort();
  const totals = industries.map((industry) => {
    const own = coverage.filter((row) => row.industry === industry);
    const sum = (of: "announced" | "read" | "in_time") =>
      own.reduce((all, row) => all + row[of], 0);
    return {
      week: "All",
      industry,
      announced: sum("announced"),
      read: sum("read"),
      in_time: sum("in_time"),
    };
  });
  return [...totals, ...coverage.toReversed()];
}

/** Which calls the result rests on, and which it does not. */
export function LeftOut({ report: { coverage, excluded } }: { report: ValidationReport }) {
  const reasons = Object.entries(excluded);
  return (
    <Part title="Calls read and calls left out" hint={`${sumOf(excluded)} left out`}>
      <h3>Calls read of those announced</h3>
      {coverage ? (
        <>
          <p className="explained">
            Which transcripts are fetched first depends on dates alone, never on returns. Companies
            that announce early are favoured, so a week or an industry can weigh more than its
            share.
          </p>
          <Table label="Calls read" columns={COVERED} rows={coverageRows(coverage)} />
        </>
      ) : (
        <p>
          <Sentence text={OLDER_REPORT} />
        </p>
      )}
      <h3>Calls left out</h3>
      {reasons.length > 0 ? (
        <Table
          label="Calls left out"
          columns={[
            { name: "Reason", cell: ([reason]) => reason },
            { name: "Calls", cell: ([, calls]) => calls },
          ]}
          rows={reasons}
        />
      ) : (
        <p>No call was left out.</p>
      )}
    </Part>
  );
}

export const sumOf = (excluded: ValidationReport["excluded"]) =>
  Object.values(excluded).reduce((all, calls) => all + calls, 0);
