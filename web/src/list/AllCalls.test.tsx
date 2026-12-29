import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../App";
import type { LatestCalls, ListedCall, Quarters } from "../api/api";
import {
  doubt,
  HOLD,
  listedCall,
  listing,
  milestoneDelay,
  readBefore,
  unread,
} from "../testing/invented";
import { problem, stubApi } from "../testing/stubApi";

const INDUSTRIES: LatestCalls["industries"] = [
  { industry: "evtol", companies: 3, unread: 1, unannounced: ["NIL"] },
  { industry: "space", companies: 2, unread: 1, unannounced: ["NADA"] },
];
const flagged = listedCall({
  ticker: "FLAG",
  name: "Flagged Flyer",
  caution_score: 2,
  flagged: true,
  signals: [milestoneDelay],
  published: {
    reported_earlier: false,
    deadline: "2027-01-28T16:00:00-05:00",
    reaction: -6.5,
    reaction_vs_peers: -4.256,
    peers_with_prices: 48,
    peers: 55,
    reaction_days: 2,
    trading_cost: { percent: 0.824, share_of_volume: 3.26 },
  },
});
const quiet = listedCall({
  ticker: "QUIET",
  name: "Quiet Orbit",
  industry: "space",
  announced_at: "2027-01-26T01:00:00Z", // still the 25th in New York
  published: { reported_earlier: false, deadline: "2027-01-26T16:00:00-05:00" },
});
const before = listedCall({
  ticker: "QUIET",
  name: "Quiet Orbit",
  industry: "space",
  fiscal_quarter: "2026Q3",
  announced_at: "2026-10-27T20:05:00Z",
  caution_score: 3,
  flagged: true,
  signals: [milestoneDelay],
  in_time: false,
  read_at: "2027-01-20T21:00:00Z",
  published: { reported_earlier: false, deadline: "2026-10-28T16:00:00-04:00" },
});
const first = {
  ...before,
  fiscal_quarter: "2026Q2",
  caution_score: 0,
  flagged: false,
  signals: [],
};
const waiting = listedCall({
  ...unread("waiting_for_transcript"),
  ticker: "WAIT",
  name: "Waiting Wing",
});
const older = listedCall({
  ...unread("older_format"),
  ticker: "OLD",
  name: "Old Rocket",
  industry: "space",
  announced_at: null,
});

const list = () => screen.getByRole("region", { name: "All calls" });
const rows = () => within(list()).queryAllByRole("row").slice(1);
const companies = () =>
  rows().map((row) =>
    within(row)
      .getByRole("link")
      .textContent?.replace(/, \d{4}Q\d$/, ""),
  );
const cells = (row: HTMLElement | undefined) =>
  [...(row?.children ?? [])].map((cell) => cell.textContent);
const button = (name: string | RegExp) => within(list()).getByRole("button", { name });
/** The CSV, or the row of a Company by its name and quarter. */
const link = (name: string, quarter = "2026Q4") =>
  within(list()).getByRole("link", { name: name.includes("CSV") ? name : `${name}, ${quarter}` });

async function open(address = "/", changes: Partial<LatestCalls> = {}) {
  window.history.replaceState(null, "", address);
  const asked = stubApi((path, query) => {
    if (path !== "/signals/calls") return problem(404, "nothing here");
    const quarters = query.get("quarters") as Quarters;
    const read = [flagged, quiet, before, first];
    const calls = {
      newest: [flagged, waiting, quiet, older],
      read,
      flagged: read.filter((call) => call.flagged),
    }[quarters];
    return listing({
      group: query.get("group") === "watch" ? "watch" : "validation",
      quarters,
      industries: INDUSTRIES,
      calls,
      ...(quarters === "newest" ? changes : {}),
    });
  });
  render(<App />);
  await screen.findByRole("region", { name: "All calls" });
  return asked;
}

const scrolled = vi.fn();
beforeEach(() => {
  vi.useFakeTimers({ now: new Date("2027-01-28T13:00:00Z"), toFake: ["Date"] });
  // jsdom has neither.
  Element.prototype.scrollIntoView = scrolled;
  vi.stubGlobal("matchMedia", () => ({ matches: false }));
});
afterEach(() => {
  vi.useRealTimers();
  scrolled.mockReset();
});

