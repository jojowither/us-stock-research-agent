import type { CompanyCall, PublishedNumbers } from "../api/api";
import { day, newYorkDate, taiwanTime, timeLeft, useNow } from "../time";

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
  /** Null while it is not loaded; undefined for a call whose release has not been read. */
  outlook?: { guidance: CompanyCall["release_guidance"]; had_release: boolean } | null;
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

function outlookInWords(outlook: NonNullable<NumbersProps["outlook"]> | null): string[] {
  if (outlook === null) return ["not loaded"];
  return outlook.had_release ? GUIDANCE[outlook.guidance] : [NOT_KNOWN];
}

const newYorkTime = new Intl.DateTimeFormat("en-GB", {
  timeZone: "America/New_York",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

function deadline({ deadline: moment }: PublishedNumbers, now: Date): string[] {
  if (!moment) return [NOT_KNOWN];
  const date = new Date(moment);
  return [
    timeLeft(moment, now) ?? "Passed",
    `${taiwanTime(date)} in Taiwan`,
    `${day(newYorkDate(moment))}, ${newYorkTime.format(date)} US Eastern`,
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
