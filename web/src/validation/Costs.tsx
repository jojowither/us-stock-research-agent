import type { RuleResult, ValidationReport } from "../api/api";
import { Part } from "./Part";
import { Table, type TableColumn } from "./Table";
import { endsOfRule, horizonsOf, named, points, RULES, resultsIn, TOO_FEW } from "./words";

/** `value` of a result whose sample allows an average. */
const ifEnough = (result: RuleResult, value: number | null | undefined) =>
  points(endsOfRule(result) && value);

const COLUMNS: TableColumn<RuleResult>[] = [
  { name: "Rule", cell: (r) => named(RULES, r.rule) },
  { name: "Days", cell: (r) => r.trading_days },
  { name: "Kept calls", cell: (r) => r.kept },
  { name: "Before costs", cell: (r) => (endsOfRule(r) ? points(r.kept_mean) : TOO_FEW) },
  { name: "After buying", cell: (r) => ifEnough(r, r.kept_mean_after_costs) },
  { name: "With hedging", cell: (r) => ifEnough(r, r.kept_mean_after_hedged_costs) },
  { name: "Break-even", cell: breakEven },
];

/** The cost at which the kept calls' average return would be used up. */
function breakEven(result: RuleResult): string {
  if (!endsOfRule(result)) return "–";
  const { kept_mean } = result;
  return kept_mean !== null && kept_mean > 0 ? kept_mean.toFixed(2) : "None";
}

export function Costs({ report }: { report: ValidationReport }) {
  const rows = horizonsOf(report).flatMap((days) => resultsIn(report, { weeks: "all", days }));
  return (
    <Part title="Kept calls after trading costs" hint="Estimated costs, not measured ones">
      <p className="explained">
        Average return relative to peers, in percent, for a position of USD{" "}
        {report.position_usd.toLocaleString("en")}. Costs are estimated from each share’s volatility
        and trading volume, an assumption and not a measurement. Hedging with the peers is taken to
        cost as much again. The fee for borrowing shares is not included. The break-even cost is
        what trading may cost before the average return is used up; none when that is not above
        zero. “–”: not known, or the sample is too small.
      </p>
      <Table label="Kept calls after trading costs" columns={COLUMNS} rows={rows} />
    </Part>
  );
}