test("each Company has a row, in the order of the API", async () => {
  await open();
  expect(rows().map(cells)).toEqual([
    [
      "2",
      "Flagged Flyer, 2026Q4 FLAG, eVTOL",
      "Tue 26 Jan 2027 2026Q4",
      "Milestone delay, new in this call Flagged. In time, 8 h left",
      "8 h left",
      "-6.50% -4.26% vs 48 of 55 peers Over 2 days ",
    ],
    [
      "–No score yet",
      "Waiting Wing, 2026Q4 WAIT, eVTOL",
      "Tue 26 Jan 2027 2026Q4",
      "Waits for its transcript Asked once, on 27 January 2027; the source had none.",
      "–Not known",
      "–Not known ",
    ],
    [
      "0",
      "Quiet Orbit, 2026Q4 QUIET, Space",
      "Mon 25 Jan 2027 2026Q4",
      "No warning in this call In time, deadline passed",
      "Passed",
      "–Not known ",
    ],
    [
      "–No score yet",
      "Old Rocket, 2026Q4 OLD, Space",
      "Unknown 2026Q4",
      "Older format To be read again",
      "–Not known",
      "–Not known ",
    ],
  ]);
});

test("the row of the lead story is marked", async () => {
  await open("/?company=QUIET");
  expect(rows().map((row) => within(row).getByRole("link").getAttribute("aria-current"))).toEqual([
    null,
    null,
    "true",
    null,
  ]);
});

test("choosing a row makes it the lead, puts it in the address and moves to the story", async () => {
  await open("/?industry=space");
  const steps = window.history.length;
  fireEvent.click(link("Quiet Orbit"));

  const title = document.getElementById("lead-title");
  expect(title?.closest("section")?.textContent).toContain("Quiet Orbit");
  expect(window.location.search).toBe("?company=QUIET&quarter=2026Q4&industry=space");
  expect(window.history.length).toBe(steps + 1);
  expect(document.activeElement).toBe(title);
  expect(scrolled.mock.contexts).toEqual([title?.closest("section")]);
  expect(scrolled).toHaveBeenCalledWith({ behavior: "smooth" });

  // Again: the same story, no further step.
  link("Quiet Orbit").focus();
  fireEvent.click(link("Quiet Orbit"));
  expect(document.activeElement).toBe(title);
  expect(window.history.length).toBe(steps + 1);
});

test("with reduced motion the page jumps to the story", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: /reduced?-motion/.test(query) }));
  await open();
  fireEvent.click(link("Quiet Orbit"));
  expect(scrolled).toHaveBeenCalledWith({ behavior: "auto" });
});

test("a row is a real link, so that it can be opened in a tab of its own", async () => {
  await open("/?group=watch&unread=1");
  expect(link("Waiting Wing").getAttribute("href")).toBe(
    "/?group=watch&company=WAIT&quarter=2026Q4&unread=1",
  );
  const stays = (event: Event) => event.preventDefault(); // jsdom cannot follow a link
  window.addEventListener("click", stays);
  for (const key of ["metaKey", "ctrlKey", "shiftKey"]) {
    fireEvent.click(link("Waiting Wing"), { [key]: true });
    expect(window.location.search, key).toBe("?group=watch&unread=1");
  }
  window.removeEventListener("click", stays);
});

test("the industries say how many of their Companies are read and limit the list", async () => {
  await open();
  const industries = within(list()).getByRole("group", { name: "Industry" });
  for (const name of ["All 3 of 5 read", "eVTOL 2 of 3 read", "Space 1 of 2 read"]) {
    expect(within(industries).getByRole("button", { name })).toBeTruthy();
  }
  expect(within(industries).getAllByRole("button")).toHaveLength(3);
  // Said by a screen reader when it changes.
  expect(within(list()).getByText("4 of 4 calls shown").getAttribute("aria-live")).toBe("polite");

  fireEvent.click(button(/Space/));
  expect(companies()).toEqual(["Quiet Orbit", "Old Rocket"]);
  expect(button(/Space/).getAttribute("aria-pressed")).toBe("true");
  expect(list().textContent).toContain("2 of 4 calls shown");
  expect(list().textContent).toContain("No announcement is stored for NADA.");
  expect(window.location.search).toBe("?industry=space");
});

