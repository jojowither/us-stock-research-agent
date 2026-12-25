/** Everything the page knows of the API: its types, how to ask it, and what a failure means. */

import { useEffect, useState } from "react";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];
export type LatestCalls = Schemas["LatestCalls"];
export type ListedCall = Schemas["ListedCall"];
export type CompanyCall = Schemas["CompanyCall"];
export type CallSignal = Schemas["CallSignal"];
export type PublishedNumbers = Schemas["PublishedNumbers"];
export type CallState = Schemas["CallState"];
export type SignalKind = Schemas["SignalKind"];
export type Group = Schemas["Group"];

export type Path = keyof paths;
type Params<P extends Path> = Pick<paths[P]["get"]["parameters"], "path" | "query">;
type Body<P extends Path> = paths[P]["get"]["responses"][200]["content"]["application/json"];

/**
 * - `unreachable`: nothing answered.
 * - `unavailable`: the API works but cannot read its data (503).
 * - `missing`: the API works and does not have this (404).
 * - `unexpected`: any other answer.
 */
export interface Problem {
  kind: "unreachable" | "unavailable" | "missing" | "unexpected";
  /** A whole sentence for the reader. Commands stand in backticks: show it with `Sentence`. */
  text: string;
}

export interface Ready<P extends Path> {
  state: "ready";
  data: Body<P>;
  /** What `data` answers. While `stale`, not yet what was asked last. */
  params: Params<P>;
  /** Another query of the same address is on its way; `data` still answers the one before. */
  stale: boolean;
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

function problemOf(status: number, body: unknown): Reply {
  const detail =
    typeof body === "object" && body !== null && "detail" in body ? body.detail : undefined;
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
): Promise<Reply> {
  const limit = AbortSignal.timeout(limitMs);
  try {
    const response = await fetch(url, { signal: AbortSignal.any([cancelled, limit]) });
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

function addressOf(path: string, values: Record<string, unknown> = {}): string {
  return path.replace(/\{(\w+)\}/g, (_, name) => encodeURIComponent(String(values[name])));
}

function queryOf(values: Record<string, unknown> = {}): string {
  const given = Object.entries(values).filter(([, value]) => value != null);
  return new URLSearchParams(given.map(([name, value]) => [name, String(value)])).toString();
}

/**
 * Asks the API for `path` and asks again when `params` change. A new query keeps the last data
 * on the page as `stale`; another address (another Company) starts at `loading`.
 */
export function useApi<P extends Path>(path: P, params: Params<P>): Answer<P> {
  const address = addressOf(path, params.path);
  const query = queryOf(params.query);
  const url = query ? `${address}?${query}` : address;
  const [last, setLast] = useState<{
    url: string;
    address: string;
    params: Params<P>;
    reply: Reply;
  }>();

  // biome-ignore lint/correctness/useExhaustiveDependencies: `url` stands for `address` and `params`, which is a new object at each render.
  useEffect(() => {
    const request = new AbortController();
    ask(url, request.signal).then((reply) => {
      if (!request.signal.aborted) setLast({ url, address, params, reply });
    });
    return () => request.abort();
  }, [url]);

  if (last === undefined || last.address !== address) return { state: "loading" };
  const stale = last.url !== url;
  if ("problem" in last.reply) {
    return stale ? { state: "loading" } : { state: "failed", problem: last.reply.problem };
  }
  // The one place that trusts the API to send what its description promises.
  return { state: "ready", data: last.reply.data as Body<P>, params: last.params, stale };
}
