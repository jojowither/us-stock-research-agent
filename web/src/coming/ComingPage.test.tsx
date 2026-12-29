import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { ComingCall, ComingCalls, ListedCall, ReleaseNumbers } from "../api/api";
import { Page } from "../Page";
import {
  comingCall,
  comingCalls,
  doubt,
  HOLD,
  listedCall,
  milestoneDelay,
  nothingReleased,
  readBefore,
  revenueAbove,
  unread,
} from "../testing/invented";
import { problem, stubApi } from "../testing/stubApi";

const lastCall = (changes: Partial<ListedCall> = {}) =>
  listedCall({ fiscal_quarter: "2026Q3", announced_at: "2026-10-27T20:05:00Z", ...changes });
const tone = {
  ...milestoneDelay,
  kind: "cautious_tone" as const,
  explanation: "Orders come in slowly.",
  evidence: [{ source: "release" as const, quote: "Orders remain slow." }],
};
const outlook: ReleaseNumbers = {
  ...nothingReleased,
  read_at: "2026-10-29T09:00:00Z",
  outlook: "lowered",
  revenue: { value: "43000000", quote: "Revenue was $43.0 million." },
  next_quarter: {
    period: "2026Q4",
    revenue: { low: "38000000", high: "42000000", quote: "We expect $38 to $42 million." },
    eps_non_gaap: { low: "-0.14", high: "-0.11", quote: "We expect a loss of $0.11 to $0.14." },
  },
  next_quarter_change: -6.9767,
};

const warned = comingCall({
  last_call: lastCall({
    caution_score: 3,
    flagged: true,
    signals: [{ ...tone, new_in_call: false }, milestoneDelay],
    release: outlook,
  }),
  past_reactions: [
    {
      fiscal_quarter: "2026Q3",
      announced_at: "2026-10-27T20:05:00Z",
      reaction: -6.254,
      reaction_vs_peers: -4.1,
      peers_with_prices: 22,
      peers: 24,
      reaction_days: 1,
      reported_earlier: false,
    },
    {
      fiscal_quarter: "2026Q2",
      announced_at: "2026-07-28T12:05:00Z",
      reaction: 3.1,
      reaction_vs_peers: null,
      peers_with_prices: null,
      peers: null,
      reaction_days: 2,
      reported_earlier: true,
    },
  ],
});
const waiting = comingCall({
  ticker: "ORB",
  name: "Orbital Freight",
  industry: "space",
  expected_on: "2027-02-02",
  last_call: lastCall({ ...unread("not_asked_yet"), ticker: "ORB" }),
});
const late = comingCall({
  ticker: "LUX",
  name: "Lux Photonics",
  industry: "quantum",
  group: "watch",
  expected_on: "2027-01-20",
  overdue: true,
});

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn(); // jsdom has neither
  vi.stubGlobal("matchMedia", () => ({ matches: false }));
});
afterEach(() => vi.useRealTimers());

async function open(calls: ComingCall[], address = "", changes: Partial<ComingCalls> = {}) {
  window.history.replaceState(null, "", `/?page=coming${address}`);
  const asked = stubApi(() => comingCalls({ calls, ...changes }));
  render(<Page />);
  await screen.findByRole("group", { name: "Group" });
  return asked;
}
const card = (name: string) => screen.getByRole("article", { name });
const names = () =>
  screen.queryAllByRole("article").map((one) => one.querySelector("h3")?.textContent);
/** What stands under a label of the row. */
const part = (name: string, label: RegExp) =>
  within(card(name)).getByText(label, { selector: "dt" }).nextElementSibling?.textContent ?? "";
const missing = () => screen.getByText("What is missing.").parentElement?.textContent;
const expand = (name: string) =>
  fireEvent.click(within(card(name)).getByRole("button", { name: /details/i }));

test("the page has its own address, heading and title, and asks for the coming calls alone", async () => {
  const asked = await open([warned]);
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Coming calls");
  expect(document.title).toBe("Coming calls – Earnings Signals");
  expect(asked).toEqual(["/signals/coming"]);
  const current = screen
    .getByRole("navigation", { name: "Pages" })
    .querySelector("[aria-current=page]");
  expect(current?.textContent).toBe("Coming calls");
});