test("a date in New York and unread only limit the list, without steps in the history", async () => {
  await open();
  const steps = window.history.length;
  const since = within(list()).getByLabelText("Announced on or after");
  fireEvent.change(since, { target: { value: "2027-01-25" } });
  expect(companies()).toEqual(["Flagged Flyer", "Waiting Wing", "Quiet Orbit"]);
  fireEvent.change(since, { target: { value: "2027-01-26" } });
  expect(companies()).toEqual(["Flagged Flyer", "Waiting Wing"]);
  fireEvent.change(since, { target: { value: "" } });
  expect(companies()).toHaveLength(4);

  // One in an older format was read, so reading new calls would not help it.
  fireEvent.click(button("Not read yet"));
  expect(companies()).toEqual(["Waiting Wing"]);
  expect(window.location.search).toBe("?unread=1");
  expect(window.history.length).toBe(steps);
});

test("when nothing fits the page says so, keeps the lead story and can clear the filters", async () => {
  await open("/?company=QUIET&industry=space&since=2028-01-01&unread=1");
  expect(rows()).toEqual([]);
  expect(list().textContent).toContain("No call fits these filters.");
  expect(within(list()).queryByRole("link", { name: /CSV/ })).toBeNull();
  expect(document.getElementById("lead-title")?.closest("section")?.textContent).toContain(
    "Quiet Orbit",
  );

  fireEvent.click(button("Clear the filters"));
  expect(companies()).toHaveLength(4);
  expect(window.location.search).toBe("?company=QUIET");
  // The button is gone, so the focus needs a place.
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "All calls" }));
});

test("an industry the group does not have limits nothing", async () => {
  await open("/?industry=nuclear");
  expect(companies()).toHaveLength(4);
  expect(button(/^All/).getAttribute("aria-pressed")).toBe("true");
});

test("a Company the group does not have is named, and no other one leads", async () => {
  await open("/?group=watch&company=ELSE");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(
    "No Company ELSE in this list",
  );
  expect(document.querySelectorAll("main [aria-current]")).toHaveLength(0);
  const other = screen.getByRole("link", { name: "Look for ELSE in the Validation group" });
  expect(other.getAttribute("href")).toBe("/?company=ELSE");
  expect(rows()).toHaveLength(4);
});

test("a Company without an announcement is not called unknown", async () => {
  await open("/?company=NIL");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("No call of NIL yet");
  expect(document.querySelector(".no-story")?.textContent).toContain("no announcement of it");
});

test("another group starts without the Company and the industry of the last one", async () => {
  await open("/?company=QUIET&industry=space&unread=1");
  fireEvent.click(screen.getByRole("button", { name: "Watch group" }));
  expect(window.location.search).toBe("?group=watch&unread=1");
});

test("the position in the field follows the address", async () => {
  await open("/?position=20000");
  const position = screen.getByRole<HTMLInputElement>("spinbutton", { name: /Position/ });
  expect(position.value).toBe("20000");
  window.history.pushState(null, "", "/");
  fireEvent(window, new PopStateEvent("popstate"));
  expect(position.value).toBe("1000000");
});

test("the CSV holds the rows that are shown, for the position they are for", async () => {
  await open("/?group=watch&position=20000&industry=space");
  const download = link("Download this list as CSV");
  expect(download.getAttribute("download")).toBe("earnings-signals-watch.csv");
  const [type, ...content] = (download.getAttribute("href") ?? "").split(",");
  expect(type).toBe("data:text/csv;charset=utf-8");
  const lines = decodeURIComponent(content.join(",")).trimEnd().split("\n");
  expect(lines.map((line) => line.split(",")[0])).toEqual(["ticker", "QUIET", "OLD"]);
  expect(lines[1]).toContain(",20000,");
});

