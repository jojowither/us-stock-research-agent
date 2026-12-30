import type { ValidationReport } from "../api/api";
import { Sentence } from "../Sentence";

/** Calls that cannot be measured until somebody stores prices or enters a last trading day. */
export function Awaited({ report: { prices_awaited, card } }: { report: ValidationReport }) {
  if (!prices_awaited || prices_awaited.length === 0) return null;
  const named = ({ calls }: (typeof prices_awaited)[number]) =>
    calls.map((call) => `${call.ticker} ${call.fiscal_quarter}`);
  const calls = new Set(prices_awaited.flatMap(named)).size;
  const isOpen = !card || card.decided_on === null;
  const holdsDecision = isOpen && prices_awaited.some((share) => share.holds_decision);
  const entries = prices_awaited.map(({ ticker, last_price_on }) => {
    const [year, month, day] = last_price_on.split("-").map(Number);
    return `"${ticker}": date(${year}, ${month}, ${day}),`;
  });
  return (
    <div className="band awaited" role="alert">
      <p>
        <strong>Calls that wait for prices: {calls}.</strong> They are not measured
        {holdsDecision && ", and no decision can be made"}.
      </p>
      <ul>
        {prices_awaited.map((share) => (
          <li key={share.ticker}>
            <strong>{share.ticker}</strong> has no price after {share.last_price_on}. Waiting for
            it: {named(share).join(", ")}
          </li>
        ))}
      </ul>
      <p>
        <Sentence text="Run `uv run stock-ingest-prices` first. A share that still has none afterwards may be no longer listed. Then enter its last trading day, from its Form 25 at the SEC, in `DELISTED` in `src/earnings_signals/groups.py` and run `uv run signals-validate` again. If that is the day of its last price:" />
      </p>
      <pre>
        <code>{entries.join("\n")}</code>
      </pre>
    </div>
  );
}
