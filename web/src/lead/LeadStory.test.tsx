import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type {
  CallSignal,
  CompanyCall,
  HeldCall,
  ListedCall,
  PublishedNumbers,
  ReadingRecord,
} from "../api/api";
import {
  doubt,
  HOLD,
  listedCall,
  listing,
  milestoneDelay,
  noLinks,
  nothingBefore,
  nothingPublished,
  nothingReleased,
  readBefore,
  revenueAbove,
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
    doubt: null,
    caution_score: 0,
    flagged: false,
    signals: [],
    release_guidance: "maintained",
    earlier_outlook_asked: true,
    ...readBefore,
    published: nothingPublished,
    release: nothingReleased,
    outlook_result: nothingBefore,
    eps_pair_basis: null,
    eps_pair_not_shown: null,
    ...changes,
  };
}

const SOURCE = "Alpha Vantage";
const ONE_BASIS = "Both are on the company’s non-GAAP basis.";
const OWN_UNREAD = "The company’s own figures: not known, without a reading of its release";

const slice = { height: 0.5, long_speech: false, new_warning: false };
const shapeWith = (...marked: number[]) => ({
  slices: Array.from({ length: 72 }, (_, i) => ({ ...slice, new_warning: marked.includes(i) })),
});

interface Answers {
  details?: unknown;
  shape?: unknown;
  held?: HeldCall[];
}

function show(
  call: ListedCall,
  { details = [companyCall()], shape = shapeWith(), held = [] }: Answers = {},
): string[] {
  const asked = stubApi((path) => (path.endsWith("/shape") ? shape : details));
  render(
    <LeadStory
      call={call}
      listing={listing({ calls: [call], held })}
      positionUsd={250_000}
      links={noLinks}
    />,
  );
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
])("with a previous call: %s, with a release: %s", (had_previous_call, had_release, words) => {
  show(listedCall({ had_previous_call, had_release }), { details: never() });
  expect(screen.getByText(words)).toBeTruthy();
});

test("the only reading of a call, made as they are now, has nothing more to tell", () => {
  show(listedCall());
  expect(document.querySelectorAll(".read-with")).toHaveLength(2); // the other: what a 0 means
  expect(document.querySelectorAll(".timely")).toHaveLength(1);
});

const record = (changes: Partial<ReadingRecord>) => ({ ...readBefore.record, ...changes });

test.each<[string, Partial<ReadingRecord>, RegExp]>([
  [
    "one of several",
    { readings_made: 3 },
    /^3 readings of this call are stored\. This is the one that counts: the earliest/,
  ],
  [
    "migrated",
    { migrated: true },
    /^It was made by a version that kept only one reading of each call\. Whether it replaced an earlier one is not known\.$/,
  ],
  [
    "overwritten",
    { migrated: true, overwrote_an_earlier_one: true },
    /^An earlier reading of this call was overwritten before 25 December 2026, and the time it was made is lost\.$/,
  ],
  [
    "a missing text that came",
    { standing: "missed_a_text" },
    /^Outdated: a text it was made without is stored by now\. It is shown until the call is read again/,
  ],
  ["another model", { standing: "other_model" }, /^Outdated: another model made it/],
  [
    "other instructions",
    { standing: "other_instructions" },
    /^Outdated: it was made under other instructions/,
  ],
  [
    "a replaced release",
    { standing: "release_replaced" },
    /^Outdated: the release it was read with has been replaced/,
  ],
])("the record of a reading: %s", (_, changes, words) => {
  show(listedCall({ record: record(changes) }), { details: never() });
  expect(screen.getByText(words)).toBeTruthy();
});

test("an outdated reading is marked beside its score", () => {
  show(listedCall({ record: record({ standing: "other_instructions" }) }));
  expect(document.querySelector(".lead-score")?.textContent).toContain("Outdated reading");
});

test("an unread call has no record", () => {
  show(listedCall(unread("not_asked_yet")));
  expect(document.querySelector(".read-with")).toBeNull();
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
  expect(number("Earnings per share")).toBe(
    `-0.12the estimate is -0.10, both from ${SOURCE}Whether the two are on one basis is not shown, so they are not compared.${OWN_UNREAD}`,
  );
  expect(number("Outlook in the release")).toBe(
    "not knownThere is no reading of a release for this call.",
  );
  expect(document.querySelector(".timely")).toBeNull();
  expect(await screen.findByText("Nothing is marked, because the call is not read.")).toBeTruthy();
  expect(screen.getByRole("region").textContent).not.toMatch(/Read with/);
});