test("below the list stand what is missing and why", async () => {
  await open("/?position=20000", { unreadable: 1 });
  const text = list().textContent;
  expect(text).toContain("No announcement is stored for NIL, NADA.");
  expect(text).toContain("1 reading was made in an older format");
  expect(text).toContain("does not mean that it is without warnings");
  expect(text).toContain("the entry day is not over");
  expect(text).toContain("at least 5 of them have prices");
  expect(text).toContain("nobody could have acted on it");
  expect(text).toContain("buying and later selling USD 20,000");
});

test("held transcripts are named with their reason", async () => {
  await open("/", {
    held: [{ ticker: "OLD", announced_at: "2026-10-27T20:05:00Z", hold: HOLD }],
  });
  expect(list().textContent).toContain(
    "Held transcripts, which are never used: OLD 2026Q4 (the source sent another call's transcript, as it has few words before the questions).",
  );
});

test("several readings in an older format are counted, and none is not mentioned", async () => {
  await open("/", { unreadable: 3 });
  expect(list().textContent).toContain("3 readings were made in an older format");
});

test("without older readings and with every announcement stored nothing is said of them", async () => {
  await open("/", {
    industries: [{ industry: "evtol", companies: 2, unread: 0, unannounced: [] }],
  });
  expect(list().textContent).not.toContain("made in an older format");
  expect(list().textContent).not.toContain("No announcement is stored");
});

test("while another group loads, the old listing says nothing about its Companies", async () => {
  await open("/?group=watch");
  stubApi(() => new Promise(() => {}));
  window.history.pushState(null, "", "/?company=ELSE");
  fireEvent(window, new PopStateEvent("popstate"));
  expect(screen.getByRole("status").textContent).toBe("Loading the calls.");
  expect(document.body.textContent).not.toContain("ELSE");
  expect(link("Flagged Flyer").getAttribute("aria-current")).toBe("true");
});

test("flagged calls that arrive before their group’s list do not stand beside the old one", async () => {
  await open();
  let answered = false;
  stubApi((path, query) => {
    // What the old page still asks for is no list of calls.
    if (path !== "/signals/calls") return problem(404, "nothing here");
    if (query.get("quarters") === "newest") return new Promise(() => {});
    answered = true;
    return listing({
      group: "watch",
      quarters: "flagged",
      calls: [{ ...before, name: "Watched" }],
    });
  });
  fireEvent.click(screen.getByRole("button", { name: "Watch group" }));
  const strip = screen.getByRole("region", { name: "Newest flagged calls" });
  expect(await within(strip).findByText("Loading the flagged calls.")).toBeTruthy();
  expect(answered).toBe(true);
  expect(strip.textContent).not.toContain("Watched");
});

/** The page with the Validation group's list while the Watch group is on its way. */
async function openWhileWatchLoads() {
  await open();
  stubApi(() => new Promise(() => {}));
  fireEvent.click(screen.getByRole("button", { name: "Watch group" }));
  expect(window.location.search).toBe("?group=watch");
}

test("while another group loads, what is chosen from the old list is of its group", async () => {
  await openWhileWatchLoads();
  expect(link("Quiet Orbit").getAttribute("href")).toBe("/?company=QUIET&quarter=2026Q4");
  fireEvent.click(link("Quiet Orbit"));
  expect(window.location.search).toBe("?company=QUIET&quarter=2026Q4");
  expect(link("Quiet Orbit").getAttribute("aria-current")).toBe("true");
});

test("while another group loads, an industry of the old list is of its group", async () => {
  await openWhileWatchLoads();
  fireEvent.click(button(/Space/));
  expect(window.location.search).toBe("?industry=space");
});

test("while another group loads, the file has the name of the group it holds", async () => {
  await openWhileWatchLoads();
  expect(link("Download this list as CSV").getAttribute("download")).toBe(
    "earnings-signals-validation.csv",
  );
});

