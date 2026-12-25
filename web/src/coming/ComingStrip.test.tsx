import { render, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { App } from "../App";
import type { ComingCall } from "../api/api";
import { comingCall, comingCalls, listing } from "../testing/invented";
import { problem, stubApi } from "../testing/stubApi";

const soon = (ticker: string, changes: Partial<ComingCall> = {}) =>
  comingCall({ ticker, name: `${ticker} Works`, ...changes });

async function open(coming: unknown) {
  stubApi((path) => {
    if (path === "/signals/coming") return coming;
    return path === "/signals/calls" ? listing() : new Promise(() => {});
  });
  render(<App />);
  return within(await screen.findByRole("region", { name: "Coming calls" }));
}

test("the front page names the next few of its group, each day as an estimate", async () => {
  const calls = [
    soon("LATE", { overdue: true, expected_on: "2027-01-20" }),
    soon("WCH", { group: "watch" }),
    ...["A", "B", "C", "D", "E", "F"].map((ticker) => soon(ticker)),
  ];
  const strip = await open(comingCalls({ calls }));
  const all = await strip.findByRole("link", { name: "Prepare all 8 coming calls, both groups" });
  expect(all.getAttribute("href")).toBe("/?page=coming");
  const items = strip.getAllByRole("listitem");
  expect(items.map((item) => within(item).getByRole("link").textContent)).toEqual([
    "A Works",
    "B Works",
    "C Works",
    "D Works",
    "E Works",
  ]);
  expect(items[0]?.textContent).toContain("Tue 26 Jan 2027");
  expect(
    within(items[0] as HTMLElement)
      .getByRole("link")
      .getAttribute("href"),
  ).toBe("/?page=coming&company=A");
  expect(strip.getByText(/Estimated from last year, usually within a week/)).toBeTruthy();
  expect(strip.getByText("Past their estimated day, no release found yet: LATE.")).toBeTruthy();
});

test("without a coming call of the group the strip says so and still leads to the page", async () => {
  const strip = await open(
    comingCalls({ calls: [soon("WCH", { group: "watch" })], not_listed: [soon("FAR")] }),
  );
  expect(
    await strip.findByText(
      "No company of the Validation group with an estimated day is expected in the next 14 days.",
    ),
  ).toBeTruthy();
  expect(strip.getByRole("link").getAttribute("href")).toBe("/?page=coming");
});

test("when only calls past their day are left, none is called expected", async () => {
  const strip = await open(comingCalls({ calls: [soon("LATE", { overdue: true })] }));
  expect(await strip.findByText(/no release found yet: LATE/)).toBeTruthy();
  expect(strip.getByText(/^No other company .* expected in the next 14 days\.$/)).toBeTruthy();
});

test("a group whose Companies have no estimate is not said to have no call coming", async () => {
  const { group, industry, name, ticker } = soon("NIL");
  const strip = await open(
    comingCalls({
      calls: [soon("WCH", { group: "watch" })],
      without_estimate: [{ group, industry, name, ticker }],
    }),
  );
  expect(
    await strip.findByText(
      "No company of the Validation group has an estimated day, so any can announce on any day.",
    ),
  ).toBeTruthy();
});

test("without any announcement stored the strip says that", async () => {
  const strip = await open(comingCalls({ calls: [] }));
  expect(await strip.findByText(/^No announcement is stored yet/)).toBeTruthy();
  expect(strip.queryByText(/is expected/)).toBeNull();
});

test("the strip counts those of the other group in the week of its own first one", async () => {
  const calls = [
    soon("LATE", { overdue: true, group: "watch", expected_on: "2027-01-25" }),
    soon("A"),
    soon("W1", { group: "watch", expected_on: "2027-01-29" }),
    soon("W2", { group: "watch", expected_on: "2027-02-01" }),
  ];
  const strip = await open(comingCalls({ calls }));
  expect(
    await strip.findByText("Also in the week of Mon 25 Jan 2027: 1 of the Watch group."),
  ).toBeTruthy();
});

test("without another one in that week the strip says nothing of the other group", async () => {
  const strip = await open(comingCalls({ calls: [soon("A")] }));
  await strip.findByText("A, Tue 26 Jan 2027");
  expect(strip.queryByText(/Also in the week/)).toBeNull();
});

test("when the coming calls cannot be had, the rest of the front page stands", async () => {
  const strip = await open(problem(503, "no data"));
  expect(await strip.findByText(/The coming calls could not be loaded\. No data\./)).toBeTruthy();
  expect(screen.getByRole("region", { name: "All calls" })).toBeTruthy();
});
