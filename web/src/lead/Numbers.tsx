import type { CompanyCall, PublishedNumbers } from "../api/api";
import { day, newYorkDate, timeLeft, useNow } from "../time";
import type { Details } from "./details";

const NOT_KNOWN = "not known";

const GUIDANCE: Record<CompanyCall["release_guidance"], string[]> = {
  raised: ["raised"],
  maintained: ["maintained"],
  lowered: ["lowered"],
  none: ["none", "The release gives no outlook, or only a first one for a new period."],
};

export interface NumbersProps {
  announcedAt: string | null;
  published: PublishedNumbers;
  /** The position the trading cost is for. */
  positionUsd: number;
  /** Null when the previous quarter is not read; undefined where nothing is said about it. */
  previousScore?: number | null;
  /** Where the outlook in the release stands; undefined when the release has not been read. */
  outlook?: Details;
}

/** The numbers around a call. The first of its `lines` is what a reader looks for. */
export function Numbers(props: NumbersProps) {
  const { announcedAt, published, positionUsd, previousScore, outlook } = props;
  const now = useNow();
  return (
    <dl className="numbers">
      <Entry
        label="Announced"
        lines={[announcedAt === null ? NOT_KNOWN : day(newYorkDate(announcedAt))]}
      />
      <Entry label="Deadline to be read in time" lines={deadline(published, now)} />
      <Entry
        label="Entry day"
        lines={published.entry_day ? [day(published.entry_day), "at the close"] : [NOT_KNOWN]}
      />
      {previousScore !== undefined && (
        <Entry label="Previous score" lines={[String(previousScore ?? NOT_KNOWN)]} />
      )}
      <Entry label="Earnings per share" lines={earnings(published)} />
      {outlook !== undefined && (
        <Entry label="Outlook in the release" lines={outlookInWords(outlook)} />
      )}
      <Entry label="Share’s reaction" lines={reaction(published)} />
      <Entry label="Trading cost" lines={cost(published, positionUsd)} />
    </dl>
  );
}

function Entry({ label, lines: [first, ...rest] }: { label: string; lines: string[] }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>
        <strong>{first}</strong>
        {rest.map((line) => (
          <span key={line}>{line}</span>
        ))}
      </dd>
    </div>
  );
}

function outlookInWords(details: Details): string[] {
  if (details.state === "loading") return ["loading"];
  if (details.state === "failed") return ["could not be loaded"];
  const { had_release, release_guidance } = details.call;
  return had_release ? GUIDANCE[release_guidance] : [NOT_KNOWN];
}

/** "Wed 27 Jan 2027, 16:00", in the style of the other dates here. */
function momentIn(timeZone: string): (moment: Date) => string {
  // The one common locale that writes a date as YYYY-MM-DD.
  const date = new Intl.DateTimeFormat("en-CA", { timeZone });
  const time = new Intl.DateTimeFormat("en-GB", {
    timeZone,
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  return (moment) => `${day(date.format(moment))}, ${time.format(moment)}`;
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

function earnings({ eps }: PublishedNumbers): string[] {
  if (!eps) return [NOT_KNOWN];
  const { reported, estimated } = eps;
  // Texts, so that no digit is lost; as numbers only to compare them.
  const difference = Number(reported) - Number(estimated);
  if (difference === 0) return [reported, "as estimated"];
  return [reported, `${difference > 0 ? "above" : "below"} the estimate of ${estimated}`];
}

const signed = (percent: number) => `${percent < 0 ? "" : "+"}${percent.toFixed(2)}%`;

function reaction(published: PublishedNumbers): string[] {
  const { reaction: own, reaction_vs_peers, reaction_from, entry_day } = published;
  if (own == null) {
    // Without an entry day there is no close to wait for.
    return [entry_day ? "not known until the entry day’s close is stored" : NOT_KNOWN];
  }
  return [
    signed(own),
    reaction_vs_peers == null
      ? "not known against its peers, fewer than 5 peers with prices"
      : `${signed(reaction_vs_peers)} against its peers`,
    ...(reaction_from && entry_day
      ? [`From the close of ${day(reaction_from)} to the close of ${day(entry_day)}`]
      : []),
    ...(published.reported_earlier
      ? [
          "The results were reported on an earlier day than the SEC accepted the release, so this may miss the first move.",
        ]
      : []),
  ];
}

function cost({ trading_cost }: PublishedNumbers, positionUsd: number): string[] {
  if (!trading_cost) return [NOT_KNOWN];
  const { percent, share_of_volume } = trading_cost;
  const position = positionUsd.toLocaleString("en-US");
  return [
    `${percent.toFixed(2)}%`,
    `for USD ${position}, which is ${share_of_volume.toFixed(1)}% of the median daily volume`,
  ];
}
