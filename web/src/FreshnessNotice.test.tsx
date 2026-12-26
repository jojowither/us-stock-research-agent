import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { App } from "./App";
import type { Freshness } from "./api/api";
import { ComingPage } from "./coming/ComingPage";
import { FreshnessNotice } from "./FreshnessNotice";
import { allFresh, comingCalls, listing } from "./testing/invented";
import { problem, stubApi } from "./testing/stubApi";

async function shown(changes: Partial<Freshness>) {
  stubApi(() => null, [], { ...allFresh, ...changes });
  const { container } = render(<FreshnessNotice />);
  await screen.findAllByText(/announcements|prices/i);
  const warnings = [...container.querySelectorAll("strong")].map((one) => one.textContent?.trim());
  return { text: container.textContent?.trim(), warnings };
}

test("fresh data is said without a warning", async () => {
  expect(await shown({})).toEqual({
    text: "Announcements last looked for: Wednesday 27 January 2027, 08:10 in Taiwan. Share prices up to Mon 25 Jan 2027.",
    warnings: [],
  });
});

test.each<[string, Partial<Freshness>, string]>([
  [
    "nobody knows when announcements were looked for",
    { looked_for_at: null, not_looked_for: ["KAT"] },
    "New announcements may be missing: when they were last looked for is not known. Run uv run signals-update.",
  ],
  [
    "all announcements were looked for too long ago",
    { companies: 2, not_looked_for: ["KAT", "ORB"] },
    "New announcements may be missing: they were last looked for on Wednesday 27 January 2027, 08:10 in Taiwan, over 24 hours ago. Run uv run signals-update.",
  ],
  [
    "a run failed in the middle",
    { not_looked_for: ["KAT", "ORB"] },
    "New announcements may be missing: those of 2 of 90 companies (KAT, ORB) were not looked for in the last 24 hours. Run uv run signals-update.",
  ],
  [
    "no prices are stored",
    { prices_until: null, prices_behind: ["KAT"] },
    "No share prices are stored. Run uv run stock-ingest-prices.",
  ],
  [
    "all prices end too early",
    { companies: 1, prices_until: "2027-01-22", prices_behind: ["KAT"] },
    "Share prices end on Fri 22 Jan 2027, but trading went on until Mon 25 Jan 2027. Run uv run stock-ingest-prices.",
  ],
  [
    "the prices of many end too early",
    { prices_behind: ["A", "B", "C", "D", "E", "F"] },
    "Share prices of 6 of 90 companies end before Mon 25 Jan 2027, the last finished trading day. Run uv run stock-ingest-prices.",
  ],
  [
    "a price in the middle is missing",
    { prices_with_gaps: ["KAT"] },
    "Share prices of 1 of 90 companies (KAT) lack a trading day since Thu 1 Jan 2026, so a number may be missing.",
  ],
])("one warning when %s", async (_, changes, warning) => {
  expect((await shown(changes)).warnings).toEqual([warning]);
});

test("without an answer the age is not known", async () => {
  stubApi(() => null, [], problem(503, "the database cannot be reached"));
  render(<FreshnessNotice />);
  expect(await screen.findByText("Not known: how old the data on this page is.")).toBeTruthy();
});

test.each([
  ["latest calls", <App key="calls" />, listing()],
  ["coming calls", <ComingPage key="coming" />, comingCalls()],
])("the page of the %s shows it", async (_, page, answer) => {
  stubApi(() => answer);
  render(page);
  expect(await screen.findByText(/^Announcements last looked for/)).toBeTruthy();
});
