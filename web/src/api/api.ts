/** Everything the page knows of the API: its types, how to ask it, and what a failure means. */

import { useEffect, useState } from "react";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];
export type LatestCalls = Schemas["LatestCalls"];
export type ListedCall = Schemas["ListedCall"];
export type CompanyCall = Schemas["CompanyCall"];
export type CallSignal = Schemas["CallSignal"];
export type EpsAgainstEstimate = Schemas["EpsAgainstEstimate"];
export type EpsPairBasis = Schemas["PairBasis"];
export type EpsPairNotShown = Schemas["NotShown"];
export type PublishedNumbers = Schemas["PublishedNumbers"];
export type ReleaseNumbers = Schemas["ReleaseNumbers"];
export type OutlookResult = Schemas["OutlookResult"];
export type FigureResult = Schemas["FigureResult"];
export type Hold = Schemas["Hold"];
export type HeldCall = Schemas["HeldCall"];
export type TranscriptRequests = Schemas["TranscriptRequests"];
export type Quarters = Schemas["Quarters"];
export type ReadingRecord = Schemas["ReadingRecord"];
export type ComingCalls = Schemas["ComingCalls"];
export type ComingCall = Schemas["ComingCall"];
export type ComingCompany = Schemas["ComingCompany"];
export type PastReaction = Schemas["PastReaction"];
export type ExpectedCall = Schemas["ExpectedCall"];
export type NewExpectation = Schemas["NewExpectation"];
export type JudgedExpectation = Schemas["JudgedExpectation"];
export type Freshness = Schemas["Freshness"];
export type HandCheck = Schemas["HandCheck"];
export type CallState = Schemas["CallState"];
export type SignalKind = Schemas["SignalKind"];
export type Group = Schemas["Group"];
export type ValidationReport = Schemas["ValidationReport"];
export type MeasuredCall = Schemas["CallResult"];
export type ValidationRule = Schemas["Rule"];
export type RuleResult = Schemas["RuleResult"];
export type Improvement = Schemas["Improvement"];
export type CheckResult = Schemas["CheckResult"];
export type Increment = Schemas["Increment"];
export type SignalCard = Schemas["SignalCard"];
export type Coverage = Schemas["Coverage"];
export type AwaitedPrices = Schemas["AwaitedPrices"];
export type AnswerWithSources = Schemas["AnswerWithSources"];

/** Those that can be read; `/ask` can only be sent to. */
export type Path = {
  [P in keyof paths]: paths[P] extends { get: object } ? P : never;
}[keyof paths];
type Params<P extends Path> = Pick<paths[P]["get"]["parameters"], "path" | "query">;
type Body<P extends Path> = paths[P]["get"]["responses"][200]["content"]["application/json"];

/**
 * - `unreachable`: nothing answered.
 * - `unavailable`: the API works but cannot read its data (503).
 * - `missing`: the API works and does not have this (404).
 * - `rejected`: the API does not accept what was asked, such as a position out of range (422).
 * - `unexpected`: any other answer.
 */
export interface Problem {
  kind: "unreachable" | "unavailable" | "missing" | "rejected" | "unexpected";
  /** A whole sentence for the reader. Commands stand in backticks: show it with `Sentence`. */
  text: string;
}

export interface Ready<P extends Path> {
  state: "ready";
  data: Body<P>;
  /** What `data` answers: not what was asked last while `stale` or when there is a `problem`. */
  params: Params<P>;
  /** Another query of the same address is on its way; `data` still answers an earlier one. */
  stale: boolean;
  /** Why the last query of this address failed; `data` still answers an earlier one. */
  problem: Problem | null;
}

export type Answer<P extends Path> =
  | { state: "loading" }
  | { state: "failed"; problem: Problem }
  | Ready<P>;

type Reply = { data: unknown } | { problem: Problem };

// The API's own database connection gives up after 5 seconds.
const TIME_LIMIT_MS = 15_000;
const START = "`docker compose --profile app up -d` starts it; then reload this page.";

const asSentence = (detail: string) => {
  const text = detail.charAt(0).toUpperCase() + detail.slice(1);
  return /[.?!]$/.test(text) ? text : `${text}.`;
};

const failed = (kind: Problem["kind"], text: string): Reply => ({ problem: { kind, text } });

/** FastAPI's reasons for a 422 as one sentence; undefined when they are not in its shape. */
function rejection(detail: unknown): string | undefined {
  if (!Array.isArray(detail) || detail.length === 0) return undefined;
  const reasons: string[] = [];
  for (const reason of detail as Partial<Schemas["ValidationError"]>[]) {
    if (typeof reason?.msg !== "string" || !Array.isArray(reason.loc)) return undefined;
    const name = String(reason.loc.at(-1)).replaceAll("_", " ");
    reasons.push(`${name}: ${reason.msg.toLowerCase()}`);
  }
  return `The API does not accept this choice (${reasons.join("; ")}).`;
}

