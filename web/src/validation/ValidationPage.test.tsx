import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import type { HandCheck, SignalCard, ValidationReport } from "../api/api";
import { Outdated } from "../Outdated";
import { listing } from "../testing/invented";
import { madeUpReport } from "../testing/report";
import { problem, stubApi } from "../testing/stubApi";
import { ValidationPage } from "./ValidationPage";

// jsdom has no layout, so nothing to scroll.
beforeEach(() => {
  Element.prototype.scrollIntoView = () => {};
});

/** The page with the made-up report and these changes. */
async function open(changes: Partial<ValidationReport> = {}, handCheck: HandCheck | null = null) {
  stubApi((path) =>
    path === "/signals/validation"
      ? madeUpReport(changes)
      : listing({ calls: [], hand_check: handCheck }),
  );
  render(<ValidationPage />);
  await screen.findByText(/Computed on/);
  await vi.waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
}

const card = (changes: Partial<SignalCard> = {}): SignalCard => ({
  ...(madeUpReport().card as SignalCard),
  ...changes,
});

const main = () => screen.getByRole("main").textContent ?? "";

/** The text of a folded part, found by its heading. */
function part(title: string): HTMLDetailsElement {
  const heading = screen.getByRole("heading", { level: 2, name: title });
  return heading.closest("details") as HTMLDetailsElement;
}

/** A table's rows of texts, each under the names of its columns. */
function table(label: string): Record<string, string>[] {
  const [head, ...rows] = within(screen.getByRole("region", { name: label, hidden: true }))
    .getAllByRole("row", { hidden: true })
    .map((row) => [...row.children].map((cell) => cell.textContent ?? ""));
  return rows.map((row) => Object.fromEntries(row.map((cell, at) => [head?.[at] ?? "", cell])));
}
const column = (label: string, name: string) => table(label).map((row) => row[name]);

/** The four entries under the answer, by label. */
const status = () =>
  Object.fromEntries(
    screen
      .getAllByRole("term")
      .map((term) => [term.textContent, term.nextElementSibling?.textContent ?? ""]),
  );

test("the answer comes first, with what limits it, then how far the test is", async () => {
  await open();
  const [question, answer, limits, first] = [
    "Do the signals improve on the published numbers?",
    "No difference shown: the 95% interval includes zero.",
    "5 of 6 calls are a backtest: read after the entry, so nobody could have acted on their signals. An early indication from few calls in two industries, not investment advice. NOTES notes on what limits this result follow below.".replace(
      "NOTES",
      String(madeUpReport().notes.length),
    ),
    "Newly avoided calls",
  ];
  expect(main().startsWith([question, answer, limits, first].join(""))).toBe(true);
  expect(status()).toEqual({
    "Newly avoided calls": expect.stringMatching(
      /^12 of 40No decision yet: 12 of the 40 calls it needs\.Only calls announced after 2026-12-25 count\./,
    ),
    "Read in time": expect.stringMatching(/^9 of 40Of the calls announced after 2026-12-25/),
    "Hand check": "Not done yetHow many warnings the readings miss has not been measured.",
    "Next review": "Wed 31 Mar 2027Of these counts. A review is not a decision.",
  });
});

test("nothing is hidden without a line that says what it is", async () => {
  await open();
  const folded = [...document.querySelectorAll("details")];
  expect(folded.map((one) => one.querySelector("h2")?.textContent)).toEqual([
    "The result of the calls in time alone",
    "When the signals are judged",
    "What the signals add to the published numbers",
    "The same question, checked more strictly",
    "Each rule on its own",
    "The calls behind the result",
    "Kept calls after trading costs",
    "Keep in mind",
    "Fixed definitions",
    "Every rule, by weeks and days",
    "Calls read and calls left out",
  ]);
  for (const one of folded) {
    expect(one.open).toBe(false);
    expect(one.querySelector("summary > span")?.textContent).toBeTruthy();
  }
});