test("a row says how many more new signals the call has", async () => {
  const known = { ...milestoneDelay, new_in_call: false };
  const tone = { ...milestoneDelay, kind: "cautious_tone" as const };
  await open("/", {
    calls: [
      { ...flagged, signals: [milestoneDelay, tone, milestoneDelay, known] },
      { ...quiet, signals: [milestoneDelay, tone] },
      { ...older, ...readBefore, in_time: null, state: "read", signals: [known, known] },
    ],
  });
  expect(rows().map((row) => cells(row)[3])).toEqual([
    "Milestone delay, new in this call and 2 more new signals Flagged. In time, 8 h left",
    "Milestone delay, new in this call and 1 more new signal In time, deadline passed",
    "Milestone delay, already known Not known whether in time",
  ]);
});

test("a row says that its reading is outdated", async () => {
  const record = { ...readBefore.record, standing: "other_instructions" as const };
  await open("/", { calls: [{ ...quiet, record }] });
  expect(rows().map((row) => cells(row)[3])).toEqual([
    "No warning in this call Outdated reading. In time, deadline passed",
  ]);
});

test("a doubted transcript is said beside the score, in the list and among the flagged calls", async () => {
  const calls = [
    { ...flagged, doubt },
    { ...waiting, doubt },
    { ...quiet, doubt },
  ];
  stubApi((path, query) =>
    path === "/signals/calls"
      ? listing({ quarters: query.get("quarters") as Quarters, calls })
      : problem(404, "nothing here"),
  );
  render(<App />);
  const strip = await screen.findByRole("region", { name: "Newest flagged calls" });
  expect(within(strip).getAllByRole("listitem")[0]?.textContent).toContain("Transcript in doubt");
  // The unread call between them has no score to doubt.
  expect(rows().map((row) => cells(row)[3]?.includes("Transcript in doubt"))).toEqual([
    true,
    false,
    true,
  ]);
});

test("the reaction has its sign", async () => {
  const reacted = [3.5, -3.5, 0].map((reaction, index) => ({
    ...quiet,
    ticker: `T${index}`,
    published: { ...quiet.published, reaction, reaction_days: 1 },
  }));
  await open("/", { calls: reacted });
  expect(rows().map((row) => cells(row)[5])).toEqual(["+3.50% ", "-3.50% ", "0.00% "]);
});

test("a year with more than four digits is not taken as a date", async () => {
  await open();
  const since = within(list()).getByLabelText<HTMLInputElement>("Announced on or after");
  expect(since.max).toBe("9999-12-31");
  fireEvent.change(since, { target: { value: "12027-01-26" } });
  expect(window.location.search).toBe("");
  expect(companies()).toHaveLength(4);
});

const quartersShown = () => rows().map((row) => cells(row)[2]?.slice(-6));
const lead = () => document.getElementById("lead-title")?.closest("section")?.textContent ?? "";

test("the list can hold every read quarter or the flagged ones, and says so in the address", async () => {
  const asked = await open();
  expect(asked.some((address) => address.includes("quarters=read"))).toBe(false);
  const steps = window.history.length;
  fireEvent.click(button("Every read quarter"));
  await vi.waitFor(() => expect(companies()).toHaveLength(4));
  expect(window.location.search).toBe("?quarters=read");
  expect(companies()).toEqual(["Flagged Flyer", "Quiet Orbit", "Quiet Orbit", "Quiet Orbit"]);
  expect(quartersShown()).toEqual(["2026Q4", "2026Q4", "2026Q3", "2026Q2"]);
  // Three rows of one Company, told apart by their links alone.
  expect(link("Quiet Orbit", "2026Q3").getAttribute("href")).toContain("quarter=2026Q3");
  // The counts are about the newest calls, so they would not fit this list.
  const industries = within(list()).getByRole("group", { name: "Industry" });
  const names = within(industries)
    .getAllByRole("button")
    .map((one) => one.textContent?.trim());
  expect(names).toEqual(["All", "eVTOL", "Space"]);
  expect(cells(rows()[2])[3]).toBe(
    "Milestone delay, new in this call Flagged. Backtest, 84 days late",
  );
  // Neither list holds unread calls.
  expect(within(list()).queryByRole("button", { name: "Not read yet" })).toBeNull();

  fireEvent.click(button("Flagged only"));
  await vi.waitFor(() => expect(companies()).toEqual(["Flagged Flyer", "Quiet Orbit"]));
  expect(button("Flagged only").getAttribute("aria-pressed")).toBe("true");
  expect(window.history.length).toBe(steps);
});

