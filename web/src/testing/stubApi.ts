import { vi } from "vitest";
import { allFresh } from "./invented";

/** Answers the page's requests in a test: `reply` gets the path and the query of each. A plain
 * value is a 200; a `Response` is itself; a promise that never settles keeps the page loading.
 * Gives back the addresses asked for so far. Every page asks how fresh the data is too, which is
 * answered with `freshness` and not among them. Undone after each test (vite.config.ts). */
export function stubApi(
  reply: (path: string, query: URLSearchParams) => unknown,
  freshness: unknown = allFresh,
): string[] {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (address: string) => {
    if (address === "/signals/freshness") {
      return freshness instanceof Response ? freshness : Response.json(freshness);
    }
    asked.push(address);
    const url = new URL(address, "http://page.test");
    const answer = await reply(url.pathname, url.searchParams);
    return answer instanceof Response ? answer : Response.json(answer);
  });
  return asked;
}

export const problem = (status: number, detail: string) => Response.json({ detail }, { status });