test("a finished hand check is shown with all that limits it", async () => {
  await open({}, {
    calls: 40,
    agreed: 34,
    agreed_low: 0.7,
    agreed_high: 0.93,
    agreed_by_finding_nothing: 30,
    flagged: 9,
    flagged_agreed: 5,
    flagged_needed: 10,
    missed: 3,
    added: 4,
    checked_at: "2027-02-01T03:00:00Z",
  } as HandCheck);
  const words = (await screen.findByText("34 of 40 agreed")).parentElement?.textContent;
  expect(words).toContain("95% interval 70% to 93%");
  expect(words).toContain("nothing can be concluded about flagged calls");
});

test("the report stands when the hand check cannot be loaded", async () => {
  stubApi((path) => (path === "/signals/validation" ? madeUpReport() : problem(503, "no")));
  render(<ValidationPage />);
  expect(await screen.findByText("Could not be loaded")).toBeTruthy();
  expect(main()).toContain("No difference shown");
});

const change = madeUpReport().improvements[0] as ValidationReport["improvements"][number];
const improvement = (
  spread_change: number | null,
  low: number | null,
  high: number | null,
  newly_avoided = 14,
) => ({ ...change, spread_change, low, high, newly_avoided });

test.each([
  [[improvement(0, 0, 0, 0)], "The signals changed nothing"],
  [[improvement(null, null, null, 0)], "Too few calls to tell."],
  [[improvement(0.6, null, null)], "Too few calls to tell."],
  [[improvement(null, null, null)], "Too few calls to tell."],
  [[], "Too few calls to tell."],
  [[improvement(0.6, 0.1, 1.5)], "Adding the signals widened the spread"],
  [[improvement(-0.6, -1.5, -0.1)], "Adding the signals narrowed the spread"],
])("the question is answered from the improvement %#", async (improvements, expected) => {
  await open({ improvements });
  expect(document.querySelector(".answer-words")?.textContent).toContain(expected);
});

test("the main result has its interval, and the calls in time stand apart", async () => {
  await open();
  const result = within(screen.getByRole("region", { name: "The main result" }));
  expect(result.getByText("+0.60 pts")).toBeTruthy();
  expect(result.getByText("95% interval: -0.40 to +1.50")).toBeTruthy();
  expect(result.getByText("Calls only the signals avoided: 14")).toBeTruthy();
  const inTime = part("The result of the calls in time alone").textContent;
  expect(inTime).toContain("+2.20 pts");
  expect(column("Each rule, calls in time alone", "Spread")).toEqual(["+3.30"]);
});

test("calls that are all in time are no backtest, and have no result of their own", async () => {
  const measured = madeUpReport().measured.map((call) => ({ ...call, in_time: true }));
  await open({ measured });
  expect(main()).toContain("Every call was read before the entry, in time to act on its signals.");
  expect(main()).not.toContain("backtest:");
  expect(screen.queryByText("The result of the calls in time alone")).toBeNull();
});

test("too small a sample shows its calls and no average anywhere", async () => {
  const report = madeUpReport();
  const small = (result: (typeof report.results)[number]) => ({
    ...result,
    kept_mean: 7.77,
    kept_mean_after_costs: 7.77,
    kept_mean_after_hedged_costs: 7.77,
    spread: 7.77,
    spread_low: null,
    spread_high: null,
    avoided_lagging_share: 0.55,
  });
  const tooSmall = improvement(7.77, null, null, 1);
  await open({
    results: report.results.map(small),
    in_time_results: report.in_time_results.map(small),
    improvements: report.improvements.map((one) => ({ ...tooSmall, weeks: one.weeks })),
    in_time_improvement: tooSmall,
    checks: report.checks.map((check) => ({ ...check, improvement: tooSmall })),
  });
  expect(main()).toContain("Calls only the signals avoided: 1");
  expect(main()).toContain("Calls avoided: 12, kept: 34");
  expect(main()).toContain("7 of 12");
  expect(main()).not.toMatch(/7\.77|55%| pts/);
});

test("no call newly avoided replaces a change of zero", async () => {
  await open({ improvements: [improvement(0, null, null, 0)] });
  expect(main()).toContain("Change in spread after 5 trading days: no call newly avoided");
  expect(main()).not.toContain("+0.00 pts");
});

test("each rule on its own says what its interval allows", async () => {
  await open();
  const rules = part("Each rule on its own").textContent;
  expect(rules).toContain(
    "Published numbers: no difference shown: the 95% interval includes zero.",
  );
  expect(rules).toContain("Numbers + signals: the kept calls did better");
  expect(rules).not.toContain("Signals only");
});

