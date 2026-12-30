/** The measured call that the reader chose on the validation page. */

import { type AddressForm, useAddress } from "../address";

export interface CallChoice {
  /** Both or none. */
  company: string | null;
  quarter: string | null;
}

function choiceIn(search: string): CallChoice {
  const query = new URLSearchParams(search);
  const company = query.get("company")?.trim().toUpperCase() || null;
  const quarter = query.get("quarter")?.toUpperCase() || null;
  return company && quarter ? { company, quarter } : { company: null, quarter: null };
}

/** The address of the page, with the call to show there. */
export function validationAddress({ company, quarter }: Partial<CallChoice> = {}): string {
  const query = new URLSearchParams({ page: "validation" });
  if (company && quarter) {
    query.set("company", company);
    query.set("quarter", quarter);
  }
  return `/?${query}`;
}

const FORM: AddressForm<CallChoice> = {
  read: choiceIn,
  write: validationAddress,
  isStep: () => true,
};
export const useCallChoice = () => useAddress(FORM);