test("who comes when: by week, each day marked as an estimate, without a countdown", async () => {
  await open([warned, waiting]);
  expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
    "Week of Mon 25 Jan 2027",
    "Week of Mon 1 Feb 2027",
  ]);
  const when = part("Kestrel Air Taxi", /When/);
  expect(when).toContain("Tue 26 Jan 2027");
  expect(when).toContain("Estimated from last year, usually within a week");
  expect(screen.getByRole("main").textContent).toContain("a company can announce much earlier");
  expect(document.body.textContent).not.toMatch(/\bdays? left|in \d+ days|h left/);
});

test("a Company whose estimated day has passed stands first, as one without a release found", async () => {
  await open([late, warned]);
  expect(screen.getAllByRole("heading", { level: 2 })[0]?.textContent).toBe("No release found yet");
  const when = part("Lux Photonics", /When/);
  expect(when).toMatch(/^No release found yet/);
  expect(when).toContain("Wed 20 Jan 2027");
  expect(when).toContain("stimated from last year, usually within a week");
});

test("an index names all of them first, with the score or that there is none", async () => {
  await open([late, warned, waiting]);
  const index = screen.getByRole("navigation", { name: "Companies at a glance" });
  const links = within(index).getAllByRole("link");
  expect(index.textContent).toContain("Days estimated from last year, usually within a week");
  expect(links.map((link) => [link.getAttribute("href"), link.textContent])).toEqual([
    ["#coming-LUX", "Lux Photonics, watch group Score 0 No release found yet"],
    ["#coming-KAT", "Kestrel Air Taxi Score 3, flagged Tue 26 Jan 2027 Reaction -6.25%"],
    ["#coming-ORB", "Orbital Freight Not read Tue 2 Feb 2027"],
  ]);
  expect(document.getElementById("coming-KAT")?.textContent).toBe("Kestrel Air Taxi");
});

test("a row says what the last call warned of, in management's words", async () => {
  await open([warned]);
  const last = part("Kestrel Air Taxi", /Last call, 2026Q3/);
  expect(last).toContain("3");
  expect(last).toContain("Milestone delay");
  expect(last).toContain("New in that call");
  expect(last).toContain("“We now expect the first flight in the fourth quarter.”");
  expect(last).toContain("Also cautious tone, already known");
  expect(card("Kestrel Air Taxi").querySelector(".flagged")?.textContent).toBe("3");
});

test("the last quarter's result stands under the outlook for the coming one, read or not", async () => {
  const outlook_result = {
    quarter_before: "2026Q2",
    figures: [revenueAbove],
    not_compared: null,
  };
  await open([
    comingCall({ last_call: lastCall({ release: outlook, outlook_result }) }),
    comingCall({ ...waiting, last_call: lastCall({ ...unread("not_asked_yet"), outlook_result }) }),
  ]);
  for (const name of ["Kestrel Air Taxi", "Orbital Freight"]) {
    expect(part(name, /^2026Q3 against its outlook$/)).toBe(
      "Revenue aboveRevenue USD 43 million, expected USD 38 to 42 million: +7.50% from the middleOutlook from the release of 2026Q2",
    );
  }
  const guided = card("Kestrel Air Taxi").querySelector(".coming-guided");
  expect([...(guided?.querySelectorAll("dt") ?? [])].map((dt) => dt.textContent)).toEqual([
    "Guided for 2026Q4",
    "2026Q3 against its outlook",
  ]);
});

test("a last quarter that is not announced has no result", async () => {
  await open([comingCall({ last_call: null })]);
  expect(card("Kestrel Air Taxi").textContent).not.toContain("against its outlook");
});

test("a read call without a warning says so, and shows its 0", async () => {
  await open([comingCall()]);
  const last = part("Kestrel Air Taxi", /Last call/);
  expect(last).toContain("0");
  expect(last).toContain("No warning found in that call");
});

