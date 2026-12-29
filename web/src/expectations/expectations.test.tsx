import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import type { ExpectedCall, ListedCall } from "../api/api";
import { LeadStory } from "../lead/LeadStory";
import { Page } from "../Page";
import {
  comingCall,
  comingCalls,
  entry,
  expectedCall,
  listedCall,
  listing,
  noLinks,
  nothingReleased,
  revenueAbove,
} from "../testing/invented";
import { problem, stubApi } from "../testing/stubApi";

const KESTREL = "Kestrel Air Taxi";

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn(); // jsdom has neither
  vi.stubGlobal("matchMedia", () => ({ matches: false }));
});

async function open(log: Parameters<typeof stubApi>[1], calls = [comingCall()], address = "") {
  window.history.replaceState(null, "", `/?page=coming${address}`);
  stubApi(() => comingCalls({ calls }), log);
  render(<Page />);
  await screen.findByRole("group", { name: "Group" });
}
const card = () => screen.getByRole("article", { name: KESTREL });
const expand = () => fireEvent.click(within(card()).getByRole("button", { name: /details/i }));
const choose = (question: RegExp, answer: string) =>
  fireEvent.click(
    within(within(card()).getByRole("group", { name: question })).getByLabelText(answer),
  );
const why = () => within(card()).getByLabelText<HTMLTextAreaElement>(/^Why/);
const send = () => fireEvent.click(within(card()).getByRole("button", { name: "Write it down" }));
function fillIn(note = "") {
  choose(/The results/, "Within its outlook");
  choose(/tone/, "Worse");
  choose(/sure/, "High");
  if (note) fireEvent.change(why(), { target: { value: note } });
}

test("an entry is sent as JSON, without a time, and then stands on the card", async () => {
  const sent: RequestInit[] = [];
  const written = entry({ results: "within", confidence: "high", note: "Slow orders." });
  await open((request) => {
    if (request.method !== "POST") return { calls: [] };
    sent.push(request);
    return Response.json(expectedCall({ entries: [written] }), { status: 201 });
  });
  expect(await within(card()).findByText("Your expectation: none written yet")).toBeTruthy();
  expand();
  fillIn("Slow orders.");
  send();

  expect(await within(card()).findByText("Written down.")).toBeTruthy();
  expect(sent).toHaveLength(1);
  expect(sent[0]?.headers).toEqual({ "Content-Type": "application/json" });
  expect(JSON.parse(String(sent[0]?.body))).toEqual({
    ticker: "KAT",
    fiscal_quarter: "2026Q4",
    results: "within",
    next_outlook: "worse",
    confidence: "high",
    note: "Slow orders.",
  });
  // 01:00 UTC is still the day before in New York.
  expect(within(card()).getByText("Your expectation: written Sat 23 Jan 2027")).toBeTruthy();
  const item = within(card()).getByRole("listitem");
  expect(item.textContent).toContain("Counts, as far as is known now");
  expect(item.textContent).toContain(
    "Results: within its outlook. New outlook: worse. How sure: high.",
  );
  expect(item.textContent).toContain("Written Sunday 24 January 2027, 09:00 in Taiwan");
  // Ready for a changed mind.
  expect(why().value).toBe("");
  expect(
    within(card())
      .getAllByRole<HTMLInputElement>("radio")
      .some((r) => r.checked),
  ).toBe(false);
});

test("nothing is chosen beforehand, and nothing is sent until all three are", async () => {
  const sent: RequestInit[] = [];
  await open((request) => {
    sent.push(request);
    return { calls: [] };
  });
  expand();
  expect(
    within(card())
      .getAllByRole<HTMLInputElement>("radio")
      .some((r) => r.checked),
  ).toBe(false);
  choose(/The results/, "Above its outlook");
  choose(/tone/, "Better");
  send();
  const form = why().form;
  if (form) fireEvent.submit(form);
  expect(sent.filter(({ method }) => method === "POST")).toEqual([]);
});

test("a second click while the first is on its way sends nothing", async () => {
  let posts = 0;
  await open((request) => {
    if (request.method !== "POST") return { calls: [] };
    posts += 1;
    return new Promise(() => {});
  });
  expand();
  fillIn();
  send();
  fireEvent.click(within(card()).getByRole("button", { name: "Writing it down" }));
  expect(posts).toBe(1);
});

test("a refused entry says why and keeps what was typed", async () => {
  await open((request) =>
    request.method === "POST"
      ? problem(409, "KAT has announced 2026Q4 already, so nothing was written down")
      : { calls: [] },
  );
  expand();
  fillIn("Slow orders.");
  send();
  expect(await within(card()).findByText(/KAT has announced 2026Q4 already/)).toBeTruthy();
  expect(why().value).toBe("Slow orders.");
  expect(within(card()).getByLabelText<HTMLInputElement>("High").checked).toBe(true);
});

test("what was typed outlives closing the card", async () => {
  await open([]);
  expand();
  fillIn("Slow orders.");
  fireEvent.click(within(card()).getByRole("button", { name: /close details/i }));
  expand();
  expect(why().value).toBe("Slow orders.");
});

test("every entry stays in view, with why it does not count", async () => {
  await open([
    expectedCall({
      entries: [
        entry({ standing: "late", written_at: "2027-01-24T03:00:00Z" }),
        entry({ standing: "counts", written_at: "2027-01-24T02:00:00Z" }),
        entry({ standing: "replaced" }),
      ],
    }),
  ]);
  await screen.findByText(/Your expectation: written/);
  expand();
  expect(
    within(card())
      .getAllByRole("listitem")
      .map((item) => item.querySelector("strong")?.textContent),
  ).toEqual([
    "Late, does not count: the results may have been out",
    "Counts, as far as is known now",
    "Replaced by a later one",
  ]);
});

