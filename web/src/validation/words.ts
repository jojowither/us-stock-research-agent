/** What the figures of a Validation Report allow to be said. An average is only ever given with its
 * interval: without one the sample is too small for either. */

import type {
  CheckResult,
  Improvement,
  Increment,
  RuleResult,
  SignalCard,
  ValidationReport,
  ValidationRule,
} from "../api/api";

export const RULES: Record<ValidationRule, string> = {
  baseline: "Published numbers",
  baseline_plus_signals: "Numbers + signals",
  signals_only: "Signals only",
};

export const WITHOUT_ANNOUNCING = "Without announcing peers";
export const BETA_ADJUSTED = "Adjusted for beta";

/** Each check: its title and what it changes. */
const CHECKS: Record<CheckResult["check"], { title: string; changes: string }> = {
  reaction_only: {
    title: "Reaction-only baseline",
    changes:
      "The published numbers warn whenever the share did worse than its peers right after the announcement, whatever the earnings and the outlook say",
  },
  without_announcing_peers: {
    title: WITHOUT_ANNOUNCING,
    changes:
      "Peers that announced their own results in the same days are left out of the comparison",
  },
  beta_adjusted: {
    title: BETA_ADJUSTED,
    changes:
      "The peers’ mean is multiplied by beta, how much the share usually moves when its peers move by 1%",
  },
  new_period_outlook: {
    title: "New-period outlook",
    changes:
      "When the release compares no outlook, the published numbers count it as a warning if the middle of the outlook for the next quarter’s revenue is below the revenue just reported",
  },
  analysts_estimate: {
    title: "Analysts’ estimate",
    changes:
      "The published numbers warn when the reported earnings per share are below the analysts’ estimate, used only when both are shown to be on the company’s non-GAAP basis",
  },
};

/** `names[key]`. A name that this page does not know yet is not skipped in silence: the whole page
 * then says that it and the API are of different versions. */
export function named<Key extends string, Value>(names: Record<Key, Value>, key: Key): Value {
  if (!Object.hasOwn(names, key)) throw new Error(`unknown name: ${key}`);
  return names[key];
}
export const checkNamed = ({ check }: CheckResult) => named(CHECKS, check);

export const OLDER_REPORT =
  "Not in this report: it was computed before this was measured. Run `uv run signals-validate` to compute it again.";
export const TOO_FEW = "Too few calls";
export const NOTHING_NEW = "No call newly avoided";
const TOO_FEW_TO_TELL = "Too few calls to tell.";
const NO_DIFFERENCE = "no difference shown: the 95% interval includes zero.";
const capitalized = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
export const inSentence = (text: string) => text.charAt(0).toLowerCase() + text.slice(1);

/** "+0.60", also with a sign for zero. */
export const signed = (value: number) =>
  `${value < 0 || Object.is(value, -0) ? "-" : "+"}${Math.abs(value).toFixed(2)}`;
export const points = (value: number | null | undefined) => (value == null ? "–" : signed(value));

/** Both ends of a 95% interval; null for too small a sample, which has none. */
export interface Ends {
  low: number;
  high: number;
}
const ends = (low: number | null, high: number | null): Ends | null =>
  low === null || high === null ? null : { low, high };
export const endsOf = ({ low, high }: Pick<Improvement, "low" | "high">) => ends(low, high);
export const endsOfRule = (result: RuleResult) => ends(result.spread_low, result.spread_high);
const includesZero = ({ low, high }: Ends) => low <= 0 && high >= 0;

export const interval = (of: Ends | null) =>
  of === null ? TOO_FEW : `${signed(of.low)} to ${signed(of.high)}`;

/** Without a call measured there is no change either, and nothing to say. */
export const nothingNew = ({ newly_avoided, spread_change }: Improvement) =>
  newly_avoided === 0 && spread_change !== null;

/** What the interval allows to be said about adding the signals. */
export function answer(improvement: Improvement | undefined): string {
  // Checked first: with no call measured, none is newly avoided either.
  if (improvement === undefined || improvement.spread_change === null) return TOO_FEW_TO_TELL;
  if (nothingNew(improvement)) {
    return "The signals changed nothing: they avoided no call that the published numbers had not already avoided.";
  }
  const of = endsOf(improvement);
  if (of === null) return TOO_FEW_TO_TELL;
  if (includesZero(of)) return capitalized(NO_DIFFERENCE);
  const did = improvement.spread_change > 0 ? "widened" : "narrowed";
  return `Adding the signals ${did} the spread, and the 95% interval does not include zero.`;
}

/** How much of the answer is a backtest; null without a measured call. */
export function backtestInWords({ measured }: Pick<ValidationReport, "measured">): string | null {
  const backtest = measured.filter((call) => !call.in_time).length;
  if (measured.length === 0) return null;
  return backtest > 0
    ? `${backtest} of ${measured.length} calls are a backtest: read after the entry, so nobody could have acted on their signals.`
    : "Every call was read before the entry, in time to act on its signals.";
}

/** What the interval allows to be said about one rule. */
export function readingOf(result: RuleResult): string {
  const name = named(RULES, result.rule);
  const of = endsOfRule(result);
  if (result.spread === null || of === null) return `${name}: too few calls to tell.`;
  if (includesZero(of)) return `${name}: ${NO_DIFFERENCE}`;
  const did = result.spread > 0 ? "better" : "worse";
  return `${name}: the kept calls did ${did} than the avoided ones, and the 95% interval does not include zero.`;
}