test("the horizons are the report's own and the shortest leads", async () => {
  const { results, improvements } = madeUpReport();
  const days = (of: number) => (of === 5 ? 3 : 10);
  const moved = <One extends { trading_days: number }>(one: One) => ({
    ...one,
    trading_days: days(one.trading_days),
  });
  await open({ results: results.map(moved), improvements: improvements.map(moved) });
  expect(main()).toContain("Change in spread after 3 trading days");
  expect(main()).toContain("The main measure is 3 trading days");
  expect(column("Kept calls after trading costs", "Days")).toEqual(["3", "3", "3", "10"]);
  expect(column("Changes elsewhere", "Calls")).toEqual([
    "Fed or inflation weeks, 3 trading days",
    "Quiet weeks, 3 trading days",
    "All weeks, 10 trading days",
  ]);
});

test("the other results are complete", async () => {
  await open();
  expect(column("Changes elsewhere", "Change in spread")).toEqual([
    "–",
    "No call newly avoided",
    "+1.10",
  ]);
  expect(column("Changes elsewhere", "95% interval")).toEqual([
    "Too few calls",
    "–",
    "-2.00 to +4.00",
  ]);
  expect(table("All weeks, 5 trading days")).toEqual([
    {
      Rule: "Published numbers",
      Spread: "+0.90",
      "95% interval": "-0.80 to +2.70",
      Avoided: "12",
      Kept: "34",
      "Avoided that lagged": "55%",
    },
    expect.objectContaining({ Rule: "Numbers + signals", "95% interval": "+0.10 to +3.00" }),
    // Without an interval there is no average, and the share is given as calls.
    expect.objectContaining({ Spread: "–", "Avoided that lagged": "7 of 12" }),
  ]);
  expect(column("Fed or inflation weeks, 5 trading days", "95% interval")).toEqual([
    "Too few calls",
  ]);
});

test("the costs name their assumptions and the break-even", async () => {
  const [one, two] = madeUpReport().results;
  if (!one || !two) throw new Error("no results");
  const unknown = { kept_mean_after_costs: null, kept_mean_after_hedged_costs: null };
  await open({ results: [one, { ...two, kept_mean: -0.1, ...unknown }] });
  const label = "Kept calls after trading costs";
  expect(column(label, "Before costs")).toEqual(["+0.25", "-0.10"]);
  expect(column(label, "After buying")).toEqual(["+0.05", "–"]);
  expect(column(label, "With hedging")).toEqual(["-0.15", "–"]);
  expect(column(label, "Break-even")).toEqual(["0.25", "None"]);
  const words = part(label).textContent;
  expect(words).toContain("a position of USD 1,000,000");
  expect(words).toContain("an assumption and not a measurement");
  expect(words).toContain("The fee for borrowing shares is not included.");
});

test("the answer leads to the notes and opens them", async () => {
  await open();
  const link = screen.getByRole("link", { name: /notes on what limits this result/ });
  expect(link.getAttribute("href")).toBe(`#${part("Keep in mind").id}`);
  fireEvent.click(link);
  expect(part("Keep in mind").open).toBe(true);
});

test("a report without notes points to none", async () => {
  await open({ notes: [] });
  expect(main()).not.toContain("follow below");
});

test("after the decision the status speaks of no later end", async () => {
  const increment = { ...card().increment, flagged: 45 };
  await open({ card: card({ decision: "keep", decided_on: "2028-03-01", increment }) });
  expect(status()["Newly avoided calls"]).toMatch(/^45 of 40 neededDecided on 2028-03-01, once/);
  expect(status()["Newly avoided calls"]).not.toContain("at the latest");
});

test("the definitions state the baseline and its limits", async () => {
  await open();
  const words = part("Fixed definitions").textContent;
  for (const said of [
    "avoids a call when at least two of these three warn: the company’s own earnings per share below the low end of the outlook it gave one quarter before",
    "Earnings that cannot be compared, for example because the company gave no such outlook, are no warning",
    "below the revenue just reported, which can be the season alone",
    "show both to be on its non-GAAP basis; otherwise it is no warning",
    "The checks were not: they came after a first result",
    "A later reading never replaces an earlier one that counts",
  ]) {
    expect(words).toContain(said);
  }
});