test("the published numbers are in words", async () => {
  vi.useFakeTimers({ now: new Date("2027-01-27T13:00:00Z"), toFake: ["Date"] });
  // Already the next day in UTC.
  show(listedCall({ published, announced_at: "2027-01-27T01:05:00Z" }));
  expect(number("Announced")).toBe("Tue 26 Jan 2027");
  expect(number("Deadline to be read in time")).toBe(
    "8 h leftThu 28 Jan 2027, 05:00 in TaiwanWed 27 Jan 2027, 16:00 US Eastern",
  );
  expect(number("Entry day")).toBe("Wed 27 Jan 2027at the close");
  expect(number("Previous score")).toBe("not known");
  expect(number("Share’s reaction")).toBe(
    "-6.25%+1.50% against its peersOpening gap: none known for this releaseFrom the close of Tue 26 Jan 2027 to the close of Wed 27 Jan 2027",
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
    "Share’s reaction",
    "Trading cost",
  ]) {
    expect([label, number(label)]).toEqual([label, "not known"]);
  }
  expect(number("Earnings per share")).toBe(
    `not knownNo reported figure with an estimate is known for this announcement.${OWN_UNREAD}`,
  );
  expect(document.querySelector(".numbers")?.textContent).not.toMatch(/(^|\D)0(\D|$)/);
});

test.each<[string, Partial<PublishedNumbers>, string, string]>([
  [
    "as estimated",
    { eps: { reported: "0.10", estimated: "0.1" } },
    "Earnings per share",
    `0.10as estimated, both from ${SOURCE}${ONE_BASIS}${OWN_UNREAD}`,
  ],
  [
    "above",
    { eps: { reported: "0.2", estimated: "0.1" } },
    "Earnings per share",
    `0.2above the estimate of 0.1, both from ${SOURCE}${ONE_BASIS}${OWN_UNREAD}`,
  ],
  [
    "no close yet",
    { reaction: null },
    "Share’s reaction",
    "not known until the entry day’s close is stored",
  ],
  [
    "a stored price that looks wrong",
    { reaction: null, doubtful_price_on: "2027-01-26" },
    "Share’s reaction",
    "not known: the stored price of Tue 26 Jan 2027 looks wrong",
  ],
  [
    "too few peers and reported earlier",
    { reaction: 2, reaction_vs_peers: null, reported_earlier: true },
    "Share’s reaction",
    "+2.00%not known against its peers, fewer than 5 peers with pricesOpening gap: none known for this releaseFrom the close of Tue 26 Jan 2027 to the close of Wed 27 Jan 2027The results were reported on an earlier day than the SEC accepted the release, so this may miss the first move.",
  ],
])("a number: %s", (_, changes, label, words) => {
  show(listedCall({ published: { ...published, ...changes }, eps_pair_basis: "same" }));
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
  expect(story.textContent).toContain("Read with the earnings release and the previous call.");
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
    read_at: "2027-02-02T09:00:00Z",
    in_time: false,
    published,
    release: { ...nothingReleased, read_at: "2027-02-02T09:00:00Z", outlook: "none" },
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
    "2026Q3Announced Tue 27 Oct 2026Caution score 3, flaggedBacktest: read 5 days after the deadline",
    "2026Q2Announced not knownCaution score 0In time",
  ]);
  const links = within(one).getAllByRole("link");
  expect(links.map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
    ["Make 2026Q3 the lead story", "/?company=KAT&quarter=2026Q3"],
    ["KAT 2026Q3 in the validation", "/?page=validation&company=KAT&quarter=2026Q3"],
  ]);
  expect(one.textContent).toContain("Read without the previous call,");
  expect(within(one).getByText("Lowered: cash flow")).toBeTruthy();
  expect(number("Outlook in the release", one)).toBe("noneNo outlook was found in the release.");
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

test("a held call of an earlier quarter stands among them with its reason, and others do not", async () => {
  const held = (ticker: string, fiscal_quarter: string): HeldCall => ({
    ticker,
    announced_at: "2026-10-27T20:05:00Z",
    hold: { ...HOLD, fiscal_quarter },
  });
  show(listedCall({ ...unread("held_transcript"), hold: HOLD }), {
    details: [],
    held: [held("KAT", "2026Q4"), held("KAT", "2026Q3"), held("ORB", "2026Q2")],
  });
  expect(await screen.findByText("None read, 1 held")).toBeTruthy();
  expect(text()).toContain("2026Q3, announced");
  expect(text()).toContain(
    "held, so it has no score. The source sent another call's transcript, as it has few words before the questions.",
  );
  expect(text()).not.toContain("2026Q2");
  expect(text()).toContain("No score yet");
});

test("a call whose transcript is doubtful says so with the reason, as an earlier quarter does", async () => {
  const said =
    "Look at the transcript. It is used, but the transcript may be cut off, as it has no closing words at its end.";
  show(listedCall({ doubt }), { details: [companyCall({ fiscal_quarter: "2026Q2", doubt })] });
  await screen.findByText("1 read");
  expect(text().split(said)).toHaveLength(3);
  // Before the words that say no warning was found.
  const title = screen.getByRole("heading", { level: 1 });
  expect(title.nextElementSibling?.textContent).toBe(said);
  expect(text()).toContain("Caution score 0, transcript in doubt");
});

