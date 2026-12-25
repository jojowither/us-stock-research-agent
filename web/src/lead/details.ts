import type { Answer, CompanyCall } from "../api/api";

/** What only the Company's own answer holds about a read call. */
export type Details =
  | { state: "loading" }
  /** `reason` is a sentence for `Sentence`. */
  | { state: "failed"; reason: string }
  | { state: "ready"; call: CompanyCall };

export function detailsOf(answer: Answer<"/signals/calls/{ticker}">, quarter: string): Details {
  if (answer.state === "loading") return answer;
  if (answer.state === "failed") return { state: "failed", reason: answer.problem.text };
  const call = answer.data.find((read) => read.fiscal_quarter === quarter);
  return call
    ? { state: "ready", call }
    : { state: "failed", reason: "The API's two answers differ; reload this page." };
}
