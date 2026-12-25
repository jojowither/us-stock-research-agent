import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { renderHook, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { listing } from "../testing/invented";
import { problem, stubApi } from "../testing/stubApi";
import { ask, useApi } from "./api";

const never = () => new AbortController().signal;

test("the address holds the escaped path values and the query", async () => {
  const asked = stubApi(() => []);
  renderHook(() =>
    useApi("/signals/calls/{ticker}", { path: { ticker: "A/B" }, query: { position_usd: 20_000 } }),
  );
  await waitFor(() => expect(asked).toEqual(["/signals/calls/A%2FB?position_usd=20000"]));
});

test.each([
  [
    503,
    "cannot connect to the database; is it running?",
    "unavailable",
    "Cannot connect to the database; is it running?",
  ],
  [503, "run `x`", "unavailable", "Run `x`."],
  [404, "no transcript is stored", "missing", "No transcript is stored."],
  [
    404,
    "Not Found",
    "unexpected",
    "The API is older than this page and does not serve this. Restart the API.",
  ],
])("HTTP %i with %j is %s", async (status, detail, kind, text) => {
  stubApi(() => problem(status, detail));
  expect(await ask("/signals/calls", never())).toEqual({ problem: { kind, text } });
});

test.each([
  ["a failure without a detail", new Response("", { status: 500 }), 500],
  ["a detail that is not a sentence", Response.json({ detail: [{}] }, { status: 422 }), 422],
  ["a success that is not JSON", new Response("<html>"), 200],
])("%s is unexpected and names the status", async (_, response, status) => {
  stubApi(() => response);
  expect(await ask("/signals/calls", never())).toMatchObject({
    problem: { kind: "unexpected", text: expect.stringContaining(`HTTP ${status}`) },
  });
});

/** Lets the page's relative addresses reach a local server through the real client. */
async function against(server: Server, check: () => Promise<void>) {
  await new Promise<void>((listening) => server.listen(0, "127.0.0.1", listening));
  const { port } = server.address() as AddressInfo;
  const real = globalThis.fetch;
  vi.stubGlobal("fetch", (path: string, init: RequestInit) =>
    real(`http://127.0.0.1:${port}${path}`, init),
  );
  try {
    await check();
  } finally {
    server.closeAllConnections();
    server.close();
  }
}

test("an API that never answers is given up on", async () => {
  await against(createServer(), async () => {
    expect(await ask("/signals/calls", never(), 100)).toEqual({
      problem: { kind: "unreachable", text: "The API gave no answer within 0.1 seconds." },
    });
  });
});

test("an API that drops the connection is unreachable, and the page says what to start", async () => {
  const drops = createServer((request) => request.socket.destroy());
  await against(drops, async () => {
    expect(await ask("/signals/calls", never())).toMatchObject({
      problem: { kind: "unreachable", text: expect.stringContaining("docker compose") },
    });
  });
});

test("a new query keeps the last data, marked stale, with the query it answers", async () => {
  const held: { release?: () => void } = {};
  stubApi(async (_, query) => {
    if (query.get("position_usd") === "20000") {
      await new Promise<void>((resolve) => {
        held.release = resolve;
      });
    }
    return listing({ unreadable: Number(query.get("position_usd")) });
  });
  const { result, rerender } = renderHook(
    ({ position_usd }) =>
      useApi("/signals/calls", { query: { group: "validation", position_usd } }),
    { initialProps: { position_usd: 10_000 } },
  );
  expect(result.current.state).toBe("loading");
  await waitFor(() => expect(result.current).toMatchObject({ state: "ready", stale: false }));

  rerender({ position_usd: 20_000 });
  expect(result.current).toMatchObject({
    stale: true,
    data: { unreadable: 10_000 },
    params: { query: { position_usd: 10_000 } },
  });
  await waitFor(() => expect(held.release).toBeDefined());
  held.release?.();
  await waitFor(() =>
    expect(result.current).toMatchObject({
      stale: false,
      data: { unreadable: 20_000 },
      params: { query: { position_usd: 20_000 } },
    }),
  );
});

test("another Company never shows the last one's data, whichever answer comes last", async () => {
  const answers: Record<string, (value: unknown) => void> = {};
  stubApi((path) => new Promise((resolve) => Object.assign(answers, { [path]: resolve })));
  const { result, rerender } = renderHook(
    ({ ticker }) => useApi("/signals/calls/{ticker}", { path: { ticker } }),
    { initialProps: { ticker: "OLD" } },
  );
  rerender({ ticker: "NEW" });
  expect(result.current.state).toBe("loading");
  answers["/signals/calls/NEW"]?.([]);
  await waitFor(() => expect(result.current.state).toBe("ready"));
  answers["/signals/calls/OLD"]?.([{ ticker: "OLD" }]);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(result.current).toMatchObject({ state: "ready", data: [] });
  rerender({ ticker: "NEXT" });
  expect(result.current.state).toBe("loading");
});

test("a problem of an earlier query is not shown for the next one", async () => {
  stubApi((_, query) =>
    query.get("position_usd") === "1" ? problem(503, "no data") : new Promise(() => {}),
  );
  const { result, rerender } = renderHook(
    ({ position_usd }) =>
      useApi("/signals/calls/{ticker}", { path: { ticker: "A" }, query: { position_usd } }),
    { initialProps: { position_usd: 1 } },
  );
  await waitFor(() => expect(result.current.state).toBe("failed"));
  rerender({ position_usd: 2 });
  expect(result.current.state).toBe("loading");
});

test("a query that fails keeps the last good data beside its problem, until one works", async () => {
  stubApi((_, query) => (Number(query.get("position_usd")) < 10 ? problem(503, "no data") : []));
  const { result, rerender } = renderHook(
    ({ position_usd }) =>
      useApi("/signals/calls/{ticker}", { path: { ticker: "A" }, query: { position_usd } }),
    { initialProps: { position_usd: 10 } },
  );
  await waitFor(() => expect(result.current.state).toBe("ready"));
  for (const position_usd of [1, 2]) {
    rerender({ position_usd });
    expect(result.current).toMatchObject({ state: "ready", stale: true, problem: null });
    await waitFor(() =>
      expect(result.current).toMatchObject({
        state: "ready",
        stale: false,
        params: { query: { position_usd: 10 } },
        problem: { kind: "unavailable" },
      }),
    );
  }
  rerender({ position_usd: 20 });
  await waitFor(() =>
    expect(result.current).toMatchObject({
      params: { query: { position_usd: 20 } },
      problem: null,
    }),
  );
});