test("a call whose transcript nothing speaks against has no such note", async () => {
  show(listedCall());
  await screen.findByText(/read/i, { selector: "summary *" });
  expect(text()).not.toContain("Look at the transcript");
});

test("the earlier quarters are closed again for another Company", async () => {
  const story = (ticker: string) => {
    const call = listedCall({ ticker });
    return (
      <LeadStory
        call={call}
        listing={listing({ calls: [call] })}
        positionUsd={250_000}
        links={noLinks}
      />
    );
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

test("the score says whether its reading was in time, and whether time is left", () => {
  vi.useFakeTimers({ now: new Date("2027-01-27T13:00:00Z"), toFake: ["Date"] });
  show(listedCall({ published }));
  expect(document.querySelector(".lead-score")?.textContent).toContain("In time, 8 h left");
  expect(document.querySelector(".in-time")).not.toBeNull();
});

test("a backtest says beside the score how late it was read, and never looks in time", () => {
  show(listedCall({ in_time: false, read_at: "2027-02-03T10:00:00Z", published }));
  expect(document.querySelector(".lead-score")?.textContent).toContain(
    "Backtest: read 6 days after the deadline",
  );
  expect(document.querySelector(".in-time")).toBeNull();
  expect(text()).toContain("Read on 3 February 2027 by made-up-model.");
});

const gap = { opening_gap: 3.1, reaction_days: 1 };

test("the opening gap is said to be over before anyone could trade", () => {
  show(listedCall({ published: { ...published, ...gap } }));
  expect(number("Share’s reaction")).toContain(
    "Opening gap +3.10%, over before anyone could trade on the news",
  );
  expect(text()).not.toContain("two trading days");
});

test("a gap that is known before the entry day’s close is shown", () => {
  show(listedCall({ published: { ...published, ...gap, reaction: null } }));
  expect(number("Share’s reaction")).toBe(
    "not known until the entry day’s close is storedOpening gap +3.10%, over before anyone could trade on the news",
  );
});

test("a reaction over two trading days is marked", () => {
  show(listedCall({ published: { ...published, reaction_days: 2 } }));
  expect(screen.getByText("Covers two trading days").className).toBe("stressed");
});

test("a comparison that lacks a peer says over how many it is", () => {
  show(listedCall({ published: { ...published, peers_with_prices: 48, peers: 55 } }));
  expect(number("Share’s reaction")).toContain(
    "+1.50% against 48 of its 55 peers, the others lack a price",
  );
});

test("a comparison with the Watch Group is never called one with peers", () => {
  const compared = { ...published, reaction_vs_peers: null, reaction_vs_watch_group: -2.1 };
  show(listedCall({ group: "watch", published: compared }));
  expect(number("Share’s reaction")).toContain("-2.10% against the Watch group");
  expect(number("Share’s reaction")).not.toMatch(/peers/);
});

test("a Watch Group call without any comparison says so", () => {
  show(listedCall({ group: "watch", published: { ...published, reaction_vs_peers: null } }));
  expect(number("Share’s reaction")).toContain("not known against its peers or the Watch group");
});

test("what came stands against the outlook before it, beside the new outlook", () => {
  show(
    listedCall({
      outlook_result: { quarter_before: "2026Q3", figures: [revenueAbove], not_compared: null },
    }),
  );
  const labels = [...document.querySelectorAll(".numbers dt")].map((dt) => dt.textContent);
  expect(labels.slice(0, 2)).toEqual(["Outlook in the release", "Result against the last outlook"]);
  expect(number("Result against the last outlook")).toBe(
    "Revenue aboveRevenue USD 43 million, expected USD 38 to 42 million: +7.50% from the middleOutlook from the release of 2026Q3",
  );
  expect(screen.getByText("We expected $38 to $42 million.", { exact: false })).toBeTruthy();
  expect(screen.getByText("Revenue, expected in 2026Q3")).toBeTruthy();
});

test("a call without a stored announcement has no result to compare", () => {
  show(listedCall({ announced_at: null, outlook_result: null }));
  expect(number("Result against the last outlook")).toBe(
    "not knownThe announcement of this quarter is not stored.",
  );
});

test("the release’s own words stand behind its figures", () => {
  const release = {
    ...nothingReleased,
    read_at: "2027-02-02T09:00:00Z",
    eps_gaap: { value: "-0.15", quote: "Net loss per share was $0.15, or $0.12 adjusted." },
    eps_non_gaap: { value: "-0.12", quote: "Net loss per share was $0.15, or $0.12 adjusted." },
  };
  show(listedCall({ release }));
  const words = document.querySelector<HTMLDetailsElement>(".release-words");
  expect(words?.open).toBe(false);
  expect(words?.querySelector("dl")?.textContent).toBe(
    "GAAP EPS and Non-GAAP EPS“Net loss per share was $0.15, or $0.12 adjusted.”",
  );
});

test("without a figure there are no words to open", () => {
  show(listedCall());
  expect(document.querySelector(".release-words")).toBeNull();
});

test("a score of 0 lists what was looked for and what was found but not counted", () => {
  show(listedCall({ signals: [knownFunding] }));
  expect(screen.getByRole("heading", { name: "What a score of 0 means" })).toBeTruthy();
  expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
    "Guidance cut not found",
    "Cautious tone not found",
    "Customer delay not found",
    "Milestone delay not found",
    "Funding pressure found, but already known: not counted",
  ]);
  expect(text()).toContain("How many warnings the readings miss has not been measured.");
  // The words behind it still follow.
  expect(screen.getByRole("article").textContent).toContain("Cash lasts into the third quarter.");
});

test("once readings were checked by hand, a score of 0 says how far a person agreed", () => {
  const call = listedCall();
  const hand_check = {
    calls: 20,
    agreed: 19,
    flagged: 4,
    flagged_agreed: 3,
    missed: 1,
    added: 2,
    checked_at: "2027-02-05T09:00:00Z",
    agreed_low: 0.7513,
    agreed_high: 0.9987,
    flagged_needed: 10,
    agreed_by_finding_nothing: 16,
  };
  stubApi(never);
  render(
    <LeadStory
      call={call}
      listing={listing({ calls: [call], hand_check })}
      positionUsd={250_000}
      links={noLinks}
    />,
  );
  expect(text()).toContain(
    "A person judged 20 calls before seeing the readings, up to 5 February 2027, and agreed in 19 on whether the call is flagged (95% interval 75% to 99.9%). Finding nothing in any call would have agreed in 16 of 20 (80%). That is 3 of the 4 that the readings flag, and 16 of the 16 that they do not. With fewer than 10 flagged calls checked, nothing can be concluded about flagged calls. In these calls the readings missed 1 signal and listed 2 signals that the person did not find. Flagged calls were sought out",
  );
  expect(text()).not.toContain("has not been measured");
  cleanup();
  const enough = { ...hand_check, calls: 26, flagged: 10, flagged_agreed: 9, agreed: 25 };
  render(
    <LeadStory
      call={call}
      listing={listing({ calls: [call], hand_check: enough })}
      positionUsd={250_000}
      links={noLinks}
    />,
  );
  expect(text()).not.toContain("nothing can be concluded");
});

test("only a score of 0 is explained", () => {
  show(listedCall({ caution_score: 2, flagged: true, signals: [milestoneDelay] }));
  expect(screen.queryByRole("heading", { name: "What a score of 0 means" })).toBeNull();
});

test("an unread call has no score to explain", () => {
  show(listedCall(unread("not_asked_yet")));
  expect(screen.queryByRole("heading", { name: "What a score of 0 means" })).toBeNull();
});

test("an earlier quarter says so and links to the newest one", async () => {
  const call = listedCall({ fiscal_quarter: "2026Q3" });
  stubApi((path) =>
    path.endsWith("/shape")
      ? shapeWith()
      : [companyCall(), companyCall({ fiscal_quarter: "2026Q3" })],
  );
  render(
    <LeadStory
      call={call}
      newer={listedCall()}
      listing={listing()}
      positionUsd={250_000}
      links={noLinks}
    />,
  );
  const newest = screen.getByRole("link", { name: "Go to the newest one, 2026Q4" });
  expect(newest.getAttribute("href")).toBe("/?company=KAT&quarter=2026Q4");
  expect(screen.getByRole("heading", { name: "Other fiscal quarters" })).toBeTruthy();
  expect(await screen.findByText("1 read")).toBeTruthy();
});

test("a quote from a list is shown without its bullet", () => {
  const evidence = [{ source: "release" as const, quote: "•\u00a0 Revenue of $2 billion" }];
  show(listedCall({ signals: [{ ...milestoneDelay, evidence }] }));
  expect(screen.getByText("“Revenue of $2 billion”")).toBeTruthy();
});

test.each([
  ["a read call of the validation group", {}, 1],
  ["a call that is not read, so not measured", unread("ready_to_read"), 0],
  ["a call of the watch group", { group: "watch" as const }, 0],
])("%s has its way to the validation: %#", (_, changes, links) => {
  show(listedCall(changes));
  expect(screen.queryAllByRole("link", { name: "KAT 2026Q4 in the validation" })).toHaveLength(
    links,
  );
});
