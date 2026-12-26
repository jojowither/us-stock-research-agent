import type { JudgedExpectation } from "../api/api";

type In<Name extends keyof JudgedExpectation> = Record<JudgedExpectation[Name] & string, string>;

export const RESULTS: In<"results"> = {
  above: "Above its outlook",
  within: "Within its outlook",
  below: "Below its outlook",
  no_outlook: "It gave no outlook",
};

export const NEXT_OUTLOOK: In<"next_outlook"> = {
  better: "Better",
  same: "The same",
  worse: "Worse",
};

export const CONFIDENCE: In<"confidence"> = { low: "Low", medium: "Medium", high: "High" };

export const STANDING: In<"standing"> = {
  counts: "Counts: the last one before the results",
  replaced: "Replaced by a later one",
  late: "Late, does not count: the results may have been out",
  not_known: "Does not count: when the results came out is not known",
};
