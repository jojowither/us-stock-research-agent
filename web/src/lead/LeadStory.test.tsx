import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { CallSignal, CompanyCall, ListedCall, PublishedNumbers } from "../api/api";
import {
  listedCall,
  listing,
  milestoneDelay,
  nothingPublished,
  nothingReleased,
  readBefore,
  unread,
} from "../testing/invented";
import { problem, stubApi } from "../testing/stubApi";
import { LeadStory } from "./LeadStory";
import "../styles/tokens.css";
import "../styles/base.css";

const never = () => new Promise(() => {});

const cut: CallSignal = {
  kind: "guidance_cut",
  new_in_call: true,
  explanation: "The revenue outlook for the year comes down.",
  evidence: [{ source: "call", quote: "We now expect revenue of 40 million." }],
  lowered: "cash_flow",
  earlier_outlook: { source: "previous_call", quote: "We expect revenue of 60 million." },
};
const knownFunding: CallSignal = {
  kind: "funding_pressure",
  new_in_call: false,
  explanation: "The cash lasts for three quarters.",
  evidence: [{ source: "release", quote: "Cash lasts into the third quarter." }],
};

const published: PublishedNumbers = {
  eps: { reported: "-0.12", estimated: "-0.10" },
  reaction_from: "2027-01-26",
  entry_day: "2027-01-27",
  deadline: "2027-01-27T16:00:00-05:00",
  reaction: -6.254,
  reaction_vs_peers: 1.5,
  reported_earlier: false,
  trading_cost: { percent: 0.824, share_of_volume: 3.26 },
};

function companyCall(changes: Partial<CompanyCall> = {}): CompanyCall {
  return {
    ticker: "KAT",
    name: "Kestrel Air Taxi",
    industry: "evtol",
    group: "validation",
    fiscal_quarter: "2026Q4",
    announced_at: "2027-01-26T21:05:00Z",
    caution_score: 0,
    flagged: false,
    signals: [],
    had_previous_call: true,
    had_release: true,
    release_guidance: "maintained",
    earlier_outlook_asked: true,
    ...readBefore,
    published: nothingPublished,
    release: nothingReleased,
    ...changes,
  };
}

const slice = { height: 0.5, long_speech: false, new_warning: false };
const shapeWith = (...marked: number[]) => ({
  slices: Array.from({ length: 72 }, (_, i) => ({ ...slice, new_warning: marked.includes(i) })),
});

interface Answers {
  details?: unknown;
  shape?: unknown;
}

function show(
  call: ListedCall,
  { details = [companyCall()], shape = shapeWith() }: Answers = {},
): string[] {
  const asked = stubApi((path) => (path.endsWith("/shape") ? shape : details));
  render(<LeadStory call={call} listing={listing({ calls: [call] })} positionUsd={250_000} />);
  return asked;
}

const text = () => document.body.textContent ?? "";
const picture = () => screen.getByRole("img");
/** The value of a published number by its label, in the story itself. */
const number = (label: string, within_: ParentNode = document) =>
  [...within_.querySelectorAll("dl > div")].find(
    (cell) => cell.querySelector("dt")?.textContent === label,
  )?.lastElementChild?.textContent;

afterEach(() => vi.useRealTimers());

test("the story names the Company, its headline is the only h1, and the explanation follows", async () => {
  const asked = show(
    listedCall({ caution_score: 5, flagged: true, signals: [knownFunding, milestoneDelay] }),
  );
  await screen.findByText(/Read with/);
  const headings = screen.getAllByRole("heading", { level: 1 });
  expect(headings.map((h) => h.textContent)).toEqual(["Milestone delay, new in this call"]);
  expect(headings[0]?.nextElementSibling?.textContent).toBe(milestoneDelay.explanation);
  expect(text()).toContain("Kestrel Air Taxi (KAT)");
  expect(text()).toContain("eVTOL, 2026Q4");
  expect(text()).toContain("5Caution score.Flagged: it is 2 or more.");
  expect(asked.toSorted()).toEqual([
    "/signals/calls/KAT/2026Q4/shape",
    "/signals/calls/KAT?position_usd=250000",
  ]);
});