test("the CSV holds the chosen list and its name says which", async () => {
  await open("/?quarters=flagged&sort=score&order=rising");
  await vi.waitFor(() => expect(rows()).toHaveLength(2));
  const download = link("Download this list as CSV");
  expect(download.getAttribute("download")).toBe("earnings-signals-validation-flagged.csv");
  const text = decodeURIComponent(
    download.getAttribute("href")?.split(",").slice(1).join(",") ?? "",
  );
  const lines = text.trimEnd().split("\n");
  expect(lines.map((line) => line.split(",").slice(0, 4))).toEqual([
    ["ticker", "name", "industry", "fiscal_quarter"],
    ["FLAG", "Flagged Flyer", "evtol", "2026Q4"],
    ["QUIET", "Quiet Orbit", "space", "2026Q3"],
  ]);
});

test("a filter for unread calls does not empty a list that holds read ones", async () => {
  await open("/?quarters=read&unread=1");
  await vi.waitFor(() => expect(rows()).toHaveLength(4));
});

test("a list without a call says what it would hold", async () => {
  window.history.replaceState(null, "", "/?quarters=flagged");
  stubApi((path, query) =>
    path === "/signals/calls"
      ? query.get("quarters") === "flagged"
        ? listing({ quarters: "flagged", calls: [] })
        : listing()
      : problem(404, "nothing here"),
  );
  render(<App />);
  expect(await screen.findByText("No read call is flagged here, in any quarter.")).toBeTruthy();
  expect(
    screen.getByText("No read call of the Validation group is flagged, in any quarter."),
  ).toBeTruthy();
});

test("a list that cannot be loaded says why, and the choice stays", async () => {
  window.history.replaceState(null, "", "/?quarters=read");
  stubApi((path, query) =>
    path !== "/signals/calls" || query.get("quarters") === "read"
      ? problem(503, "no data")
      : listing({ quarters: query.get("quarters") as Quarters }),
  );
  render(<App />);
  expect(
    (await within(await screen.findByRole("region", { name: "All calls" })).findByRole("alert"))
      .textContent,
  ).toBe("No data.");
  fireEvent.click(button("Newest quarter"));
  expect(rows()).toHaveLength(1);
});

test("the newest flagged calls of any quarter stand under the headline and open their quarter", async () => {
  await open();
  const strip = await screen.findByRole("region", { name: "Newest flagged calls" });
  const items = within(strip).getAllByRole("listitem");
  expect(items.map((item) => item.textContent)).toEqual([
    "Caution score 2Flagged Flyer, 2026Q4FLAG 2026Q4, announced Tue 26 Jan 2027Milestone delayIn time, 8 h left",
    "Caution score 3Quiet Orbit, 2026Q3QUIET 2026Q3, announced Tue 27 Oct 2026Milestone delayBacktest, 84 days late",
  ]);
  expect(within(strip).queryByRole("button")).toBeNull();
  const [now, then] = within(strip).getAllByRole("link");
  expect(now?.getAttribute("aria-current")).toBe("true");
  expect(then?.getAttribute("href")).toBe("/?company=QUIET&quarter=2026Q3");

  fireEvent.click(then as HTMLElement);
  expect(window.location.search).toBe("?company=QUIET&quarter=2026Q3");
  expect(lead()).toContain("Space, 2026Q3");
  expect(lead()).toContain("An earlier quarter. Go to the newest one, 2026Q4");
  expect(document.activeElement).toBe(document.getElementById("lead-title"));
  // Its other quarters are not marked as the one above.
  fireEvent.click(link("Quiet Orbit"));
  expect(within(strip).getAllByRole("link")[1]?.getAttribute("aria-current")).toBeNull();
  fireEvent.click(within(strip).getAllByRole("link")[1] as HTMLElement);
  expect(link("Quiet Orbit").getAttribute("aria-current")).toBeNull();
});