test.each<[Parameters<typeof unread>[0], string]>([
  ["not_asked_yet", "Last call not read: transcript not asked for yet"],
  ["waiting_for_transcript", "Last call not read: waits for its transcript"],
  ["waiting_for_previous_transcript", "Last call not read: waits for the previous transcript"],
  ["no_transcript_expected", "Last call not read: no transcript expected"],
  ["older_format", "Not shown: the reading is in an older format"],
])(
  "an unread last call, %s, says why and never 0 or that there is no warning",
  async (state, why) => {
    await open([comingCall({ last_call: lastCall(unread(state)) })]);
    const last = part("Kestrel Air Taxi", /Last call/);
    expect(last).toContain(why);
    expect(last).toContain("No score");
    expect(last).not.toMatch(/No warning|\b0\b/);
    expand("Kestrel Air Taxi");
    expect(card("Kestrel Air Taxi").textContent).toMatch(/uv run signals-|is expected any more/);
    expect(card("Kestrel Air Taxi").textContent).not.toMatch(/No warning/);
  },
);

test("an unread last call still has its outlook and its past reactions", async () => {
  const last_call = lastCall({ ...unread("not_asked_yet"), release: outlook });
  await open([{ ...warned, last_call }]);
  expect(part("Kestrel Air Taxi", /Guided/)).toContain("Revenue USD 38 to 42 million");
  expect(part("Kestrel Air Taxi", /reactions/i)).toContain("-6.25%");
});

test("without an announcement of the quarter before, everything about it is not known", async () => {
  await open([comingCall({ last_call: null })]);
  const { textContent } = card("Kestrel Air Taxi");
  expect(textContent).toContain("The quarter before is not announced either");
  expect(textContent).not.toMatch(/No warning|\b0\b/);
});

test("the outlook for the quarter now coming stands in the row", async () => {
  await open([warned]);
  const guided = part("Kestrel Air Taxi", /Guided for 2026Q4/);
  expect(guided).toContain("Revenue USD 38 to 42 million");
  expect(guided).toContain("EPS -0.14 to -0.11 non-GAAP");
  expect(guided).toContain(
    "-6.98% from the USD 43 million of 2026Q3 to the middle of that outlook, season included",
  );
  expect(guided).toContain("Outlook lowered");
});

const nextQuarter = outlook.next_quarter;
test.each<[string, Partial<ReleaseNumbers>, string]>([
  ["not read", { read_at: null, next_quarter: null }, "Lowered, its figures have not been read"],
  [
    "outdated",
    { read_at: null, is_outdated: true, next_quarter: null },
    "Lowered, its figures are not shown: the reading of the release is outdated, and signals-update reads it again",
  ],
  ["refused", { next_quarter: null, refused: ["next_quarter_revenue"] }, "Revenue not known"],
  [
    "no outlook at all",
    { outlook: "none", next_quarter: null },
    "NoneNo outlook was found in the release",
  ],
  [
    "none for the quarter",
    { outlook: "maintained", next_quarter: null },
    "No figure for 2026Q4 found in the release",
  ],
  [
    "the year only",
    {
      next_quarter: null,
      year: {
        period: "2026",
        revenue: { low: "180000000", high: "180000000", quote: "About 180." },
      },
    },
    "No figure for 2026Q4 found in the release2026: revenue USD 180 million",
  ],
  [
    "another period",
    { next_quarter: nextQuarter && { ...nextQuarter, period: "2027Q1" } },
    "The release gives these figures for 2027Q1, not 2026Q4",
  ],
  [
    "too far away",
    { next_quarter_not_compared: "scope_changed" as const },
    "of 2026Q3: it differs by more than 40%, so the scope has probably changed, for example by a merger",
  ],
])("an outlook: %s", async (_, changes, words) => {
  const release = { ...outlook, next_quarter_change: null, ...changes };
  await open([comingCall({ last_call: lastCall({ release }) })]);
  expect(part("Kestrel Air Taxi", /Guided/)).toContain(words);
});

