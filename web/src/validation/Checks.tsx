import type { CheckResult, ValidationReport } from "../api/api";
import { Part } from "./Part";
import { Table, type TableColumn } from "./Table";
import { changeCells, checkNamed, compareChecks, endsOf, improvementIn, mainOf } from "./words";

const cells = ({ used, improvement }: CheckResult) =>
  used > 0 ? changeCells(improvement) : { change: "Nothing tested yet", interval: "–" };

const COLUMNS: TableColumn<CheckResult>[] = [
  { name: "Check", cell: (check) => checkNamed(check).title },
  { name: "What changes", cell: (check) => checkNamed(check).changes, long: true },
  { name: "Added on", cell: (check) => check.added_on },
  { name: "Calls", cell: (check) => check.calls },
  { name: "Calls tested", cell: (check) => check.used },
  { name: "Avoided only by the signals", cell: (check) => check.improvement.newly_avoided },
  { name: "Change in spread", cell: (check) => cells(check).change },
  { name: "95% interval", cell: (check) => cells(check).interval },
];

export function Checks({ report }: { report: ValidationReport }) {
  const { checks } = report;
  if (checks.length === 0) return null;
  const hasInterval = checks.some((check) => check.used > 0 && endsOf(check.improvement));
  return (
    <Part
      title="The same question, checked more strictly"
      hint={`${checks.length} ${checks.length === 1 ? "check" : "checks"}, which do not replace the main result`}
    >
      <p>
        {compareChecks(improvementIn(report, mainOf(report)), checks)}
        {hasInterval && " An interval that includes zero shows no difference."}
      </p>
      <Table label="Checks" columns={COLUMNS} rows={checks} />
      <p className="explained">
        Each check changes one thing about the main question. “Calls tested” counts the calls in
        which that plays a part. In the others the check is the main result again, so without one it
        has tested nothing yet. A check that measures fewer calls than the main result differs from
        it in its calls too, not only in its rule. Each check was added after results had been seen:
        only calls announced after the day it was added are an honest test of it. The checks do not
        replace the main result.
      </p>
    </Part>
  );
}