/** A percentage only for a sample large enough for an interval, and else the calls. */
export function lagging(result: RuleResult): string {
  const { avoided, avoided_lagging_share: share } = result;
  if (share === null) return "–";
  return endsOfRule(result)
    ? `${Math.round(share * 100)}%`
    : `${Math.round(share * avoided)} of ${avoided}`;
}

/** The change and its interval, for a table; no change without an interval. */
export function changeCells(improvement: Improvement): { change: string; interval: string } {
  if (nothingNew(improvement)) return { change: NOTHING_NEW, interval: "–" };
  const of = endsOf(improvement);
  return { change: points(of && improvement.spread_change), interval: interval(of) };
}

/** The side of zero the change is on; null at zero, or without an interval to go with it. */
function direction(improvement: Improvement | undefined): 1 | -1 | null {
  if (!improvement?.spread_change || endsOf(improvement) === null) return null;
  return improvement.spread_change > 0 ? 1 : -1;
}

/** Whether the checks point the same way as the main result. */
export function compareChecks(main: Improvement | undefined, checks: CheckResult[]): string {
  const mainDirection = direction(main);
  if (mainDirection === null) {
    if (main && nothingNew(main)) {
      return "The signals changed nothing in the main result, so there is nothing to compare the checks with.";
    }
    return main && endsOf(main)
      ? "The change in the main result is exactly zero, so it has no direction to compare the checks with."
      : "The main result has too few calls, so the checks cannot be compared with it yet.";
  }
  const directions = checks
    .filter((check) => check.used > 0)
    .map((check) => direction(check.improvement))
    .filter((one) => one !== null);
  if (directions.length === 0) {
    return "None of the checks can be compared with the main result: each has tested nothing yet, or has too few calls, no call that only the signals avoided, or a change of exactly zero.";
  }
  const missing = checks.length - directions.length;
  const same = directions.filter((one) => one === mainDirection).length;
  return `Checks that point the same way as the main result: ${same} of the ${directions.length} that can be compared${missing > 0 ? `; ${missing} cannot` : ""}. The same way means only that the change in spread is on the same side of zero. The checks use mostly the same calls, so they do not confirm the result independently.`;
}

/** What the interval allows to be said about what the signals add. */
export function readingOfIncrement({ flagged, overlap, low, high }: Increment): string {
  if (flagged === 0) {
    return overlap > 0
      ? "There is no increment to measure, which is not an increment of 0: the published numbers already avoid every call the signals flag."
      : "There is no increment to measure: the signals flag no call.";
  }
  const of = ends(low, high);
  if (of === null) return TOO_FEW_TO_TELL;
  if (includesZero(of)) return capitalized(NO_DIFFERENCE);
  return of.low > 0
    ? "In this sample the signals found laggards the published numbers had missed; an early indication only."
    : "In this sample the flagged calls did better than the others the numbers keep; an early indication only.";
}

const DECISIONS: Record<SignalCard["decision"], string | null> = {
  not_yet: null,
  due: null,
  keep: "the score stays as a filter",
  retire: "the score is retired, and the quotes stay",
  not_measured: "could not be measured, and the validation ends",
};

/** Where the one decision stands, as a sentence. */
export function decisionInWords(card: SignalCard): string {
  const made = named(DECISIONS, card.decision);
  if (made !== null) return `Decided on ${card.decided_on}, once: ${made}.`;
  return card.decision === "due"
    ? `The decision is due since ${card.due_since} and waits for the developer’s confirmation of the rule.`
    : `No decision yet: ${card.increment.flagged} of the ${card.needed} calls it needs.`;
}

/** Whether the figures of the card could still lead to the decision. */
export const isInterim = ({ decision }: SignalCard) => decision === "not_yet" || decision === "due";

const HORIZON = (days: number) => `${days} trading days`;
const WEEKS: Record<RuleResult["weeks"], string> = {
  all: "All weeks",
  macro: "Fed or inflation weeks",
  quiet: "Quiet weeks",
};

export interface PartOfCalls {
  title: string;
  weeks: RuleResult["weeks"];
  days: number;
}

/** The Trading Days after entry that were measured; the first is the main measure. */
export function horizonsOf({ results, improvements }: ValidationReport): number[] {
  const days = [...results, ...improvements].map((one) => one.trading_days);
  return [...new Set(days)].sort((a, b) => a - b);
}

/** Each part of the calls that may have a result. */
export const partsOf = (report: ValidationReport): PartOfCalls[] =>
  horizonsOf(report).flatMap((days) =>
    (Object.keys(WEEKS) as RuleResult["weeks"][]).map((weeks) => ({
      title: `${WEEKS[weeks]}, ${HORIZON(days)}`,
      weeks,
      days,
    })),
  );

type Where = Pick<PartOfCalls, "weeks"> & { days: number | undefined };

export const improvementIn = ({ improvements }: ValidationReport, { weeks, days }: Where) =>
  improvements.find((one) => one.weeks === weeks && one.trading_days === days);

/** The results of the rules that have one there, in the order of `RULES`. */
export const resultsIn = ({ results }: ValidationReport, { weeks, days }: Where): RuleResult[] =>
  (Object.keys(RULES) as ValidationRule[]).flatMap(
    (rule) =>
      results.find((r) => r.rule === rule && r.weeks === weeks && r.trading_days === days) ?? [],
  );

/** The main question's own answer. */
export const mainOf = (report: ValidationReport): { days: number | undefined } & Where => ({
  weeks: "all",
  days: horizonsOf(report)[0],
});
