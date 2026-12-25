import type { CallSignal, CompanyCall, SignalKind } from "../api/api";
import { Sentence } from "../Sentence";
import { readable } from "../words";
import type { Details } from "./details";

type Quote = CallSignal["evidence"][number];

const SOURCES: Record<Quote["source"], string> = {
  call: "This call",
  previous_call: "Previous call",
  release: "Earnings release",
};

// A quote is one or two sentences; anything longer is cut, so no transcript is ever shown.
const MAX_QUOTE_LENGTH = 320;
// Set smaller, or it runs far below what stands beside it.
const LONG_QUOTE = 180;
const SHORTENED = " … (shortened)";

export function shorten(quote: string): string {
  const text = quote.trim().replace(/\s+/g, " ");
  if (text.length <= MAX_QUOTE_LENGTH) return text;
  const room = MAX_QUOTE_LENGTH - SHORTENED.length;
  const lastSpace = text.lastIndexOf(" ", room);
  return text.slice(0, lastSpace > 0 ? lastSpace : room) + SHORTENED;
}

/** Whether the reading could tell what is new. */
export function ReadWith({ details }: { details: Details }) {
  return (
    <p className="read-with">
      {details.state === "loading" && "Loading what this call was read with."}
      {details.state === "failed" && (
        <>
          What this call was read with could not be loaded. <Sentence text={details.reason} />
        </>
      )}
      {details.state === "ready" && readWith(details.call)}
    </p>
  );
}

function readWith(call: CompanyCall): string {
  const missing = [
    ...(call.had_previous_call ? [] : ["previous call"]),
    ...(call.had_release ? [] : ["earnings release"]),
  ];
  return missing.length === 0
    ? "Read with the earnings release and the previous call."
    : `Read without the ${missing.join(" or the ")}, so “new in the call” is less certain.`;
}

export interface SignalsProps {
  signals: CallSignal[];
  /** They say whether the reading looked for the outlook before a guidance cut. */
  details: Details;
  heading: "h3" | "h4";
  /** The first explanation stands under the headline already. */
  firstIsExplained?: boolean;
}

/** Every signal with the words behind it. */
export function Signals({
  signals,
  details,
  heading: Heading,
  firstIsExplained = false,
}: SignalsProps) {
  return signals.map((signal, index) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: a reading never changes, and a kind can come twice.
    <article className="signal" key={index}>
      <div>
        <Heading>{readable(signal.kind)}</Heading>
        {signal.new_in_call ? (
          <p className="signal-new">New in the call</p>
        ) : (
          <p className="signal-known">Already known, not counted</p>
        )}
        {signal.lowered && <p>Lowered: {readable(signal.lowered).toLowerCase()}</p>}
        {!(firstIsExplained && index === 0) && (
          <p className="signal-explanation">{signal.explanation}</p>
        )}
      </div>
      <Quotes signal={signal} details={details} />
    </article>
  ));
}

const CUT: SignalKind = "guidance_cut";

function Quotes({
  signal: { kind, new_in_call, evidence, earlier_outlook },
  details,
}: {
  signal: CallSignal;
  details: Details;
}) {
  const quotes = evidence.map((quote, index) => (
    <QuoteFigure
      // biome-ignore lint/suspicious/noArrayIndexKey: a reading never changes, and a quote can come twice.
      key={index}
      quote={quote}
      title={earlier_outlook ? "New outlook. " : ""}
    />
  ));
  if (earlier_outlook) {
    return (
      <div className="signal-quotes compared">
        <div className="outlook-before">
          <QuoteFigure quote={earlier_outlook} title="Earlier outlook. " />
        </div>
        <div>{quotes}</div>
      </div>
    );
  }
  return (
    <div className="signal-quotes">
      {quotes}
      {kind === CUT && new_in_call && <p className="read-with">{withoutEarlierOutlook(details)}</p>}
    </div>
  );
}

function withoutEarlierOutlook(details: Details): string {
  if (details.state === "loading") return "Loading the earlier outlook.";
  if (details.state === "failed") return "Whether there is an earlier outlook could not be loaded.";
  return details.call.earlier_outlook_asked
    ? "Earlier outlook not found."
    : "This reading was made before the earlier outlook was asked for.";
}

function QuoteFigure({ quote, title }: { quote: Quote; title: string }) {
  const words = shorten(quote.quote);
  return (
    <figure>
      <figcaption>
        {title}
        {SOURCES[quote.source]}, word for word
      </figcaption>
      <blockquote className={words.length > LONG_QUOTE ? "long" : undefined}>“{words}”</blockquote>
    </figure>
  );
}