test("past reactions stand one by one with their days, and without an average", async () => {
  await open([warned]);
  const own = within(card("Kestrel Air Taxi"));
  const items = own.getAllByRole("listitem");
  expect(items.map((item) => item.textContent)).toEqual([
    "-6.25% against peers -4.10% 2026Q3 1 day",
    "+3.10%* against peers not known– 2026Q2 2 days",
  ]);
  expect(document.body.textContent).not.toMatch(/average|expected move/i);
  expand("Kestrel Air Taxi");
  // The table has the same ones, with more of each.
  expect(own.queryAllByRole("listitem")).toEqual([]);
  const rows = own.getAllByRole("row").slice(1);
  expect(rows.map((row) => [...row.children].map((cell) => cell.textContent))).toEqual([
    ["2026Q3", "Tue 27 Oct 2026", "-6.25%", "-4.10% (22 of 24 peers)", "1 day"],
    ["2026Q2", "Tue 28 Jul 2026", "+3.10%*", "Not known", "2 days"],
  ]);
});

test("without past reactions the row says so", async () => {
  await open([comingCall()]);
  expect(part("Kestrel Air Taxi", /reactions/i)).toContain("None known");
});

test("the details hold every quote, the release's words, the record and the way to the call", async () => {
  await open([warned]);
  expect(within(card("Kestrel Air Taxi")).queryByRole("button", { name: /Close/ })).toBeNull();
  expand("Kestrel Air Taxi");
  const own = within(card("Kestrel Air Taxi"));
  expect(own.getByRole("button", { name: /details/i }).getAttribute("aria-expanded")).toBe("true");
  expect(own.getAllByRole("article").map((one) => one.querySelector("h5")?.textContent)).toEqual([
    "Milestone delay",
    "Cautious tone",
  ]);
  const { textContent } = card("Kestrel Air Taxi");
  expect(textContent).toContain(milestoneDelay.explanation);
  expect(textContent).toContain("“Orders remain slow.”");
  expect(textContent).toContain("“We expect $38 to $42 million.”");
  expect(textContent).toContain("Read with the earnings release and the previous call.");
  expect(textContent).toContain("Last year it announced on Tue 27 Jan 2026");
  expect(own.getByRole("link", { name: /2026Q3/ }).getAttribute("href")).toBe(
    "/?company=KAT&quarter=2026Q3",
  );
});

const askedOnce = {
  answered: 1,
  last_answered_at: "2026-12-25T00:09:09Z",
  failed: 0,
  last_failed_at: null,
};

test.each([
  ["waiting_for_transcript", true],
  ["no_transcript_expected", true],
  ["waiting_for_previous_transcript", false], // its own transcript is stored
  ["ready_to_read", false],
  ["left_out", false],
] as const)("%s says that the source had no transcript: %s", async (state, says) => {
  const last_call = lastCall({ ...unread(state), transcript_requests: askedOnce });
  await open([{ ...waiting, last_call }]);
  expect(part("Orbital Freight", /^Last call/).includes("the source had none")).toBe(says);
});

test("a last call kept from a score by a held transcript says so and why", async () => {
  const last_call = lastCall({ ...unread("held_previous_transcript"), hold: HOLD });
  await open([{ ...waiting, last_call }]);
  const last = part("Orbital Freight", /^Last call/);
  expect(last).toContain("Score not shown: the previous call's transcript is held");
  expect(last).toContain("The transcript of 2026Q4: the source sent another call's transcript, as");
});

test("the heaviest new warning comes first, by the weights of the API", async () => {
  const funding = {
    ...milestoneDelay,
    kind: "funding_pressure" as const,
    evidence: [{ source: "call" as const, quote: "We need more cash." }],
  };
  const signals = [tone, milestoneDelay, funding];
  await open(
    [{ ...warned, last_call: lastCall({ caution_score: 9, flagged: true, signals }) }],
    "",
    {
      weights: { cautious_tone: 1, milestone_delay: 2, funding_pressure: 6 },
    },
  );
  const last = part("Kestrel Air Taxi", /^Last call/);
  expect(last).toContain("Funding pressure, milestone delay, cautious tone");
  expect(last).toContain("We need more cash.");
  expand("Kestrel Air Taxi");
  const told = within(card("Kestrel Air Taxi")).getAllByRole("heading", { level: 5 });
  expect(told.map((one) => one.textContent)).toEqual([
    "Funding pressure",
    "Milestone delay",
    "Cautious tone",
  ]);
});