test("a note is shown as text, whatever is in it", async () => {
  const note = "<img src=x onerror=alert(1)> `code`\nsecond line";
  await open([expectedCall({ entries: [entry({ note })] })]);
  await screen.findByText(/Your expectation: written/);
  expand();
  const shown = card().querySelector(".entry-note");
  expect(shown?.textContent).toBe(note);
  expect(shown?.childElementCount).toBe(0);
});

test("without the log the page still stands and says what is missing", async () => {
  await open(() => problem(503, "the log cannot be read"));
  expand();
  expect(await within(card()).findByText(/What you wrote before could not be loaded/)).toBeTruthy();
  expect(within(card()).queryByText(/none written yet/)).toBeNull();
});

const came: ListedCall = listedCall({
  eps_pair_basis: "same",
  published: {
    reported_earlier: false,
    eps: { reported: "0.12", estimated: "0.10" },
    reaction: -6.254,
    reaction_vs_peers: -4.1,
    peers_with_prices: 48,
    peers: 55,
    reaction_days: 2,
  },
  release: {
    ...nothingReleased,
    read_at: "2027-01-27T09:00:00Z",
    outlook: "lowered",
    revenue: { value: "43000000", quote: "Revenue was $43.0 million." },
  },
  outlook_result: {
    quarter_before: "2026Q3",
    figures: [revenueAbove, { ...revenueAbove, figure: "eps_gaap", against: "within" }],
    not_compared: null,
  },
});
const past = (changes: Partial<ExpectedCall> = {}) => expectedCall({ call: came, ...changes });
const cells = (within_: HTMLElement) =>
  within(within_)
    .getAllByRole("row")
    .slice(1)
    .map((row) => [...row.children].map((cell) => cell.textContent));

test("after the call the entry that counts stands beside what came, without a verdict", async () => {
  const late = entry({ standing: "late", results: "below", note: "Too late." });
  await open([past({ entries: [late, entry({ note: "Slow orders." })] })], []);
  const story = await screen.findByRole("article", { name: `${KESTREL}, 2026Q4` });
  expect(cells(story)).toEqual([
    [
      "Results",
      "Above its outlook",
      "Against its own outlook: Revenue above, GAAP EPS withinRevenue USD 43 millionEPS 0.12, above the estimate of 0.10, both from Alpha VantageBoth are on the company’s non-GAAP basis.",
    ],
    [
      "New outlook",
      "Worse",
      "loweredNo revenue or EPS figure was found for the next quarter or the year.",
    ],
    [
      "Reaction",
      "Not asked",
      "-6.25% over 2 days-4.10% against 48 of its 55 peers, the others lack a price",
    ],
  ]);
  expect(story.textContent).toContain("Slow orders.");
  expect(within(story).getByText("1 entry that does not count")).toBeTruthy();
  expect(story.textContent).not.toMatch(/\b(right|wrong|correct|hit|buy|sell)\b/i);
  expect(within(story).getByRole("link").getAttribute("href")).toContain("quarter=2026Q4");
});

test("what came never calls the EPS above or below an estimate on another basis", async () => {
  await open([past({ call: { ...came, eps_pair_basis: "different" } })], []);
  const story = await screen.findByRole("article", { name: `${KESTREL}, 2026Q4` });
  expect(cells(story)[0]?.[2]).toContain(
    "EPS 0.12, the estimate is 0.10, both from Alpha VantageThe two are on different bases, so they are not compared.",
  );
  expect(story.textContent).not.toMatch(/(above|below) the estimate/);
});

test("what came says why the basis of the EPS is not shown", async () => {
  const unknown = { eps_pair_basis: "not_shown", eps_pair_not_shown: "before_not_read" } as const;
  await open([past({ call: { ...came, ...unknown } })], []);
  const story = await screen.findByRole("article", { name: `${KESTREL}, 2026Q4` });
  expect(cells(story)[0]?.[2]).toContain(
    "not compared: the release of the quarter before has no current reading.",
  );
});

test("a call that left the page without a release keeps its entries in view", async () => {
  await open([past({ call: null, entries: [entry({ standing: "late" })] })], []);
  const story = await screen.findByRole("article", { name: `${KESTREL}, 2026Q4` });
  expect(story.textContent).toContain("No release is stored yet");
  expect(story.textContent).toContain("No entry counts for this call.");
});

test("a coming call's entry stands on its card alone, and a filter holds for the past ones", async () => {
  await open(
    [
      expectedCall(),
      past({ ticker: "LUX", name: "Lux Photonics", group: "watch" }),
      past({ ticker: "ORB", name: "Orbital Freight" }),
    ],
    [comingCall()],
    "&group=validation",
  );
  const section = await screen.findByRole("region", { name: "What you expected, and what came" });
  expect(
    within(section)
      .getAllByRole("article")
      .map((one) => one.getAttribute("aria-label")),
  ).toEqual(["Orbital Freight, 2026Q4"]);
});

function story(log: Parameters<typeof stubApi>[1]) {
  stubApi((path) => (path.endsWith("/shape") ? { slices: [] } : []), log);
  render(
    <LeadStory
      call={came}
      listing={listing({ calls: [came] })}
      positionUsd={250_000}
      links={noLinks}
    />,
  );
}

test("the page of a call shows what was expected of it", async () => {
  story([past({ fiscal_quarter: "2026Q3", entries: [entry({ results: "below" })] }), past()]);
  const own = await screen.findByRole("region", { name: "What you expected" });
  expect(cells(own)[0]?.[1]).toBe("Above its outlook");
});

test("the page of a call without an entry says nothing of it", async () => {
  story([past({ fiscal_quarter: "2026Q3" })]);
  await screen.findByText("The published numbers");
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.queryByText("What you expected")).toBeNull();
});
