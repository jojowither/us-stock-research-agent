/** What App hands to the two parts, seen through stand-ins that do not depend on their look. */

import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { App } from "./App";
import type { LeadStoryProps } from "./lead/LeadStory";
import type { AllCallsProps } from "./list/AllCalls";
import { listedCall, listing } from "./testing/invented";
import { stubApi } from "./testing/stubApi";

vi.mock("./lead/LeadStory", () => ({
  LeadStory: ({ call, positionUsd }: LeadStoryProps) => (
    <output>
      {call.ticker} for {positionUsd}
    </output>
  ),
}));
vi.mock("./list/AllCalls", () => ({
  AllCalls: ({ answer, leading, choose }: AllCallsProps) => (
    <button type="button" onClick={() => choose({ company: "QUIET", positionUsd: 20_000 })}>
      {leading?.ticker} for {answer.state === "ready" && answer.params.query?.position_usd}
    </button>
  ),
}));

test("the chosen Company leads, and the position is the one the numbers are for", async () => {
  const calls = [listedCall({ ticker: "FLAG", flagged: true }), listedCall({ ticker: "QUIET" })];
  const held: (() => void)[] = [];
  stubApi(async (_, query) => {
    if (query.get("position_usd") === "20000") {
      await new Promise<void>((resolve) => {
        held.push(resolve);
      });
    }
    return listing({ calls });
  });
  render(<App />);
  await screen.findByRole("button", { name: "FLAG for 1000000" });

  fireEvent.click(screen.getByRole("button", { name: "FLAG for 1000000" }));
  expect(screen.getByRole("button", { name: "QUIET for 1000000" })).toBeTruthy();
  expect(screen.getByText("QUIET for 1000000", { selector: "output" })).toBeTruthy();
  for (const release of held) release();
  expect(await screen.findByRole("button", { name: "QUIET for 20000" })).toBeTruthy();
  expect(screen.getByText("QUIET for 20000", { selector: "output" })).toBeTruthy();
});