test("a row says when its reading was late, outdated or made with less", async () => {
  const last_call = lastCall({
    in_time: false,
    read_at: "2026-11-03T21:00:00Z",
    had_release: false,
    record: { ...readBefore.record, standing: "other_model" },
    published: { reported_earlier: false, deadline: "2026-10-28T16:00:00-04:00" },
  });
  await open([comingCall({ last_call })]);
  const last = part("Kestrel Air Taxi", /Last call/);
  expect(last).toContain("Backtest, 6 days late");
  expect(last).toContain("Outdated reading");
  expect(last).toContain("Read without the earnings release");
});

test("the Watch Group is marked as not validated, the Validation Group is not", async () => {
  await open([late, warned]);
  expect(card("Lux Photonics").textContent).toContain("Watch group, not validated");
  expect(card("Kestrel Air Taxi").textContent).not.toMatch(/validated/);
  expect(screen.getByRole("note").textContent).toContain("not validated");
});

test("without a Watch Group Company there is no such note", async () => {
  await open([warned]);
  expect(screen.queryByRole("note")).toBeNull();
});

test("what is missing is said above the list, by ticker", async () => {
  await open([warned, waiting, comingCall({ ticker: "NEW", name: "New One", last_call: null })]);
  expect(missing()).toBe(
    "What is missing. Last call not read: ORB, NEW. Outlook not known: ORB, NEW. No past reaction: ORB, NEW.",
  );
});

test.each([
  ["no outlook", null],
  ["an outlook without figures", { period: "2026Q4" }],
])("an outlook whose figures were all refused is missing: %s", async (_, next_quarter) => {
  const refused: ReleaseNumbers["refused"] = ["next_quarter_revenue", "next_quarter_eps_gaap"];
  const release = { ...outlook, next_quarter, next_quarter_change: null, refused };
  await open([{ ...warned, last_call: lastCall({ release }) }]);
  expect(missing()).toBe("What is missing. Outlook figures not known: KAT.");
});

test("many that lack the same are counted, not named", async () => {
  const calls = Array.from({ length: 9 }, (_, index) => ({ ...waiting, ticker: `T${index}` }));
  await open([warned, ...calls]);
  expect(missing()).toContain("Last call not read: 9 of 10.");
});

test("when nothing is missing the page says that too", async () => {
  await open([warned]);
  expect(missing()).toContain("Nothing: every last call here is read");
});

test("Companies without an estimate are named below the list, by the same filters", async () => {
  const nil = { ticker: "NIL", name: "Nil Rockets", industry: "space", group: "watch" as const };
  await open([warned], "", { without_estimate: [nil] });
  const without = () => screen.queryByRole("region", { name: "Without an estimate" });
  expect(without()?.textContent).toContain("Nil Rockets (NIL)");
  // A date can be stored and still not be good enough for an estimate.
  expect(without()?.textContent).toContain("no estimated date");
  expect(without()?.textContent).not.toMatch(/stored/);
  fireEvent.click(screen.getByRole("button", { name: "Validation group" }));
  expect(without()).toBeNull();
});

test("group and industry limit the list; a group is a step back undoes, an industry is not", async () => {
  await open([late, warned, waiting]);
  expect(names()).toEqual(["Lux Photonics", "Kestrel Air Taxi", "Orbital Freight"]);
  const steps = window.history.length;
  fireEvent.click(screen.getByRole("button", { name: "Validation group" }));
  expect(names()).toEqual(["Kestrel Air Taxi", "Orbital Freight"]);
  expect(window.location.search).toBe("?page=coming&group=validation");
  const industry = screen.getByLabelText<HTMLSelectElement>("Industry");
  expect([...industry.options].map((option) => option.text)).toEqual([
    "All industries",
    "eVTOL",
    "Space",
  ]);
  fireEvent.change(industry, { target: { value: "space" } });
  expect(names()).toEqual(["Orbital Freight"]);
  expect(window.location.search).toBe("?page=coming&group=validation&industry=space");
  expect(window.history.length).toBe(steps + 1);

  const moved = () => new Promise((done) => addEventListener("popstate", done, { once: true }));
  await act(async () => {
    const back = moved();
    window.history.back();
    await back;
  });
  expect(names()).toHaveLength(3);
  await act(async () => {
    const forward = moved();
    window.history.forward();
    await forward;
  });
  expect(names()).toEqual(["Orbital Freight"]);
});