test("every note is shown as written", async () => {
  await open();
  const notes = within(part("Keep in mind")).getAllByRole("listitem", { hidden: true });
  expect(notes.map((note) => note.textContent)).toEqual(madeUpReport().notes);
});

test("the checks stand with their limits", async () => {
  await open();
  const words = part("The same question, checked more strictly").textContent;
  expect(column("Checks", "Check")).toEqual([
    "Reaction-only baseline",
    "Without announcing peers",
    "Adjusted for beta",
    "New-period outlook",
    "Analysts’ estimate",
  ]);
  expect(column("Checks", "Added on").at(-1)).toBe("2026-12-28");
  expect(column("Checks", "Calls tested")).toEqual(["40", "7", "40", "7", "0"]);
  expect(column("Checks", "Change in spread")).toEqual([
    "+0.60",
    "-0.70",
    "–",
    "No call newly avoided",
    "Nothing tested yet",
  ]);
  expect(column("Checks", "95% interval")).toEqual([
    "+0.10 to +1.50",
    "-1.50 to +0.20",
    "Too few calls",
    "–",
    "–",
  ]);
  expect(words).toContain(
    "same way as the main result: 1 of the 2 that can be compared; 3 cannot.",
  );
  expect(words).toContain("they do not confirm the result independently");
  expect(words).toContain("An interval that includes zero shows no difference.");
  expect(words).toContain("only calls announced after the day it was added are an honest test");
  expect(words).toContain("The checks do not replace the main result.");
});

test("the increment of the calls that count is marked as interim", async () => {
  await open();
  expect(table("Increment")).toEqual([
    {
      Calls: "All measured",
      Flagged: "12",
      "In weeks": "5",
      "Not flagged": "30",
      Overlap: "2",
      Increment: "-1.00",
      "95% interval": "-2.00 to +0.50",
    },
    expect.objectContaining({
      Calls: "Announced after 2026-12-25",
      Increment: "+4.00",
      "95% interval": "+0.50 to +7.00 (interim, no decision)",
    }),
  ]);
  const words = part("What the signals add to the published numbers").textContent;
  expect(words).toContain("All measured calls: no difference shown: the 95% interval includes");
  expect(words).toContain(
    "Announced after 2026-12-25: in this sample the signals found laggards the published numbers had missed; an early indication only.",
  );
  expect(words).toContain("added on 2026-12-25, after 11 calls had been seen");
});

const BY = { ...card().increment, flagged: 40 };
test.each([
  ["keep", BY, "the score stays as a filter", "increment +4.00, 95% interval +0.50 to +7.00."],
  [
    "retire",
    { ...BY, value: null, low: null, high: null },
    "the score is retired, and the quotes stay",
    "not flagged: 95% interval too few calls.",
  ],
  [
    "not_measured",
    { ...BY, value: null, low: null, high: null },
    "could not be measured, and the validation ends",
    "95% interval too few calls.",
  ],
] as const)(
  "the decision %s is shown with what it rests on",
  async (decision, by, words, found) => {
    await open({
      card: card({ decision, decided_on: "2027-09-01", decided_by: by, next_review_on: null }),
    });
    const decided = `Decided on 2027-09-01, once: ${words}.`;
    expect(status()["Newly avoided calls"]).toContain(decided);
    const rule = part("When the signals are judged").textContent;
    expect(rule).toContain(decided);
    expect(rule).toContain("It rests on 40 newly avoided calls, 3 of them not in time, and 30");
    expect(rule).toContain(found);
    expect(rule).toContain("Later calls never change it.");
    expect(rule).not.toContain("Next review");
    expect(status()["Next review"]).toMatch(/^None/);
    expect(column("Increment", "95% interval")[1]).toBe("+0.50 to +7.00 (decides nothing now)");
  },
);

