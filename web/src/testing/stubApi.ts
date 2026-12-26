import { vi } from "vitest";
import type { ExpectedCall } from "../api/api";
import { allFresh } from "./invented";

const LOG = "/signals/expectations";

/** Answers the page's requests in a test: `reply` gets the path and the query of each. A plain
 * value is a 200; a `Response` is itself; a promise that never settles keeps the page loading.
 * Gives back the addresses asked for so far, without two that have answers of their own: the log of
 * expectations, which holds `log` or is answered by it, and how fresh the data is, which is
 * `freshness`. Undone after each test (vite.config.ts). */
export function stubApi(
  reply: (path: string, query: URLSearchParams) => unknown,
  log: ExpectedCall[] | ((sent: RequestInit) => unknown) = [],
  freshness: unknown = allFresh,
): string[] {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (address: string, sent: RequestInit = {}) => {
    if (address === "/signals/freshness") {
      return freshness instanceof Response ? freshness : Response.json(freshness);
    }
    const url = new URL(address, "http://page.test");
    if (url.pathname === LOG) {
      const answer = Array.isArray(log) ? { calls: log } : await log(sent);
      return answer instanceof Response ? answer : Response.json(answer);
    }
    asked.push(address);
    const answer = await reply(url.pathname, url.searchParams);
    return answer instanceof Response ? answer : Response.json(answer);
  });
  return asked;
}

export const problem = (status: number, detail: string) => Response.json({ detail }, { status });
