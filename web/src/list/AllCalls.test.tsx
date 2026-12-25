import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../App";
import type { LatestCalls } from "../api/api";
import { listedCall, listing, milestoneDelay, unread } from "../testing/invented";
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
    reaction_vs_peers: -4.256,
  },
});
const quiet = listedCall({
  ticker: "QUIET",
  name: "Quiet Orbit",
  industry: "space",
  announced_at: "2027-01-26T01:00:00Z", // still the 25th in New York
  published: { reported_earlier: false, deadline: "2027-01-26T16:00:00-05:00" },
});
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
const companies = () => rows().map((row) => within(row).getByRole("link").textContent);
const cells = (row: HTMLElement | undefined) =>
  [...(row?.children ?? [])].map((cell) => cell.textContent);
const button = (name: string | RegExp) => within(list()).getByRole("button", { name });
const link = (name: string) => within(list()).getByRole("link", { name });

async function open(address = "/", changes: Partial<LatestCalls> = {}) {
  window.history.replaceState(null, "", address);
  stubApi((path, query) =>
    path === "/signals/calls"
      ? listing({
          group: query.get("group") === "watch" ? "watch" : "validation",
          industries: INDUSTRIES,
          calls: [flagged, waiting, quiet, older],
          ...changes,
        })
      : problem(404, "nothing here"),
  );
  render(<App />);
  await screen.findByRole("region", { name: "All calls" });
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
      "Flagged Flyer FLAG, eVTOL",
      "Tue 26 Jan 2027 2026Q4",
      "Milestone delay, new in this call Read, flagged",
      "8 h left",
      "-4.26%",
    ],
    [
      "–No score yet",
      "Waiting Wing WAIT, eVTOL",
      "Tue 26 Jan 2027 2026Q4",
      "Waits for its transcript Not read yet",
      "–Not known",
      "–Not known",
    ],
    [
      "0",
      "Quiet Orbit QUIET, Space",
      "Mon 25 Jan 2027 2026Q4",
      "No warning in this call Read",
      "Passed",
      "–Not known",
    ],
    [
      "–No score yet",
      "Old Rocket OLD, Space",
      "Unknown 2026Q4",
      "Older format To be read again",
      "–Not known",
      "–Not known",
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
  expect(window.location.search).toBe("?company=QUIET&industry=space");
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
  expect(link("Waiting Wing").getAttribute("href")).toBe("/?group=watch&company=WAIT&unread=1");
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

test("a Company the group does not have is named, and another one leads", async () => {
  await open("/?group=watch&company=ELSE");
  expect(list().textContent).toContain(
    "The Watch group has no call of ELSE, so another company leads.",
  );
  expect(link("Flagged Flyer").getAttribute("aria-current")).toBe("true");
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
  expect(text).toContain("fewer than 5 peers with prices");
  expect(text).toContain("buying and later selling USD 20,000");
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
  expect(list().textContent).not.toContain("ELSE");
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
  expect(link("Quiet Orbit").getAttribute("href")).toBe("/?company=QUIET");
  fireEvent.click(link("Quiet Orbit"));
  expect(window.location.search).toBe("?company=QUIET");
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
      { ...older, state: "read", signals: [known, known] },
    ],
  });
  expect(rows().map((row) => cells(row)[3])).toEqual([
    "Milestone delay, new in this call and 2 more new signals Read, flagged",
    "Milestone delay, new in this call and 1 more new signal Read",
    "Milestone delay, already known Read",
  ]);
});

test("the reaction has its sign", async () => {
  const reacted = [3.5, -3.5, 0].map((reaction_vs_peers, index) => ({
    ...quiet,
    ticker: `T${index}`,
    published: { ...quiet.published, reaction_vs_peers },
  }));
  await open("/", { calls: reacted });
  expect(rows().map((row) => cells(row)[5])).toEqual(["+3.50%", "-3.50%", "0.00%"]);
});

test("a year with more than four digits is not taken as a date", async () => {
  await open();
  const since = within(list()).getByLabelText<HTMLInputElement>("Announced on or after");
  expect(since.max).toBe("9999-12-31");
  fireEvent.change(since, { target: { value: "12027-01-26" } });
  expect(window.location.search).toBe("");
  expect(companies()).toHaveLength(4);
});