test("the stopping rule is a proposal until it is confirmed, and a due decision waits", async () => {
  await open({
    card: card({
      confirmed_on: null,
      known_at_confirmation: null,
      decision: "due",
      due_since: "2027-08-24",
      next_review_on: null,
    }),
  });
  expect(screen.getByRole("note").textContent).toContain(
    "This stopping rule is a proposal. The developer still has to confirm it",
  );
  expect(main()).toContain("The decision is due since 2027-08-24 and waits for the developer’s");
  expect(main()).toContain("The rule as proposed: one decision");
  expect(column("Increment", "95% interval")[1]).toContain("(interim, no decision)");
});

test("the rule says when it was fixed, what counts and what not passing means", async () => {
  const waiting = [{ ticker: "AAA", fiscal_quarter: "2027Q1", release_of: "2026Q4" }];
  await open({ card: card({ known_at_confirmation: 2, waiting_for_release: waiting }) });
  expect(screen.queryByRole("note")).toBeNull();
  const rule = part("When the signals are judged").textContent;
  for (const words of [
    "2026-12-25, confirmed on 2026-12-29 (newly avoided calls known by then: 2, which weakens the test), its EPS condition on 2026-12-28. Only calls announced after 2026-12-25 count here",
    "27 intervals. The more there are, the more likely one of them leaves out zero by chance",
    "9 of 40 announced calls",
    "Not in time, but counted all the same: 3",
    "Overlap: 2",
    "1 measured calls for which an earnings release",
    "is not read yet: AAA 2027Q1 (the release of 2026Q4)",
    "3 measured calls that were read only after the close of their fifth trading day",
    "Next review of these counts: 2027-03-31",
    "Not passing means no evidence, not proof of no effect",
    "With a true effect of 3 points the score would be retired about 3 times in 10",
  ]) {
    expect(rule).toContain(words);
  }
});

test("an older report says that it has none of what came later", async () => {
  await open({ increment: null, card: null, coverage: null });
  expect(main().match(/it was computed before this was measured/g)).toHaveLength(3);
  expect(status()["Newly avoided calls"]).toBe("Not in this report");
});

test("the calls read are shown by week and industry, newest first, and those left out", async () => {
  await open();
  expect(table("Calls read").map((row) => Object.values(row))).toEqual([
    ["All", "Semiconductors", "8", "5", "2"],
    ["All", "Software", "16", "6", "2"],
    ["2027-02-01", "Software", "8", "5", "2"],
    ["2027-01-25", "Software", "8", "1", "0"],
    ["2027-01-25", "Semiconductors", "8", "5", "2"],
  ]);
  expect(table("Calls left out").map((row) => Object.values(row))).toEqual([
    ["no price", "3"],
    ["no estimate", "4"],
  ]);
  expect(main()).toContain(
    "46 calls measured, 7 left out. Announced from 2026-04-01 to 2027-01-20.",
  );
  expect(main()).toContain("Read by made-up-model. Computed on 2027-03-01.");
});

const AWAITED = {
  ticker: "PPP",
  last_price_on: "2027-02-03",
  calls: [
    { ticker: "AAA", fiscal_quarter: "2027Q1" },
    { ticker: "BBB", fiscal_quarter: "2026Q4" },
  ],
  holds_decision: true,
};

test("calls that wait for prices are named with what to enter", async () => {
  await open({ prices_awaited: [AWAITED] });
  const alert = screen.getByRole("alert").textContent;
  expect(alert).toContain(
    "Calls that wait for prices: 2. They are not measured, and no decision can be made.",
  );
  expect(alert).toContain(
    "PPP has no price after 2027-02-03. Waiting for it: AAA 2027Q1, BBB 2026Q4",
  );
  expect(alert).toContain('"PPP": date(2027, 2, 3),');
});

test.each([
  ["none of them counts", { prices_awaited: [{ ...AWAITED, holds_decision: false }] }],
  [
    "it is made already",
    {
      prices_awaited: [AWAITED],
      card: card({ decision: "retire", decided_on: "2027-05-07", next_review_on: null }),
    },
  ],
])("no decision is called held when %s", async (_, changes) => {
  await open(changes);
  expect(screen.getByRole("alert").textContent).toContain("They are not measured.");
});