function problemOf(status: number, body: unknown): Reply {
  const detail =
    typeof body === "object" && body !== null && "detail" in body ? body.detail : undefined;
  const rejected = status === 422 ? rejection(detail) : undefined;
  if (rejected !== undefined) return failed("rejected", rejected);
  if (typeof detail !== "string") {
    return failed(
      "unexpected",
      `The API answered HTTP ${status} with a body this page cannot read. Is it running? ${START}`,
    );
  }
  // FastAPI's own words for a path it does not have.
  if (status === 404 && detail === "Not Found") {
    return failed(
      "unexpected",
      "The API is older than this page and does not serve this. Restart the API.",
    );
  }
  const kind = status === 404 ? "missing" : status === 503 ? "unavailable" : "unexpected";
  return failed(kind, asSentence(detail));
}

/** The API's reply at `url`. It never throws; a cancelled request ends as a problem too. */
export async function ask(
  url: string,
  cancelled: AbortSignal,
  limitMs = TIME_LIMIT_MS,
  sent: RequestInit = {},
): Promise<Reply> {
  const limit = AbortSignal.timeout(limitMs);
  try {
    const response = await fetch(url, { ...sent, signal: AbortSignal.any([cancelled, limit]) });
    const text = await response.text();
    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch {
      return problemOf(response.status, undefined);
    }
    return response.ok ? { data: body } : problemOf(response.status, body);
  } catch {
    return limit.aborted
      ? failed("unreachable", `The API gave no answer within ${limitMs / 1000} seconds.`)
      : failed("unreachable", `The API cannot be reached. ${START}`);
  }
}

/** Adds an entry to the log of expectations, and gives back its call with every entry. */
export async function writeExpectation(
  entry: NewExpectation,
): Promise<{ data: ExpectedCall } | { problem: Problem }> {
  const reply = await ask("/signals/expectations", new AbortController().signal, TIME_LIMIT_MS, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(entry),
  });
  return "data" in reply ? { data: reply.data as ExpectedCall } : reply;
}

// An Answer takes several model and tool calls, so it can take a minute or more.
const ANSWER_LIMIT_MS = 180_000;

/** Sends one question to the agent. Every call spends model quota, so nothing here tries again. */
export async function askQuestion(
  question: string,
  limitMs = ANSWER_LIMIT_MS,
): Promise<{ data: AnswerWithSources } | { problem: Problem }> {
  const reply = await ask("/ask", new AbortController().signal, limitMs, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
  if ("problem" in reply) {
    const { kind, text } = reply.problem;
    if (kind === "rejected") {
      return { problem: { kind, text: "The API refused the question: it is empty or too long." } };
    }
    // The browser does not say whether the connection failed before or after the question left.
    return kind === "unreachable"
      ? {
          problem: {
            kind,
            text: `No answer came back. The question may have been sent and have cost money all the same, so asking again may cost it twice. ${text}`,
          },
        }
      : reply;
  }
  const { answer, sources } = (reply.data ?? {}) as Partial<AnswerWithSources>;
  if (typeof answer?.text !== "string" || !Array.isArray(sources)) {
    const text = "The API answered HTTP 200 with a body this page cannot read.";
    return { problem: { kind: "unexpected", text } };
  }
  return { data: { answer, sources } };
}

function addressOf(path: string, values: Record<string, unknown> = {}): string {
  return path.replace(/\{(\w+)\}/g, (_, name) => encodeURIComponent(String(values[name])));
}

function queryOf(values: Record<string, unknown> = {}): string {
  const given = Object.entries(values).filter(([, value]) => value != null);
  return new URLSearchParams(given.map(([name, value]) => [name, String(value)])).toString();
}

/**
 * Asks the API for `path` and asks again when `params` change; with null for them it asks nothing
 * and stays at `loading`. A new query keeps the last good
 * data on the page, as `stale` while it runs and with its `problem` when it fails; another
 * address (another Company) starts at `loading`.
 */
export function useApi<P extends Path>(path: P, params: Params<P> | null): Answer<P> {
  const address = addressOf(path, params?.path);
  const query = queryOf(params?.query);
  const url = params === null ? null : query ? `${address}?${query}` : address;
  const [last, setLast] = useState<{
    url: string;
    address: string;
    good: { data: unknown; params: Params<P> } | null;
    problem: Problem | null;
  }>();

  // biome-ignore lint/correctness/useExhaustiveDependencies: `url` stands for `address` and `params`, which is a new object at each render.
  useEffect(() => {
    if (url === null || params === null) return;
    const request = new AbortController();
    ask(url, request.signal).then((reply) => {
      if (request.signal.aborted) return;
      setLast((before) =>
        "data" in reply
          ? { url, address, good: { data: reply.data, params }, problem: null }
          : {
              url,
              address,
              good: before?.address === address ? before.good : null,
              problem: reply.problem,
            },
      );
    });
    return () => request.abort();
  }, [url]);

  if (url === null || last === undefined || last.address !== address) return { state: "loading" };
  const stale = last.url !== url;
  // The problem of an earlier query says nothing about the one that is on its way.
  const problem = stale ? null : last.problem;
  if (last.good === null) return problem ? { state: "failed", problem } : { state: "loading" };
  // The one place that trusts the API to send what its description promises.
  return {
    state: "ready",
    data: last.good.data as Body<P>,
    params: last.good.params,
    stale,
    problem,
  };
}
