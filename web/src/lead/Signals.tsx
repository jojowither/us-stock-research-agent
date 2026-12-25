import type { CallSignal, CompanyCall, SignalKind } from "../api/api";
import { readable } from "../words";

type Quote = CallSignal["evidence"][number];

const SOURCES: Record<Quote["source"], string> = {
  call: "This call",
  previous_call: "Previous call",
  release: "Earnings release",
};

// A quote is one or two sentences; anything longer is cut, so no transcript is ever shown.
const MAX_QUOTE_LENGTH = 320;
const SHORTENED = " … (shortened)";

function shorten(quote: string): string {
  const text = quote.trim().replace(/\s+/g, " ");
  if (text.length <= MAX_QUOTE_LENGTH) return text;
  const room = MAX_QUOTE_LENGTH - SHORTENED.length;
  const lastSpace = text.lastIndexOf(" ", room);
  return text.slice(0, lastSpace > 0 ? lastSpace : room) + SHORTENED;
}

/** Whether the reading could tell what is new; `details` is null while that is not loaded. */
export function ReadWith({ details }: { details: CompanyCall | null }) {
  return <p className="read-with">{readWith(details)}</p>;
}

function readWith(details: CompanyCall | null): string {
  if (details === null) return "What this call was read with is not loaded.";
  const missing = [
    ...(details.had_previous_call ? [] : ["previous call"]),
    ...(details.had_release ? [] : ["earnings release"]),
  ];
  return missing.length === 0
    ? "Read with the earnings release and the previous call."
    : `Read without the ${missing.join(" or the ")}, so “new in the call” is less certain.`;
}

export interface SignalsProps {
  signals: CallSignal[];
  /** Whether the reading looked for the outlook before a guidance cut; null while not loaded. */
  earlierOutlookAsked: boolean | null;
  heading: "h3" | "h4";
}

/** Every signal with the words behind it. */
export function Signals({ signals, earlierOutlookAsked, heading: Heading }: SignalsProps) {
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
        <p className="signal-explanation">{signal.explanation}</p>
      </div>
      <Quotes signal={signal} earlierOutlookAsked={earlierOutlookAsked} />
    </article>
  ));
}

const CUT: SignalKind = "guidance_cut";

function Quotes({
  signal: { kind, new_in_call, evidence, earlier_outlook },
  earlierOutlookAsked,
}: {
  signal: CallSignal;
  earlierOutlookAsked: boolean | null;
}) {
  const quotes = evidence.map((quote) => (
    <QuoteFigure
      key={quote.source + quote.quote}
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
      {kind === CUT && new_in_call && (
        <p className="read-with">
          {earlierOutlookAsked === null
            ? "Earlier outlook not loaded."
            : earlierOutlookAsked
              ? "Earlier outlook not found."
              : "This reading was made before the earlier outlook was asked for."}
        </p>
      )}
    </div>
  );
}

function QuoteFigure({ quote, title }: { quote: Quote; title: string }) {
  return (
    <figure>
      <figcaption>
        {title}
        {SOURCES[quote.source]}, word for word
      </figcaption>
      <blockquote>“{shorten(quote.quote)}”</blockquote>
    </figure>
  );
}