test("an industry that is not in the list limits nothing", async () => {
  await open([warned], "&industry=nuclear");
  expect(names()).toEqual(["Kestrel Air Taxi"]);
});

test("filters that leave nothing are announced", async () => {
  await open([warned], "&group=watch");
  expect(screen.getByRole("status").textContent).toBe("No coming call fits these filters.");
});

test("an address that names a Company opens its details, and opening one names it", async () => {
  await open([warned, waiting], "&company=orb");
  const isOpen = (name: string) =>
    within(card(name))
      .getByRole("button", { name: /details/i })
      .getAttribute("aria-expanded");
  expect([isOpen("Kestrel Air Taxi"), isOpen("Orbital Freight")]).toEqual(["false", "true"]);
  await vi.waitFor(() => expect(document.activeElement?.textContent).toBe("Orbital Freight"));
  // At once: a long smooth scroll of a page just opened does not always run.
  expect(Element.prototype.scrollIntoView).toHaveBeenCalledWith({ behavior: "auto" });
  const steps = window.history.length;
  expand("Kestrel Air Taxi");
  expect([isOpen("Kestrel Air Taxi"), isOpen("Orbital Freight")]).toEqual(["true", "true"]);
  expect(window.location.search).toBe("?page=coming&company=KAT");
  expect(window.history.length).toBe(steps);
  // The other one is still open.
  expand("Kestrel Air Taxi");
  expect(window.location.search).toBe("?page=coming&company=ORB");
  expand("Orbital Freight");
  expect(window.location.search).toBe("?page=coming");
});

test("an address with a card's mark goes to that card", async () => {
  await open([warned, waiting], "#coming-ORB");
  await vi.waitFor(() => expect(document.activeElement?.textContent).toBe("Orbital Freight"));
});

const { ticker: _, ...far } = { ...waiting, last_call: null };
test.each<[string, string, Partial<ComingCalls>, string]>([
  ["unknown", "GONE", {}, "GONE is not one of the companies that this tool follows."],
  [
    "later",
    "FAR",
    { not_listed: [{ ...far, ticker: "FAR", expected_on: "2027-02-25" }] },
    "FAR is not listed yet: its estimated day is Thu 25 Feb 2027.",
  ],
  [
    "long past",
    "OLD",
    { not_listed: [{ ...far, ticker: "OLD", expected_on: "2027-01-05" }] },
    "OLD is no longer listed: its estimated day, Tue 5 Jan 2027, passed more than 14 days ago without a stored announcement.",
  ],
  ["filtered out", "LUX&group=validation", {}, "The filters leave out LUX."],
])("a named Company that is not listed, %s, is said why", async (_, company, changes, words) => {
  await open([late, warned], `&company=${company}`, changes);
  const said = screen.getByText(words);
  expect(said.getAttribute("role")).toBe("status");
  // Above everything else: he reads it without scrolling.
  expect(said.previousElementSibling).toBeNull();
});

test("without any announcement stored nothing is said about a named Company", async () => {
  await open([], "&company=KAT");
  expect(screen.getByRole("status").textContent).toMatch(/^No announcement is stored yet/);
  expect(document.body.textContent).not.toMatch(/follows|is expected/);
});

test("without a coming call the page says so", async () => {
  await open([], "", { not_listed: [{ ...waiting, expected_on: "2027-02-25" }] });
  expect(
    screen.getByText("No company with an estimated day is expected in the next 14 days."),
  ).toBeTruthy();
  expect(screen.queryByRole("link", { name: /CSV/ })).toBeNull();
});

test("when the API cannot read its data the page says why", async () => {
  window.history.replaceState(null, "", "/?page=coming");
  stubApi(() => problem(503, "start it with `docker compose up -d`"));
  render(<Page />);
  expect((await screen.findByRole("alert")).textContent).toBe(
    "Start it with docker compose up -d.",
  );
});

