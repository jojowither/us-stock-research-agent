import type { ListedCall } from "../api/api";

/** The call that leads the page: the chosen Company's, else the newest flagged one, else the
 * newest read one, else the newest. `calls` come newest first, as the API sends them. */
export function leadCall(calls: ListedCall[], company: string | null): ListedCall | undefined {
  return (
    calls.find((call) => call.ticker === company) ??
    calls.find((call) => call.flagged) ??
    calls.find((call) => call.state === "read") ??
    calls[0]
  );
}
