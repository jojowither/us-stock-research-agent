/** What the reader chose, kept in the page's address, so that back, forward, reload and a shared
 * link show the same. */

import { useEffect, useState } from "react";

export interface AddressForm<Choices> {
  /** The choices in the query of an address. */
  read: (search: string) => Choices;
  write: (choices: Choices) => string;
  /** Whether "back" undoes this change; any other changes the step the reader is on. */
  isStep: (before: Choices, after: Choices) => boolean;
}

/** The choices, and a function that changes some of them. */
export function useAddress<Choices>({
  read,
  write,
  isStep,
}: AddressForm<Choices>): [Choices, (change: Partial<Choices>) => void] {
  const [choices, setChoices] = useState(() => read(window.location.search));
  useEffect(() => {
    const follow = () => setChoices(read(window.location.search));
    window.addEventListener("popstate", follow);
    return () => window.removeEventListener("popstate", follow);
  }, [read]);
  const choose = (change: Partial<Choices>) => {
    const next = { ...choices, ...change };
    window.history[isStep(choices, next) ? "pushState" : "replaceState"](null, "", write(next));
    setChoices(next);
  };
  return [choices, choose];
}
