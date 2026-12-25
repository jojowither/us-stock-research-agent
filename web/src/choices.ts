import { useState } from "react";
import type { Group } from "./api/api";

/** What the reader chose. */
export interface Choices {
  group: Group;
  positionUsd: number;
  /** The ticker of the Company to lead; null leaves it to `leadCall`. */
  company: string | null;
}

const AT_FIRST: Choices = { group: "validation", positionUsd: 1_000_000, company: null };

/** The choices, and a function that changes some of them. */
export function useChoices(): [Choices, (change: Partial<Choices>) => void] {
  const [choices, setChoices] = useState(AT_FIRST);
  return [choices, (change) => setChoices((before) => ({ ...before, ...change }))];
}
