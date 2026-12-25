import type { ListedCall } from "../api/api";
import { resultLines } from "../lead/outlookResult";
import { Lines } from "./Lines";
import "./last-result.css";

/** How the last quarter came in against the outlook before it, to stand under the outlook for the
 * coming quarter in the same list of terms. */
export function LastResult({ call: { fiscal_quarter, outlook_result } }: { call: ListedCall }) {
  return (
    <>
      <dt className="last-result">{fiscal_quarter} against its outlook</dt>
      <dd>
        <Lines lines={resultLines(fiscal_quarter, outlook_result)} />
      </dd>
    </>
  );
}
