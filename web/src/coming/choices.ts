/** What the reader chose on the page of the coming calls. */

import { type AddressForm, useAddress } from "../address";
import type { Group } from "../api/api";
import { GROUPS } from "../words";

export interface ComingChoices {
  /** Null for both. */
  group: Group | null;
  industry: string | null;
  /** The ticker of the Company whose details were opened last. */
  company: string | null;
}

const PAGE = "coming";

export const isComing = (search: string) => new URLSearchParams(search).get("page") === PAGE;

function choicesIn(search: string): ComingChoices {
  const query = new URLSearchParams(search);
  const group = query.get("group");
  return {
    group: (Object.keys(GROUPS) as Group[]).find((known) => known === group) ?? null,
    industry: query.get("industry") || null,
    company: query.get("company")?.trim().toUpperCase() || null,
  };
}

/** The address of the page, with what is chosen on it. */
export function comingAddress({ group, industry, company }: Partial<ComingChoices> = {}): string {
  const query = new URLSearchParams({ page: PAGE });
  if (group) query.set("group", group);
  if (industry) query.set("industry", industry);
  if (company) query.set("company", company);
  return `/?${query}`;
}

const FORM: AddressForm<ComingChoices> = {
  read: choicesIn,
  write: comingAddress,
  isStep: (before, after) => before.group !== after.group,
};
export const useComingChoices = () => useAddress(FORM);