test("the measured calls are listed and can be downloaded", async () => {
  await open();
  expect(table("Measured calls")[0]).toEqual({
    Call: "AAA 2026Q4",
    Announced: "2027-01-20",
    "After 5 days": "-5.63",
    "Without announcing peers": "-3.13",
    "Adjusted for beta": "-6.00",
    "Avoided by": "Numbers",
    Score: "0",
    "In time": "No",
    "After 20 days": "-2.00",
    "Opening gap": "-2.50",
    Cost: "0.31",
  });
  expect(column("Measured calls", "Avoided by")).toEqual([
    "Numbers",
    "Signals",
    "Both",
    "–",
    "–",
    "Both",
  ]);
  expect(column("Measured calls", "Adjusted for beta")[3]).toBe("–");
  const link = within(part("The calls behind the result")).getByRole("link", {
    name: "Download all columns as CSV",
    hidden: true,
  });
  expect(link.getAttribute("download")).toBe("measured-calls.csv");
  expect(decodeURIComponent(link.getAttribute("href") ?? "")).toContain("\nFFF,2026Q4,");
});

test("without a measured call there is nothing to download", async () => {
  await open({ measured: [], announced_to: null });
  expect(main()).toContain("No call has been measured yet.");
  expect(main()).toContain("Announced from 2026-04-01 on.");
  expect(main()).not.toContain("Download");
});

test("a chosen call shows its peers, stands in the address and leads to its story", async () => {
  await open();
  const behind = part("The calls behind the result");
  behind.open = true;
  fireEvent.click(within(behind).getByRole("link", { name: "AAA 2026Q4" }));
  expect(window.location.search).toBe("?page=validation&company=AAA&quarter=2026Q4");
  const call = within(screen.getByRole("article", { name: "AAA 2026Q4" }));
  expect(document.activeElement).toBe(call.getByRole("heading", { level: 3 }));
  const words = screen.getByRole("article").textContent;
  expect(words).toContain("Entry: close of 2027-01-21");
  expect(words).toContain("share -4.13%, peers’ mean +1.50%, difference -5.63");
  expect(words).toContain("After 20 trading days (close of 2027-02-18)");
  expect(words).toContain("Avoided by these rules: Published numbers, Numbers + signals");
  expect(words).toContain("Read: 2027-01-23 09:30 UTC, a backtest, read after the entry");
  expect(words).toContain("1 of 2 peers announced their own results");
  expect(column("Peers of AAA", "Peer")).toEqual(["QQQ", "PPP"]);
  expect(call.getByRole("link").getAttribute("href")).toBe("/?company=AAA&quarter=2026Q4");
});

test.each([
  ["ccc", "CCC 2026Q4", "Avoided by these rules"],
  ["zzz", "ZZZ 2026Q4 is not among the measured calls", "counts the reasons"],
])("an address with %s opens the calls there", async (company, heading, words) => {
  window.history.replaceState(null, "", `/?page=validation&company=${company}&quarter=2026Q4`);
  await open();
  expect(part("The calls behind the result").open).toBe(true);
  expect(document.activeElement?.textContent).toBe(heading);
  expect(document.activeElement?.closest("article")?.textContent).toContain(words);
});

test("the page says what it waits for, and what to run without a report", async () => {
  stubApi(() => new Promise(() => {}));
  render(<ValidationPage />);
  expect(screen.getByRole("status").textContent).toBe("Loading the validation.");
});

test.each([
  [404, "no validation has been computed yet; run `uv run signals-validate`"],
  [503, "the latest validation was computed in an older format; run `uv run signals-validate`"],
])("HTTP %i says what to run", async (status, detail) => {
  stubApi(() => problem(status, detail));
  render(<ValidationPage />);
  const alert = await screen.findByRole("alert");
  expect(alert.querySelector("code")?.textContent).toBe("uv run signals-validate");
});

test.each([
  ["check", { checks: [{ ...madeUpReport().checks[0], check: "made_up" }] }],
  ["decision", { card: { ...card(), decision: "made_up" } }],
])("a %s that this page does not know is not skipped in silence", async (_, changes) => {
  stubApi((path) =>
    path === "/signals/validation" ? { ...madeUpReport(), ...changes } : listing(),
  );
  // React reports the error that the boundary catches.
  const { error } = console;
  console.error = () => {};
  render(
    <Outdated>
      <ValidationPage />
    </Outdated>,
  );
  expect((await screen.findByRole("alert")).textContent).toContain("different versions");
  console.error = error;
});
