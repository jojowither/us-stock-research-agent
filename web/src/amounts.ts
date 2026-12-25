/** Figures of a release, whose decimals come as texts. */

// Three digits after the point keep "44.062 billion" as the release has it.
const compact = new Intl.NumberFormat("en", {
  notation: "compact",
  compactDisplay: "long",
  maximumFractionDigits: 3,
});

export const usd = (dollars: string) => `USD ${compact.format(Number(dollars))}`;

/** "USD 38 to 42 million", or one figure when both ends are the same. */
export function usdRange({ low, high }: { low: string; high: string }): string {
  const [from, to] = [usd(low), compact.format(Number(high))];
  if (from === `USD ${to}`) return from;
  const unit = / [a-z]+$/.exec(to)?.[0] ?? "";
  return `${unit && from.endsWith(unit) ? from.slice(0, -unit.length) : from} to ${to}`;
}

/** "-0.12 to -0.10", the digits as they are. */
export const epsRange = ({ low, high }: { low: string; high: string }) =>
  Number(low) === Number(high) ? low : `${low} to ${high}`;
