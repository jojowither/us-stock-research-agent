import type { Improvement, RuleResult, ValidationReport } from "../api/api";
import { Part } from "./Part";
import { Table, type TableColumn } from "./Table";
import {
  answer,
  endsOf,
  endsOfRule,
  improvementIn,
  inSentence,
  interval,
  lagging,
  mainOf,
  NOTHING_NEW,
  named,
  nothingNew,
  points,
  RULES,
  readingOf,
  resultsIn,
  signed,
} from "./words";

/** The main result: what adding the signals to the published numbers changed. */
export function MainResult({ report }: { report: ValidationReport }) {
  const improvement = improvementIn(report, mainOf(report));
  return (
    <section className="band main-result" aria-label="The main result">
      {improvement && <Change improvement={improvement} />}
      <p className="explained">
        Spread: the average return of the kept calls minus that of the avoided calls, each relative
        to its peers. Above zero, the rule avoided the weaker shares.
      </p>
    </section>
  );
}

function Change({ improvement }: { improvement: Improvement }) {
  const title = `Change in spread after ${improvement.trading_days} trading days`;
  if (nothingNew(improvement)) {
    return (
      <p className="figure">
        {title}: {inSentence(NOTHING_NEW)}
      </p>
    );
  }
  const ends = endsOf(improvement);
  return (
    <div className="figure">
      {ends && improvement.spread_change !== null ? (
        <>
          <p>{title}</p>
          <p className="figure-value">{signed(improvement.spread_change)} pts</p>
          <p>95% interval: {interval(ends)}</p>
        </>
      ) : (
        <p>{title}: too few calls for an average</p>
      )}
      <p>Calls only the signals avoided: {improvement.newly_avoided}</p>
    </div>
  );
}

/** The result of the calls somebody could have acted on, when it differs from the main one. */
export function InTime({ report }: { report: ValidationReport }) {
  const inTime = report.measured.filter((call) => call.in_time).length;
  if (inTime === 0 || inTime === report.measured.length) return null;
  return (
    <Part
      title="The result of the calls in time alone"
      hint={`${inTime} of ${report.measured.length} calls`}
    >
      <p>
        <strong>{answer(report.in_time_improvement)}</strong>
      </p>
      <Change improvement={report.in_time_improvement} />
      <RuleTable label="Each rule, calls in time alone" results={report.in_time_results} />
    </Part>
  );
}

const COLUMNS: TableColumn<RuleResult>[] = [
  { name: "Rule", cell: (r) => named(RULES, r.rule) },
  { name: "Spread", cell: (r) => points(endsOfRule(r) && r.spread) },
  { name: "95% interval", cell: (r) => interval(endsOfRule(r)) },
  { name: "Avoided", cell: (r) => r.avoided },
  { name: "Kept", cell: (r) => r.kept },
  { name: "Avoided that lagged", cell: lagging },
];

export const RuleTable = ({ label, results }: { label: string; results: RuleResult[] }) => (
  <Table label={label} columns={COLUMNS} rows={results} />
);

/** The baseline and the combined rule, which the main result compares. */
export function EachRule({ report }: { report: ValidationReport }) {
  const results = resultsIn(report, mainOf(report)).filter((r) => r.rule !== "signals_only");
  const told = results.filter((result) => endsOfRule(result));
  return (
    <Part
      title="Each rule on its own"
      hint="The published numbers, and the numbers with the signals"
    >
      {results.length === 0 && <p>The report has no result for this.</p>}
      <div className="figures">
        {results.map((result) => {
          const name = named(RULES, result.rule);
          const ends = endsOfRule(result);
          return (
            <div key={result.rule} className="figure">
              {ends && result.spread !== null ? (
                <>
                  <p>{name}: spread</p>
                  <p className="figure-value">{signed(result.spread)} pts</p>
                  <p>95% interval: {interval(ends)}</p>
                </>
              ) : (
                <p>{name}: too few calls for a spread</p>
              )}
              <p>
                Calls avoided: {result.avoided}, kept: {result.kept}
              </p>
            </div>
          );
        })}
      </div>
      {told.length > 0 && (
        <ul>
          {told.map((result) => (
            <li key={result.rule}>{readingOf(result)}</li>
          ))}
        </ul>
      )}
      <Intervals results={told} />
    </Part>
  );
}

/** Each rule's spread as a dot on its interval, around a line at zero. Both rules look the same:
 * neither is marked as the winner. The table and the sentences say the same in words. */
function Intervals({ results }: { results: RuleResult[] }) {
  const rows = results.flatMap(({ rule, spread, ...result }) => {
    const ends = endsOfRule({ rule, spread, ...result });
    return ends && spread !== null ? [{ name: named(RULES, rule), spread, ...ends }] : [];
  });
  if (rows.length === 0) return null;
  const least = Math.min(0, ...rows.map((row) => row.low));
  const most = Math.max(0, ...rows.map((row) => row.high));
  const at = (value: number) => `${((value - least) / (most - least || 1)) * 100}%`;
  return (
    <figure className="intervals">
      <div aria-hidden="true">
        {rows.map(({ name, spread, low, high }) => (
          <div key={name} className="interval">
            <span>{name}</span>
            <div>
              <i className="interval-zero" style={{ left: at(0) }} />
              <i
                className="interval-line"
                style={{ left: at(low), right: `calc(100% - ${at(high)})` }}
              />
              <i className="interval-dot" style={{ left: at(spread) }} />
            </div>
          </div>
        ))}
        <div className="interval interval-scale">
          <span />
          <div>
            <span>{signed(least)}</span>
            <span>{signed(most)}</span>
          </div>
        </div>
      </div>
      <figcaption>
        Spread in percentage points. Dot: spread. Line: 95% interval. Dashed line: no difference.
      </figcaption>
    </figure>
  );
}
