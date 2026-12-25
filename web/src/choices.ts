/** What the reader chose. It stands in the page's address, so that back, forward, reload and a
 * shared link show the same. */

import { useEffect, useState } from "react";
import type { Group } from "./api/api";
import { GROUPS } from "./words";

export interface Choices {
  group: Group;
  positionUsd: number;
  /** The ticker of the Company to lead; null leaves it to `leadCall`. */
  company: string | null;
  /** Only this industry's calls in the list; null for all of them. */
  industry: string | null;
  /** Only calls announced on or after this YYYY-MM-DD in New York. */
  since: string | null;
  unreadOnly: boolean;
}

/** What the API accepts. */
export const POSITION = { least: 10_000, most: 10_000_000 };

const AT_FIRST: Choices = {
  group: "validation",
  positionUsd: 1_000_000,
  company: null,
  industry: null,
  since: null,
  unreadOnly: false,
};

const isAccepted = (position: number) =>
  Number.isInteger(position) && position >= POSITION.least && position <= POSITION.most;

function positionIn(text: string | null): number {
  const position = /^\d+$/.test(text ?? "") ? Number(text) : 0;
  return isAccepted(position) ? position : AT_FIRST.positionUsd;
}

/** `text` when it is a day as YYYY-MM-DD, else null. */
export function dateIn(text: string | null): string | null {
  if (text === null || !/^\d{4}-\d\d-\d\d$/.test(text)) return null;
  const date = new Date(`${text}T00:00Z`);
  // 30 February becomes a day in March.
  return !Number.isNaN(date.getTime()) && date.toISOString().startsWith(text) ? text : null;
}

/** The choices in the query of an address. What is missing or makes no sense is as at first; a
 * Company or an industry is taken as it is, since only the listing knows which there are. */
export function choicesIn(search: string): Choices {
  const query = new URLSearchParams(search);
  const group = query.get("group");
  return {
    group: (Object.keys(GROUPS) as Group[]).find((known) => known === group) ?? AT_FIRST.group,
    positionUsd: positionIn(query.get("position")),
    company: query.get("company") || null,
    industry: query.get("industry") || null,
    since: dateIn(query.get("since")),
    unreadOnly: query.get("unread") === "1",
  };
}

/** The address that holds these choices, without those that are as at first and a
 * position the API refuses. */
export function addressOf(choices: Choices): string {
  const query = new URLSearchParams();
  if (choices.group !== AT_FIRST.group) query.set("group", choices.group);
  if (choices.positionUsd !== AT_FIRST.positionUsd && isAccepted(choices.positionUsd))
    query.set("position", String(choices.positionUsd));
  if (choices.company) query.set("company", choices.company);
  if (choices.industry) query.set("industry", choices.industry);
  if (choices.since) query.set("since", choices.since);
  if (choices.unreadOnly) query.set("unread", "1");
  return query.size > 0 ? `/?${query}` : "/";
}

/** The choices, and a function that changes some of them. A Company or a group is a step that
 * "back" undoes; a filter changes the step the reader is on. */
export function useChoices(): [Choices, (change: Partial<Choices>) => void] {
  const [choices, setChoices] = useState(() => choicesIn(window.location.search));
  useEffect(() => {
    const read = () => setChoices(choicesIn(window.location.search));
    window.addEventListener("popstate", read);
    return () => window.removeEventListener("popstate", read);
  }, []);
  const choose = (change: Partial<Choices>) => {
    const next = { ...choices, ...change };
    const isStep = next.company !== choices.company || next.group !== choices.group;
    window.history[isStep ? "pushState" : "replaceState"](null, "", addressOf(next));
    setChoices(next);
  };
  return [choices, choose];
}
