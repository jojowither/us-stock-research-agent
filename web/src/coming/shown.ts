import type { ComingCall, ComingCalls, ComingCompany, Group } from "../api/api";
import { DOUBTED_TRANSCRIPT, isOutdated } from "../ReadingNotes";
import { day } from "../time";
import { GROUPS } from "../words";
import type { ComingChoices } from "./choices";
import { guided } from "./guided";

type Fitting = Pick<ComingChoices, "group" | "industry">;

/** The industries of the chosen group, by name. */
export function industriesOf({ calls, without_estimate }: ComingCalls, { group }: Fitting) {
  const own = [...calls, ...without_estimate].filter(
    (company) => group === null || company.group === group,
  );
  return [...new Set(own.map(({ industry }) => industry))].toSorted();
}

/** The words for a list, of the page or of one group, that has nobody expected in the days ahead.
 * Only an estimate allows to say that. */
export function nobodyExpected(answer: ComingCalls, group: Group | null): string {
  const { calls, without_estimate, not_listed, days_ahead } = answer;
  if (calls.length + without_estimate.length + not_listed.length === 0) {
    return "No announcement is stored yet, so no day can be estimated. `uv run signals-update` fetches them.";
  }
  const own = (company: ComingCompany) => group === null || company.group === group;
  const of = group === null ? "" : ` of the ${GROUPS[group]}`;
  const late = calls.some((call) => own(call) && call.overdue);
  if (!late && !not_listed.some(own)) {
    return `No company${of} has an estimated day, so any can announce on any day.`;
  }
  return `No ${late ? "other " : ""}company${of} with an estimated day is expected in the next ${days_ahead} days.`;
}

/** Why a Company that the address names is not in the list. */
export function whyNotListed(answer: ComingCalls, ticker: string): string {
  const { as_of, calls, without_estimate, not_listed, days_overdue } = answer;
  const isIt = (company: ComingCompany) => company.ticker === ticker;
  if ([...calls, ...without_estimate].some(isIt)) return `The filters leave out ${ticker}.`;
  const one = not_listed.find(isIt);
  if (one === undefined) return `${ticker} is not one of the companies that this tool follows.`;
  // Both are YYYY-MM-DD.
  return one.expected_on > as_of
    ? `${ticker} is not listed yet: its estimated day is ${day(one.expected_on)}.`
    : `${ticker} is no longer listed: its estimated day, ${day(one.expected_on)}, passed more than ${days_overdue} days ago without a stored announcement.`;
}

/** The Companies that fit the filters, in the API's order. An industry that the group does not
 * have limits nothing. */
export function shownOf(answer: ComingCalls, choices: Fitting) {
  const { group } = choices;
  const industry = industriesOf(answer, choices).find((one) => one === choices.industry) ?? null;
  const fits = (company: ComingCompany) =>
    (group === null || company.group === group) &&
    (industry === null || company.industry === industry);
  return {
    industry,
    calls: answer.calls.filter(fits),
    withoutEstimate: answer.without_estimate.filter(fits),
  };
}

/** Of one that is past its estimated day: more than that the tool cannot know. */
export const NO_RELEASE = "No release found yet";

const DAY = 86_400_000;

/** The YYYY-MM-DD of the Monday on or before a day. */
export function mondayOf(date: string): string {
  return daysAfter(date, -((new Date(`${date}T00:00Z`).getUTCDay() + 6) % 7));
}

const daysAfter = (date: string, days: number) =>
  new Date(Date.parse(`${date}T00:00Z`) + days * DAY).toISOString().slice(0, 10);

export interface Section {
  title: string;
  calls: ComingCall[];
}

/** The calls as the page tells them: those past their estimated day, then week by week. */
export function sectionsOf(calls: ComingCall[]): Section[] {
  const sections = new Map<string, ComingCall[]>();
  for (const call of calls) {
    const title = call.overdue ? NO_RELEASE : `Week of ${day(mondayOf(call.expected_on))}`;
    sections.set(title, [...(sections.get(title) ?? []), call]);
  }
  return [...sections].map(([title, own]) => ({ title, calls: own }));
}

/** "This week: 0 of 9 last calls read." of the Companies estimated in it, or of the week that comes
 * on a weekend. Null when there are none. */
export function readThisWeek(calls: ComingCall[], asOf: string): string | null {
  const isWeekend = [0, 6].includes(new Date(`${asOf}T00:00Z`).getUTCDay());
  const monday = isWeekend ? mondayOf(daysAfter(asOf, 2)) : mondayOf(asOf);
  const own = calls.filter(({ expected_on }) => mondayOf(expected_on) === monday);
  if (own.length === 0) return null;
  const read = own.filter(({ last_call }) => last_call?.state === "read").length;
  const week = isWeekend ? `Week of ${day(monday)}` : "This week";
  return `${week}: ${read} of ${own.length} last calls read.`;
}

/** More tickers than this are a wall of capitals; the rows say it of each. */
const MOST_NAMED = 8;

/** "Last call not read: ORB, HLD." or "Last call not read: 19 of 24." for each thing that some of the calls lack. */
export function missingIn(calls: ComingCall[]): string[] {
  const lacking = (what: string, isLacking: (call: ComingCall) => boolean) => {
    const tickers = calls.filter(isLacking).map(({ ticker }) => ticker);
    if (tickers.length === 0) return [];
    const which =
      tickers.length > MOST_NAMED ? `${tickers.length} of ${calls.length}` : tickers.join(", ");
    return [`${what}: ${which}.`];
  };
  const state = ({ last_call }: ComingCall) => last_call?.state;
  return [
    ...lacking(
      "Last call not read",
      (call) => state(call) !== "read" && state(call) !== "older_format",
    ),
    ...lacking(
      DOUBTED_TRANSCRIPT,
      ({ last_call }) => last_call?.caution_score != null && last_call.doubt !== null,
    ),
    ...lacking("Reading outdated", ({ last_call }) => last_call !== null && isOutdated(last_call)),
    ...lacking("Reading in an older format", (call) => state(call) === "older_format"),
    ...lacking("Outlook not known", (call) => guided(call).missing === "outlook"),
    ...lacking("Outlook figures not known", (call) => guided(call).missing === "figures"),
    ...lacking("No past reaction", ({ past_reactions }) => past_reactions.length === 0),
  ];
}
