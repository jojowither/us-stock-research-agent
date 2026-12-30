import { type MouseEvent, useEffect, useRef, useState } from "react";
import type { MeasuredCall } from "../api/api";
import { addressOfCall } from "../choices";
import { csvAddress } from "../csv";
import { goTo } from "../goTo";
import { newYorkDate } from "../time";
import { useCallChoice, validationAddress } from "./address";
import { asCsv } from "./csv";
import { Part } from "./Part";
import { Table, type TableColumn } from "./Table";
import { BETA_ADJUSTED, named, points, RULES, WITHOUT_ANNOUNCING } from "./words";

const HEADING = "measured-call";

/** The calls behind the averages: a table, a CSV file and one call in detail. */
export function MeasuredCalls({ calls }: { calls: MeasuredCall[] }) {
  const [{ company, quarter }, choose] = useCallChoice();
  const chosen = calls.find((c) => c.ticker === company && c.fiscal_quarter === quarter);
  // Whether the page was opened with a call in its address, which is then what it is about.
  const [isNamed] = useState(company !== null);
  const [goAfter, setGoAfter] = useState(isNamed);
  const isFirst = useRef(true);
  useEffect(() => {
    if (goAfter) goTo(HEADING, { atOnce: isFirst.current });
    isFirst.current = false;
    setGoAfter(false);
  }, [goAfter]);

  const follow = (event: MouseEvent, call: MeasuredCall) => {
    // The browser opens a tab or a window itself.
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    choose({ company: call.ticker, quarter: call.fiscal_quarter });
    setGoAfter(true);
  };
  const inTime = calls.filter((call) => call.in_time).length;
  return (
    <Part
      title="The calls behind the result"
      hint={`${calls.length} measured, ${inTime} of them in time`}
      open={isNamed}
    >
      {chosen && <OneCall call={chosen} />}
      {!chosen && company !== null && (
        <article className="one-call">
          <h3 id={HEADING}>
            {company} {quarter} is not among the measured calls
          </h3>
          <p>
            “Calls left out” below counts the reasons. Calls of the Watch group are never measured.
          </p>
        </article>
      )}
      {calls.length === 0 ? (
        <p>No call has been measured yet.</p>
      ) : (
        <>
          <p>
            <a className="download" download="measured-calls.csv" href={csvAddress(asCsv(calls))}>
              Download all columns as CSV
            </a>
          </p>
          <p>Choose a call to see each peer.</p>
          <Table label="Measured calls" columns={columnsFor(calls, follow)} rows={calls} />
          <p className="explained">
            Returns run from the entry day’s close and are in percent, relative to the peers. The
            two columns after the main return compare the same days in another way: without the
            peers that announced their own results meanwhile, and with the peers’ mean multiplied by
            beta, how much the share usually moves when its peers move by 1%. The opening gap is the
            move from the last close before the announcement to the next open, which nobody trading
            after the news could get. “–”: the days are not over yet, a price or volume is not
            stored, there are too few peers or prices to compare with, or, for the opening gap, the
            release came while the market was open. The CSV file also holds the numbers each rule
            decided on.
          </p>
        </>
      )}
    </Part>
  );
}

function columnsFor(
  calls: MeasuredCall[],
  follow: (event: MouseEvent, call: MeasuredCall) => void,
): TableColumn<MeasuredCall>[] {
  const later = calls.find((call) => call.secondary)?.secondary?.trading_days;
  return [
    {
      name: "Call",
      cell: (call) => (
        <a
          href={validationAddress({ company: call.ticker, quarter: call.fiscal_quarter })}
          onClick={(event) => follow(event, call)}
        >
          {call.ticker} {call.fiscal_quarter}
        </a>
      ),
    },
    { name: "Announced", cell: (call) => newYorkDate(call.announced_at) },
    {
      name: `After ${calls[0]?.main.trading_days} days`,
      cell: (call) => points(call.main.relative),
    },
    { name: WITHOUT_ANNOUNCING, cell: (call) => points(call.relative_without_announcing) },
    { name: BETA_ADJUSTED, cell: (call) => points(call.relative_beta_adjusted) },
    { name: "Avoided by", cell: avoidedBecauseOf },
    { name: "Score", cell: (call) => call.caution_score },
    { name: "In time", cell: (call) => (call.in_time ? "Yes" : "No") },
    ...(later === undefined
      ? []
      : [
          {
            name: `After ${later} days`,
            cell: (call: MeasuredCall) => points(call.secondary?.relative),
          },
        ]),
    { name: "Opening gap", cell: (call) => points(call.opening_gap) },
    { name: "Cost", cell: (call) => call.cost_percent?.toFixed(2) ?? "–" },
  ];
}

/** Which source of a warning avoided it. The combined rule adds nothing to these two. */
function avoidedBecauseOf({ avoided_by }: MeasuredCall): string {
  const [numbers, signals] = [avoided_by.includes("baseline"), avoided_by.includes("signals_only")];
  if (numbers && signals) return "Both";
  return numbers ? "Numbers" : signals ? "Signals" : "–";
}

function OneCall({ call }: { call: MeasuredCall }) {
  const { ticker, fiscal_quarter, main, secondary, peers } = call;
  const announced = peers.filter((peer) => peer.announced).length;
  const avoided = call.avoided_by.map((rule) => named(RULES, rule)).join(", ");
  const read = new Date(call.read_at).toISOString();
  return (
    <article className="one-call" aria-labelledby={HEADING}>
      <h3 id={HEADING}>
        {ticker} {fiscal_quarter}
      </h3>
      <p>
        <a href={addressOfCall("validation", ticker, fiscal_quarter)}>
          Read this call and its quotes
        </a>
      </p>
      <ul>
        <li>
          <strong>Entry:</strong> close of {call.entry_day}
        </li>
        <Horizon horizon={main} />
        {secondary && <Horizon horizon={secondary} />}
        <li>
          <strong>Avoided by these rules:</strong> {avoided || "none"}
        </li>
        <li>
          <strong>Read:</strong> {read.slice(0, 10)} {read.slice(11, 16)} UTC,{" "}
          {call.in_time ? "in time" : "a backtest, read after the entry"}
        </li>
      </ul>
      <h4>Peers over the same {main.trading_days} trading days</h4>
      <p>
        {announced > 0
          ? `${announced} of ${peers.length} peers announced their own results between this announcement and the exit day, so their own news moved the mean.`
          : `None of the ${peers.length} peers announced its own results between this announcement and the exit day.`}
      </p>
      <Table
        label={`Peers of ${ticker}`}
        columns={PEERS}
        rows={peers.toSorted((a, b) => b.percent - a.percent)}
      />
    </article>
  );
}

const PEERS: TableColumn<MeasuredCall["peers"][number]>[] = [
  { name: "Peer", cell: (peer) => peer.ticker },
  { name: "Return", cell: (peer) => points(peer.percent) },
  { name: "Announced meanwhile", cell: (peer) => (peer.announced ? "Yes" : "No") },
];

function Horizon({ horizon }: { horizon: MeasuredCall["main"] }) {
  const { trading_days, exit_day, own, peers_mean, relative } = horizon;
  return (
    <li>
      <strong>After {trading_days} trading days</strong> (close of {exit_day}): share {points(own)}
      %, peers’ mean {points(peers_mean)}%, difference {points(relative)}
    </li>
  );
}