test("an older flagged call says what its next quarter scored, a newest one nothing", async () => {
  const older = { ...flagged, ticker: "OLD", next_score: 0, next_flagged: false };
  const twice = { ...flagged, ticker: "TWO", next_score: 3, next_flagged: true };
  stubApi((path, query) =>
    path === "/signals/calls"
      ? listing({ quarters: query.get("quarters") as Quarters, calls: [flagged, older, twice] })
      : problem(404, "nothing here"),
  );
  render(<App />);
  const strip = await screen.findByRole("region", { name: "Newest flagged calls" });
  const items = within(strip).getAllByRole("listitem");
  expect(items.map((item) => item.textContent?.match(/Next quarter: \d(, flagged)?/)?.[0])).toEqual(
    [undefined, "Next quarter: 0", "Next quarter: 3, flagged"],
  );
});

test("more than five flagged calls are five and a way to all of them, whatever is filtered", async () => {
  window.history.replaceState(
    null,
    "",
    "/?industry=evtol&since=2028-01-01&unread=1&search=x&sort=cost",
  );
  const many = Array.from({ length: 7 }, (_, i) => ({ ...flagged, ticker: `F${i}` }));
  stubApi((path, query) =>
    path === "/signals/calls"
      ? listing({ quarters: query.get("quarters") as Quarters, calls: many })
      : problem(404, "nothing here"),
  );
  render(<App />);
  const strip = await screen.findByRole("region", { name: "Newest flagged calls" });
  await vi.waitFor(() => expect(within(strip).getAllByRole("listitem")).toHaveLength(5));
  // The page moves once the new list is there, or it could end at the wrong place.
  let rowsThen = 0;
  scrolled.mockImplementation(() => {
    rowsThen = rows().length;
  });
  fireEvent.click(within(strip).getByRole("button", { name: "All 7 flagged calls" }));
  expect(rowsThen).toBe(7);
  expect(window.location.search).toBe("?quarters=flagged&sort=cost");
  expect(rows()).toHaveLength(7);
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "All calls" }));
});

test("an address that names a quarter opens exactly that call", async () => {
  const asked = await open("/?company=QUIET&quarter=2026Q2");
  await vi.waitFor(() => expect(lead()).toContain("Space, 2026Q2"));
  expect(asked.filter((address) => address.includes("quarters=read"))).toHaveLength(1);
});

test("an address from before quarters shows the Company's newest call", async () => {
  const asked = await open("/?company=QUIET");
  expect(lead()).toContain("Space, 2026Q4");
  expect(asked.some((address) => address.includes("quarters=read"))).toBe(false);
});

test("a quarter that is not read is named, and no other call leads", async () => {
  await open("/?company=QUIET&quarter=2020Q1");
  const title = await screen.findByText("No read call of QUIET for 2020Q1");
  expect(title.tagName).toBe("H1");
  const newest = screen.getByRole("link", { name: "Go to the newest call of QUIET" });
  expect(newest.getAttribute("href")).toBe("/?company=QUIET");
});

test("the search finds a ticker or a part of a name, and stands in the address", async () => {
  await open();
  const search = within(list()).getByRole("searchbox", { name: "Ticker or name" });
  fireEvent.change(search, { target: { value: "wAiT" } });
  expect(companies()).toEqual(["Waiting Wing"]);
  expect(window.location.search).toBe("?search=wAiT");
  fireEvent.change(search, { target: { value: "et orb" } });
  expect(companies()).toEqual(["Quiet Orbit"]);
  fireEvent.change(search, { target: { value: "nobody" } });
  fireEvent.click(button("Clear the filters"));
  expect(companies()).toHaveLength(4);
  expect(window.location.search).toBe("");
});

const valued = (ticker: string, changes: Partial<ListedCall>): ListedCall => ({
  ...quiet,
  ticker,
  name: ticker,
  ...changes,
});
const reaction = (
  own: number | null,
  peers: number | null,
  group: number | null,
  cost?: number,
) => ({
  reported_earlier: false,
  reaction: own,
  reaction_vs_peers: peers,
  reaction_vs_watch_group: group,
  trading_cost: cost === undefined ? null : { percent: cost, share_of_volume: 1 },
});
const SORTED: ListedCall[] = [
  valued("NONE", {
    ...unread("ready_to_read"),
    announced_at: null,
    published: reaction(null, null, null),
  }),
  valued("LOW", {
    caution_score: 0,
    announced_at: "2027-01-01T21:00:00Z",
    published: reaction(-5, null, 2, 0.1),
  }),
  valued("HIGH", {
    caution_score: 3,
    announced_at: "2027-01-03T21:00:00Z",
    published: reaction(0, -1, null, 0.9),
  }),
  valued("MID", {
    caution_score: 1,
    announced_at: "2027-01-02T21:00:00Z",
    published: reaction(-1, 1, null, 0.5),
  }),
];