test("the CSV holds the rows that are shown, in their order, and those without an estimate", async () => {
  const nil = {
    ticker: "NIL",
    name: "Nil Rockets",
    industry: "space",
    group: "validation" as const,
  };
  await open([late, warned, waiting], "&group=validation", { without_estimate: [nil] });
  const download = screen.getByRole("link", { name: "Download this list as CSV" });
  expect(download.getAttribute("download")).toBe("coming-calls-2027-01-24-validation.csv");
  const content = decodeURIComponent(
    (download.getAttribute("href") ?? "").split(",").slice(1).join(","),
  );
  const lines = content.trimEnd().split("\n");
  expect(lines.map((line) => line.split(",")[0])).toEqual(["ticker", "KAT", "ORB", "NIL"]);
});

test.each<[string, Partial<ReleaseNumbers>, string, string]>([
  ["the reading does not settle it", {}, "Not known", "Outlook not known: KAT."],
  ["the year was refused", { refused: ["year_revenue"] }, "Not known", "Outlook not known: KAT."],
  [
    "an outlook is given, but its year was refused",
    { gives_outlook: true, refused: ["year_revenue"] },
    "Not known",
    "Outlook not known: KAT.",
  ],
  [
    "compared, but the year was refused",
    { outlook: "maintained", refused: ["year_revenue"] },
    "No figure for 2026Q4 found in the releaseThe year: revenue not known",
    "Outlook figures not known: KAT.",
  ],
  [
    "compared, with a year, but the quarter was refused",
    {
      outlook: "maintained",
      year: {
        period: "2026",
        revenue: { low: "180000000", high: "180000000", quote: "About 180." },
      },
      refused: ["next_quarter_revenue"],
    },
    "Revenue not known",
    "Outlook figures not known: KAT.",
  ],
  [
    "lowered as the call's reading says, and the release is not read",
    { outlook: "lowered", read_at: null },
    "Lowered, its figures have not been read",
    "Outlook figures not known: KAT.",
  ],
])("the row and the details agree on an outlook: %s", async (_, changes, words, lacking) => {
  const release: ReleaseNumbers = {
    ...nothingReleased,
    read_at: "2026-10-29T09:00:00Z",
    outlook: "not_known",
    ...changes,
  };
  await open([{ ...warned, last_call: lastCall({ release }) }]);
  expect(part("Kestrel Air Taxi", /Guided/)).toContain(words);
  expect(missing()).toBe(`What is missing. ${lacking}`);
  expand("Kestrel Air Taxi");
  const first = document.querySelector(".coming-lines .first")?.textContent;
  expect(words.toLowerCase().startsWith(first ?? "-")).toBe(changes.outlook !== "maintained");
});

test("a flagged call says so in a word, and the page says what that means", async () => {
  await open([warned, waiting], "", { flag_score: 7 });
  expect(part("Kestrel Air Taxi", /Last call/)).toContain("Flagged");
  expect(part("Orbital Freight", /Last call/)).not.toContain("Flagged");
  const page = screen.getByRole("main").textContent;
  expect(page).toContain("adds the weights of the warnings that were new in the last call");
  expect(page).toContain("At 7 or more the call is flagged, and its score is red");
});

test("an outdated reading and one in an older format are not taken for a current one", async () => {
  const record = { ...readBefore.record, standing: "other_model" as const };
  const outdated = { ...warned, last_call: { ...warned.last_call, record } as ListedCall };
  const older = { ...waiting, last_call: lastCall(unread("older_format")) };
  const unannounced = comingCall({ ticker: "NEW", name: "New One", last_call: null });
  await open([outdated, older, unannounced]);
  const index = screen.getByRole("navigation", { name: "Companies at a glance" });
  expect(
    within(index)
      .getAllByRole("link")
      .map((link) => link.textContent),
  ).toEqual([
    "Kestrel Air Taxi Score 3, flagged, outdated Tue 26 Jan 2027 Reaction -6.25%",
    "Orbital Freight Older format Tue 2 Feb 2027",
    "New One Not known Tue 26 Jan 2027",
  ]);
  expect(missing()).toContain(
    "Last call not read: NEW. Reading outdated: KAT. Reading in an older format: ORB.",
  );
});

test("a doubted transcript is said beside the score of the last call", async () => {
  await open([{ ...warned, last_call: { ...warned.last_call, doubt } as ListedCall }]);
  const index = screen.getByRole("navigation", { name: "Companies at a glance" });
  expect(index.textContent).toContain("Score 3, flagged, in doubt");
  expect(part("Kestrel Air Taxi", /Last call/)).toContain(
    "Transcript in doubt: the transcript may be cut off, as it has no closing words at its end",
  );
  expect(missing()).toContain("Transcript in doubt: KAT.");
});