test("the Watch Group's notice stands above the story, and only there", () => {
  show(listedCall({ group: "watch" }));
  const notice = screen.getByRole("note");
  expect(notice.textContent).toContain("Signals for the watch group are not validated.");
  const title = screen.getByRole("heading", { level: 1 });
  expect(notice.compareDocumentPosition(title)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
});

test("the Validation Group has no such notice", () => {
  show(listedCall());
  expect(screen.queryByRole("note")).toBeNull();
});

test("every signal has its kind, whether it is new, its explanation and its quotes", () => {
  show(listedCall({ caution_score: 2, flagged: true, signals: [knownFunding, milestoneDelay] }));
  const [first, second] = screen.getAllByRole("article");
  expect(first?.textContent).toContain("Milestone delayNew in the call");
  // It stands under the headline already.
  expect(first?.textContent).not.toContain(milestoneDelay.explanation);
  expect(first?.querySelector("blockquote")?.textContent).toBe(
    "“We now expect the first flight in the fourth quarter.”",
  );
  expect(first?.textContent).toContain("This call, word for word");
  expect(second?.textContent).toContain("Funding pressureAlready known, not counted");
  expect(second?.textContent).toContain(knownFunding.explanation);
  expect(second?.textContent).toContain("Earnings release, word for word");
});

test("a guidance cut shows what was lowered, and the outlook before beside the new one", () => {
  show(listedCall({ caution_score: 3, flagged: true, signals: [cut] }));
  const signal = screen.getByRole("article");
  expect(signal.textContent).toContain("Lowered: cash flow");
  const quotes = [...signal.querySelectorAll("figure")].map((figure) => figure.textContent);
  expect(quotes).toEqual([
    "Earlier outlook. Previous call, word for word“We expect revenue of 60 million.”",
    "New outlook. This call, word for word“We now expect revenue of 40 million.”",
  ]);
});

test.each([
  ["Earlier outlook not found.", true],
  ["This reading was made before the earlier outlook was asked for.", false],
])("a new guidance cut without the outlook before says %j", async (words, asked) => {
  const signals = [{ ...cut, earlier_outlook: null }];
  show(listedCall({ caution_score: 3, flagged: true, signals }), {
    details: [companyCall({ signals, earlier_outlook_asked: asked })],
  });
  expect(await screen.findByText(words)).toBeTruthy();
  expect(screen.getByRole("article").textContent).toContain("We now expect revenue of 40 million.");
});

test("a guidance cut that was known already does not miss its earlier outlook", async () => {
  const signals = [{ ...cut, new_in_call: false, earlier_outlook: null }];
  show(listedCall({ signals }), { details: [companyCall({ signals })] });
  await screen.findByText(/Read with/);
  expect(text()).not.toMatch(/earlier outlook/i);
});

test("a quote is cut at a word when it is longer than a sentence or two", () => {
  const quote = "word ".repeat(100).trim();
  const evidence = [{ source: "call" as const, quote }];
  show(listedCall({ signals: [{ ...milestoneDelay, evidence }] }));
  const shown = document.querySelector("blockquote")?.textContent ?? "";
  expect(shown).toMatch(/^“word( word)+ … \(shortened\)”$/);
  expect(shown.length).toBeLessThanOrEqual(322);
  expect(shown.length).toBeGreaterThan(310);
  // Set smaller than a quote of a sentence or two.
  expect(document.querySelectorAll("blockquote.long")).toHaveLength(1);
});

test.each([
  [true, true, "Read with the earnings release and the previous call."],
  [false, true, "Read without the previous call, so “new in the call” is less certain."],
  [true, false, "Read without the earnings release, so “new in the call” is less certain."],
  [
    false,
    false,
    "Read without the previous call or the earnings release, so “new in the call” is less certain.",
  ],
])("with a previous call: %s, with a release: %s", async (previous, release, words) => {
  show(listedCall(), {
    details: [companyCall({ had_previous_call: previous, had_release: release })],
  });
  expect(await screen.findByText(words)).toBeTruthy();
  expect(number("Outlook in the release")).toBe(release ? "maintained" : "not known");
});

test("a read call without signals says so plainly", () => {
  show(listedCall());
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("No warning in this call");
  expect(text()).toContain("No warning was found in this call");
  expect(text()).toContain("0Caution score.Not flagged: it is below 2.");
  expect(screen.queryByRole("article")).toBeNull();
});

test("an unread call says what it waits for, has no score and keeps its numbers", async () => {
  const call = listedCall({ ...unread("ready_to_read"), previous_score: 1, published });
  show(call, { details: [companyCall({ fiscal_quarter: "2026Q3" })] });
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Ready to read");
  expect(text()).toContain("Its transcript is stored. uv run signals-update reads it.");
  expect(text()).toContain("–No score yet");
  expect(text()).not.toContain("Caution score.");
  expect(number("Previous score")).toBe("1");
  expect(number("Earnings per share")).toBe("-0.12below the estimate of -0.10");
  expect(number("Outlook in the release")).toBeUndefined();
  expect(await screen.findByText("Nothing is marked, because the call is not read.")).toBeTruthy();
  expect(screen.getByRole("region").textContent).not.toMatch(/Read with/);
});

test("the published numbers are in words", async () => {
  vi.useFakeTimers({ now: new Date("2027-01-27T13:00:00Z"), toFake: ["Date"] });
  // Already the next day in UTC.
  show(listedCall({ published, announced_at: "2027-01-27T01:05:00Z" }));
  await screen.findByText("maintained");
  expect(number("Announced")).toBe("Tue 26 Jan 2027");
  expect(number("Deadline to be read in time")).toBe(
    "8 h leftThu 28 Jan 2027, 05:00 in TaiwanWed 27 Jan 2027, 16:00 US Eastern",
  );
  expect(number("Entry day")).toBe("Wed 27 Jan 2027at the close");
  expect(number("Previous score")).toBe("not known");
  expect(number("Share’s reaction")).toBe(
    "-6.25%+1.50% against its peersFrom the close of Tue 26 Jan 2027 to the close of Wed 27 Jan 2027",
  );
  expect(number("Trading cost")).toBe(
    "0.82%for USD 250,000, which is 3.3% of the median daily volume",
  );
});

test("what is not known is said in words", () => {
  show(listedCall({ announced_at: null }), { details: never() });
  for (const label of [
    "Announced",
    "Deadline to be read in time",
    "Entry day",
    "Previous score",
    "Earnings per share",
    "Share’s reaction",
    "Trading cost",
  ]) {
    expect([label, number(label)]).toEqual([label, "not known"]);
  }
  expect(number("Outlook in the release")).toBe("loading");
});

test.each<[string, Partial<PublishedNumbers>, string, string]>([
  [
    "as estimated",
    { eps: { reported: "0.10", estimated: "0.1" } },
    "Earnings per share",
    "0.10as estimated",
  ],
  [
    "above",
    { eps: { reported: "0.2", estimated: "0.1" } },
    "Earnings per share",
    "0.2above the estimate of 0.1",
  ],
  [
    "no close yet",
    { reaction: null },
    "Share’s reaction",
    "not known until the entry day’s close is stored",
  ],
  [
    "too few peers and reported earlier",
    { reaction: 2, reaction_vs_peers: null, reported_earlier: true },
    "Share’s reaction",
    "+2.00%not known against its peers, fewer than 5 peers with pricesFrom the close of Tue 26 Jan 2027 to the close of Wed 27 Jan 2027The results were reported on an earlier day than the SEC accepted the release, so this may miss the first move.",
  ],
])("a number: %s", (_, changes, label, words) => {
  show(listedCall({ published: { ...published, ...changes } }));
  expect(number(label)).toBe(words);
});

test.each([
  ["winter", "2027-01-27T16:00:00-05:00", "2027-01-27T20:58:30Z"],
  ["summer", "2026-07-28T16:00:00-04:00", "2026-07-28T19:58:30Z"],
])("the deadline passes while the page is open, in %s", (_, deadline, now) => {
  vi.useFakeTimers({ now: new Date(now) });
  show(listedCall({ published: { ...published, deadline } }));
  const left = () => number("Deadline to be read in time");
  expect(left()).toMatch(/^1 min left/);
  act(() => vi.advanceTimersByTime(30_000));
  act(() => vi.advanceTimersByTime(60_000));
  expect(left()).toMatch(/^Passed/);
});

test("the waveform says in words how many slices are marked and where", async () => {
  show(listedCall({ signals: [milestoneDelay] }), { shape: shapeWith(18, 19, 36, 71) });
  const words =
    "4 of 72 slices are marked with a new warning, about 26%, 51% and 99% of the way through.";
  expect(await screen.findByText(words)).toBeTruthy();
  expect(picture().getAttribute("aria-label")).toBe("The call from start to end, in 72 slices");
  expect(picture().children).toHaveLength(72);
  expect(picture().querySelectorAll(".marked")).toHaveLength(4);
  expect(text()).toContain("Drawn from the transcript, not from sound.");
});

test("one marked slice is written in the singular", async () => {
  show(listedCall({ signals: [milestoneDelay] }), { shape: shapeWith(0) });
  expect(
    await screen.findByText(
      "1 of 72 slices is marked with a new warning, about 1% of the way through.",
    ),
  ).toBeTruthy();
});

test.each([
  ["No new warning was found in this call, so nothing is marked.", [knownFunding]],
  ["Nothing is marked: no quote of a new warning was found in this call.", [milestoneDelay]],
])("without a mark the waveform says: %s", async (words, signals) => {
  show(listedCall({ signals }));
  expect(await screen.findByText(words)).toBeTruthy();
});

test("without a transcript there is a flat line and the sentence why", async () => {
  show(listedCall({ signals: [milestoneDelay] }), {
    shape: problem(404, "no transcript of KAT's 2026Q4 call is stored"),
  });
  expect(
    await screen.findByText("No transcript of KAT's 2026Q4 call is stored. So the line is flat."),
  ).toBeTruthy();
  expect(picture().getAttribute("aria-label")).toBe("A flat line");
  expect(picture().children).toHaveLength(72);
  expect(screen.getByRole("article")).toBeTruthy();
});

test("while the waveform and the details load, the whole story stands", () => {
  show(listedCall({ signals: [milestoneDelay] }), { shape: never(), details: never() });
  expect(text()).toContain("Loading the shape of the call.");
  expect(picture().children).toHaveLength(72);
  expect(screen.getByRole("article")).toBeTruthy();
  expect(text()).toContain("Loading what this call was read with.");
  expect(screen.getByRole("group").textContent).toContain("Earlier fiscal quartersLoading");
});

test("when the details fail the story stands and the page says why", async () => {
  show(listedCall({ signals: [milestoneDelay] }), {
    shape: problem(503, "the database cannot be reached"),
    details: problem(503, "start it with `docker compose up -d`"),
  });
  expect(await screen.findByText("Could not be loaded")).toBeTruthy();
  expect(await screen.findByText("The database cannot be reached.")).toBeTruthy();
  expect(screen.getByRole("article")).toBeTruthy();
  const story = screen.getByRole("region");
  expect(story.textContent).toContain(
    "What this call was read with could not be loaded. Start it with docker compose up -d.",
  );
  expect(story.querySelector("code")?.textContent).toBe("docker compose up -d");
  expect(number("Outlook in the release")).toBe("could not be loaded");
});

test("the earlier fiscal quarters are closed at first and hold everything about their call", async () => {
  const before = companyCall({
    fiscal_quarter: "2026Q3",
    announced_at: "2026-10-28T01:00:00Z",
    caution_score: 3,
    flagged: true,
    signals: [knownFunding, cut],
    had_previous_call: false,
    release_guidance: "none",
    published,
  });
  const first = companyCall({ fiscal_quarter: "2026Q2", announced_at: null });
  show(listedCall(), { details: [companyCall(), before, first] });
  const count = await screen.findByText("2 read");
  const [all, one] = [...document.querySelectorAll("details")];
  if (!all || !one) throw new Error("no earlier quarters");
  expect([...document.querySelectorAll("details")].every((d) => !d.open)).toBe(true);
  fireEvent.click(count);
  const titles = [...all.querySelectorAll("details details > summary")].map((s) => s.textContent);
  expect(titles).toEqual([
    "2026Q3Announced Tue 27 Oct 2026Caution score 3, flagged",
    "2026Q2Announced not knownCaution score 0",
  ]);
  expect(one.textContent).toContain("Read without the previous call,");
  expect(within(one).getByText("Lowered: cash flow")).toBeTruthy();
  expect(number("Outlook in the release", one)).toBe(
    "noneThe release gives no outlook, or only a first one for a new period.",
  );
  expect(
    within(one)
      .getAllByRole("heading", { level: 4 })
      .map((h) => h.textContent),
  ).toEqual(["Guidance cut", "Funding pressure"]);
  expect(one.textContent).toContain(cut.explanation);
  expect(number("Trading cost", one)).toContain("USD 250,000");
  expect(all.textContent).toContain("No warning was found in this call.");
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
});

test("a Company without an earlier read call says so", async () => {
  show(listedCall());
  expect(await screen.findByText("None read")).toBeTruthy();
});

test("the earlier quarters are closed again for another Company", async () => {
  const story = (ticker: string) => {
    const call = listedCall({ ticker });
    return <LeadStory call={call} listing={listing({ calls: [call] })} positionUsd={250_000} />;
  };
  stubApi((path) => (path.endsWith("/shape") ? shapeWith() : []));
  const { rerender } = render(story("KAT"));
  const quarters = () => screen.getByRole<HTMLDetailsElement>("group");
  quarters().open = true;
  rerender(story("KAT"));
  expect(quarters().open).toBe(true);
  rerender(story("NLN"));
  expect(quarters().open).toBe(false);
});

test("a previous score of 0 is a score", () => {
  show(listedCall({ previous_score: 0 }));
  expect(number("Previous score")).toBe("0");
});

test("only a guidance cut speaks of an earlier outlook", async () => {
  show(listedCall({ signals: [milestoneDelay] }));
  await screen.findByText(/^Read with/);
  expect(text()).not.toMatch(/earlier outlook/i);
});

test.each([
  ["Loading the earlier outlook.", never()],
  ["Whether there is an earlier outlook could not be loaded.", problem(503, "no data")],
])("a cut without the outlook before, and without the details: %s", async (words, details) => {
  show(listedCall({ signals: [{ ...cut, earlier_outlook: null }] }), { details });
  expect(await screen.findByText(words)).toBeTruthy();
});

test("a model's words are shown exactly, backticks too", () => {
  const explanation = "The `Falcon` unit slips.";
  show(listedCall({ signals: [{ ...milestoneDelay, explanation }] }));
  expect(screen.getByText(explanation)).toBeTruthy();
});

test("the same quote twice in one signal is shown twice", () => {
  const complaints = vi.spyOn(console, "error").mockImplementation(() => {});
  const evidence = [...milestoneDelay.evidence, ...milestoneDelay.evidence];
  show(listedCall({ signals: [{ ...milestoneDelay, evidence }] }));
  expect(document.querySelectorAll("blockquote")).toHaveLength(2);
  expect(complaints).not.toHaveBeenCalled();
  complaints.mockRestore();
});

test("the waveform of a reading in an older format says why nothing is marked", async () => {
  show(listedCall(unread("older_format")));
  expect(
    await screen.findByText("Nothing is marked, because the reading is stored in an older format."),
  ).toBeTruthy();
});

test("a slice shows its height, its shade and its mark", async () => {
  const slices = [
    { height: 0, long_speech: false, new_warning: false },
    { height: 1, long_speech: true, new_warning: false },
    { height: 0.5, long_speech: true, new_warning: true },
  ];
  show(listedCall({ signals: [milestoneDelay] }), { shape: { slices } });
  await screen.findByText(/^1 of 3 slices is marked/);
  const styles = [...picture().children].map((slot) => {
    const bar = slot.firstElementChild;
    if (!bar) throw new Error("a slice without a bar");
    const [frame, own] = [getComputedStyle(slot), getComputedStyle(bar)];
    return [own.height, own.backgroundColor, frame.backgroundColor];
  });
  expect(styles).toEqual([
    ["6%", "rgb(133, 138, 146)", "rgba(0, 0, 0, 0)"],
    ["100%", "rgb(44, 48, 54)", "rgba(0, 0, 0, 0)"],
    ["53%", "rgb(255, 255, 255)", "rgb(229, 57, 27)"],
  ]);
  const shades = [...document.querySelectorAll(".swatch")].map(
    (swatch) => getComputedStyle(swatch).backgroundColor,
  );
  expect(shades).toEqual(["rgb(44, 48, 54)", "rgb(133, 138, 146)", "rgb(229, 57, 27)"]);
});

test.each([
  [true, "rgb(255, 92, 61)"],
  [false, "rgb(241, 242, 244)"],
])("flagged: %s, the score has the colour %s", (flagged, colour) => {
  show(listedCall({ caution_score: 4, flagged }));
  expect(getComputedStyle(screen.getByText("4")).color).toBe(colour);
});