test.each([
  ["announced", ["HIGH", "MID", "LOW"]],
  ["score", ["HIGH", "MID", "LOW"]],
  ["reaction", ["HIGH", "MID", "LOW"]],
  ["cost", ["HIGH", "MID", "LOW"]],
])("sorted by %s, a call without a value comes last in both directions", async (sort, falling) => {
  await open("/", { calls: SORTED });
  fireEvent.change(within(list()).getByRole("combobox", { name: "Sort by" }), {
    target: { value: sort },
  });
  expect(companies()).toEqual([...falling, "NONE"]);
  fireEvent.click(button(/^Order: /));
  expect(companies()).toEqual([...falling.toReversed(), "NONE"]);
  expect(window.location.search).toBe(
    sort === "announced" ? "?order=rising" : `?sort=${sort}&order=rising`,
  );
});

test("comparisons with peers come first, then those with the Watch Group, both ways", async () => {
  const calls = [...SORTED, valued("LOWER", { published: reaction(1, null, -9) })];
  await open("/?group=watch&sort=comparison", { calls });
  expect(companies()).toEqual(["MID", "HIGH", "LOW", "LOWER", "NONE"]);
  fireEvent.click(button(/^Order: /));
  expect(companies()).toEqual(["HIGH", "MID", "LOWER", "LOW", "NONE"]);
  expect(list().textContent).toContain("those against peers come first");
});

test("sorted by cost each row says its cost, and a missing one is not 0", async () => {
  await open("/?sort=cost", { calls: SORTED });
  expect(rows().map((row) => cells(row)[5]?.split(" Cost ")[1])).toEqual([
    "0.90%",
    "0.50%",
    "0.10%",
    "not known",
  ]);
});

test("the comparison of a row always has the name of what it compares with", async () => {
  await open("/?group=watch", { calls: SORTED });
  expect(rows().map((row) => cells(row)[5]?.trim())).toEqual([
    "0.00% -1.00% vs peers",
    "-1.00% +1.00% vs peers",
    "-5.00% +2.00% vs Watch group",
    "–Not known",
  ]);
});

test("a row says when the previous quarter was flagged", async () => {
  await open("/", { calls: [{ ...quiet, previous_flagged: true }, older] });
  expect(rows().map((row) => row.textContent?.includes("Previous quarter flagged"))).toEqual([
    true,
    false,
  ]);
});

test("a quarter that has to be loaded gets the focus once its story is there", async () => {
  window.history.replaceState(null, "", "/?company=QUIET");
  let release = () => {};
  const details = {
    ...first,
    had_previous_call: true,
    had_release: true,
    release_guidance: "none",
    earlier_outlook_asked: true,
  };
  stubApi(async (path, query) => {
    if (path === "/signals/calls/QUIET") return [details];
    if (path !== "/signals/calls") return problem(404, "nothing here");
    const quarters = query.get("quarters") as Quarters;
    if (quarters !== "read")
      return listing({ quarters, calls: quarters === "newest" ? [quiet] : [] });
    await new Promise<void>((resolve) => {
      release = resolve;
    });
    return listing({ quarters, calls: [quiet, first] });
  });
  render(<App />);
  fireEvent.click(await screen.findByText("Make 2026Q2 the lead story"));
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Loading QUIET, 2026Q2");
  expect(scrolled).not.toHaveBeenCalled();
  await vi.waitFor(() => release());
  await vi.waitFor(() => expect(lead()).toContain("Space, 2026Q2"));
  expect(document.activeElement).toBe(document.getElementById("lead-title"));
  expect(scrolled).toHaveBeenCalledTimes(1);
});