test("the * is explained where it stands", async () => {
  await open([warned, waiting]);
  expect(part("Kestrel Air Taxi", /reactions/i)).toContain("* reported before");
  expect(part("Orbital Freight", /reactions/i)).not.toContain("*");
});

test("the head says how many of this week's last calls are read", async () => {
  const today = { as_of: "2027-01-27" }; // a Wednesday
  await open([late, warned, { ...waiting, expected_on: "2027-01-29" }, waiting], "", today);
  expect(screen.getByText("This week: 1 of 2 last calls read.")).toBeTruthy();
});

test("on a weekend the head counts the week that comes", async () => {
  await open([late, waiting, { ...waiting, ticker: "SOO", expected_on: "2027-01-29" }]);
  expect(screen.getByText("Week of Mon 25 Jan 2027: 0 of 1 last calls read.")).toBeTruthy();
});

test("a week without an estimated day is not counted", async () => {
  await open([waiting]);
  expect(document.body.textContent).not.toMatch(/last calls read/);
});

test("the index names the quarter and the two days of a reaction where they differ", async () => {
  const [, older] = warned.past_reactions;
  await open([{ ...warned, past_reactions: older ? [older] : [] }]);
  const index = screen.getByRole("navigation", { name: "Companies at a glance" });
  expect(index.textContent).toContain("Reaction +3.10%, 2 days, 2026Q2");
});

test("the label says what all the reactions have in common", async () => {
  const [first] = warned.past_reactions as [ComingCall["past_reactions"][number]];
  const older = { ...first, fiscal_quarter: "2026Q2" };
  const nil = { reaction_vs_peers: null };
  await open([
    { ...warned, past_reactions: [first, older] },
    {
      ...waiting,
      past_reactions: [
        { ...first, ...nil },
        { ...older, ...nil },
      ],
    },
  ]);
  const own = "Reactions over 1 day, own and against peers";
  expect(part("Kestrel Air Taxi", new RegExp(`^${own}$`))).toBe(
    "-6.25% against peers -4.10% 2026Q3 -6.25% against peers -4.10% 2026Q2 ",
  );
  const without = /^Reactions over 1 day, against peers not known$/;
  expect(part("Orbital Freight", without)).not.toMatch(/peers|–/);
});

test("an outlook that nobody compared waits for the call, as long as that is not read", async () => {
  const given = { ...outlook, outlook: "not_known" as const };
  const words = "Raised or lowered: not settled yet, the call is not read.";
  await open([
    { ...warned, last_call: lastCall({ release: given }) },
    { ...waiting, last_call: lastCall({ ...unread("not_asked_yet"), release: given }) },
  ]);
  expand("Kestrel Air Taxi");
  expect(card("Kestrel Air Taxi").textContent).not.toContain(words);
  expand("Orbital Freight");
  expect(card("Orbital Freight").textContent).toContain(words);
});

test("an outlook without total revenue or EPS is said to be there", async () => {
  const release = {
    ...nothingReleased,
    read_at: "2026-10-29T09:00:00Z",
    outlook: "not_known" as const,
    gives_outlook: true,
  };
  await open([{ ...warned, last_call: lastCall({ ...unread("not_asked_yet"), release }) }]);
  const words = "The release gives an outlook, but no total revenue or EPS was found in it.";
  expect(part("Kestrel Air Taxi", /Guided/)).toContain(words);
  expect(missing()).not.toContain("Outlook");
  expand("Kestrel Air Taxi");
  expect(document.querySelector(".coming-lines")?.textContent).toContain(words);
});

test("an unread Company has a shorter card, still with its estimate and that there is no score", async () => {
  await open([warned, waiting]);
  expect(part("Orbital Freight", /When/)).toBe("Estimated for Tue 2 Feb 2027");
  expect(card("Orbital Freight").className).toContain("coming-short");
  expect(card("Kestrel Air Taxi").className).not.toContain("coming-short");
});
