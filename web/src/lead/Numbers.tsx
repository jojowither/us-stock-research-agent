import type { Group, ListedCall, PublishedNumbers } from "../api/api";
import { day, isoDateIn, newYorkDate, timeLeft, useNow } from "../time";
import { validationAddress } from "../validation/address";
import { change, peersInWords } from "../words";
import { resultLines, resultQuotes } from "./outlookResult";
import { epsLines, type Line, NOT_KNOWN, outlookLines, releaseQuotes } from "./releaseWords";
import { shorten } from "./Signals";

export interface NumbersProps {
  call: Pick<
    ListedCall,
    | "ticker"
    | "announced_at"
    | "group"
    | "published"
    | "release"
    | "fiscal_quarter"
    | "outlook_result"
    | "eps_pair_basis"
    | "eps_pair_not_shown"
  >;
  isCallRead: boolean;
  /** The position the trading cost is for. */
  positionUsd: number;
  /** Null when the previous quarter is not read; undefined where nothing is said about it. */
  previousScore?: number | null;
}

/** The numbers around a call: first what the market and the Company said, then the frame. */
export function Numbers({ call, isCallRead, positionUsd, previousScore }: NumbersProps) {
  const { announced_at, group, published, release, outlook_result } = call;
  const now = useNow();
  const quotes = [...releaseQuotes(release), ...resultQuotes(outlook_result)];
  return (
    <>
      <dl className="numbers">
        <Entry label="Outlook in the release" lines={outlookLines(release, { isCallRead })} />
        <Entry label="Result against the last outlook" lines={resultLines(call)} />
        <Entry
          label="Earnings per share"
          lines={epsLines(published.eps, release, call.eps_pair_basis, call.eps_pair_not_shown)}
        />
        <Entry label="Share’s reaction" lines={reaction(published, group)} />
        <Entry label="Deadline to be read in time" lines={deadline(published, now)} />
        <Entry
          label="Announced"
          lines={[announced_at === null ? NOT_KNOWN : day(newYorkDate(announced_at))]}
        />
        <Entry
          label="Entry day"
          lines={published.entry_day ? [day(published.entry_day), "at the close"] : [NOT_KNOWN]}
        />
        {previousScore !== undefined && (
          <Entry label="Previous score" lines={[String(previousScore ?? NOT_KNOWN)]} />
        )}
        <Entry label="Trading cost" lines={cost(published, positionUsd)} />
      </dl>
      {isCallRead && group === "validation" && (
        <p className="numbers-validation">
          <a href={validationAddress({ company: call.ticker, quarter: call.fiscal_quarter })}>
            {call.ticker} {call.fiscal_quarter} in the validation
          </a>
        </p>
      )}
      {quotes.length > 0 && (
        <details className="release-words">
          <summary>The release’s own words for these figures</summary>
          <dl>
            {quotes.map(({ name, quote }) => (
              <div key={`${name} ${quote}`}>
                <dt>{name}</dt>
                <dd>“{shorten(quote)}”</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </>
  );
}

function Entry({ label, lines: [first, ...rest] }: { label: string; lines: Line[] }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>
        <strong>{first === undefined ? NOT_KNOWN : wordsOf(first)}</strong>
        {rest.map((line) => (
          <span key={wordsOf(line)} className={typeof line === "string" ? undefined : "stressed"}>
            {wordsOf(line)}
          </span>
        ))}
      </dd>
    </div>
  );
}

const wordsOf = (line: Line) => (typeof line === "string" ? line : line.stressed);

/** "Wed 27 Jan 2027, 16:00", in the style of the other dates here. */
function momentIn(timeZone: string): (moment: Date) => string {
  const date = isoDateIn(timeZone);
  const time = new Intl.DateTimeFormat("en-GB", {
    timeZone,
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  return (moment) => `${day(date(moment))}, ${time.format(moment)}`;
}
const inTaiwan = momentIn("Asia/Taipei");
const inNewYork = momentIn("America/New_York");

function deadline({ deadline: moment }: PublishedNumbers, now: Date): string[] {
  if (!moment) return [NOT_KNOWN];
  const date = new Date(moment);
  return [
    timeLeft(moment, now) ?? "Passed",
    `${inTaiwan(date)} in Taiwan`,
    `${inNewYork(date)} US Eastern`,
  ];
}

function reaction(published: PublishedNumbers, group: Group): Line[] {
  const { reaction: own, reaction_from, reaction_days, entry_day } = published;
  if (published.doubtful_price_on) {
    return [
      `not known: the stored price of ${day(published.doubtful_price_on)} looks wrong`,
      ...(published.opening_gap == null ? [] : [openingGap(published)]),
    ];
  }
  if (own == null) {
    // Without an entry day there is no close to wait for.
    return [
      entry_day ? "not known until the entry day’s close is stored" : NOT_KNOWN,
      ...(published.opening_gap == null ? [] : [openingGap(published)]),
    ];
  }
  const from = reaction_from && entry_day;
  return [
    change(own),
    compared(published, group),
    openingGap(published),
    ...(reaction_days === 2 ? [{ stressed: "Covers two trading days" }] : []),
    ...(from ? [`From the close of ${day(reaction_from)} to the close of ${day(entry_day)}`] : []),
    ...(published.reported_earlier
      ? [
          "The results were reported on an earlier day than the SEC accepted the release, so this may miss the first move.",
        ]
      : []),
  ];
}

function compared(published: PublishedNumbers, group: Group): string {
  const { reaction_vs_peers, reaction_vs_watch_group } = published;
  if (reaction_vs_peers != null)
    return `${change(reaction_vs_peers)} against ${peersInWords(published)}`;
  // The two are never mixed up: the rest of the group is not in the same industry.
  if (reaction_vs_watch_group != null) {
    return `${change(reaction_vs_watch_group)} against the Watch group, a rough comparison: its industries differ`;
  }
  return group === "watch"
    ? "not known against its peers or the Watch group, too few of them with prices"
    : "not known against its peers, fewer than 5 peers with prices";
}

const openingGap = ({ opening_gap }: PublishedNumbers) =>
  opening_gap == null
    ? "Opening gap: none known for this release"
    : `Opening gap ${change(opening_gap)}, over before anyone could trade on the news`;

function cost({ trading_cost }: PublishedNumbers, positionUsd: number): string[] {
  if (!trading_cost) return [NOT_KNOWN];
  const { percent, share_of_volume } = trading_cost;
  const position = positionUsd.toLocaleString("en-US");
  return [
    `${percent.toFixed(2)}%`,
    `for USD ${position}, which is ${share_of_volume.toFixed(1)}% of the median daily volume`,
  ];
}
