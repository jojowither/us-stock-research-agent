import { type Answer, type ListedCall, useApi } from "../api/api";
import { Sentence } from "../Sentence";
import "./waveform.css";

const SHAPE = "/signals/calls/{ticker}/{fiscal_quarter}/shape";
type Slice = Extract<Answer<typeof SHAPE>, { state: "ready" }>["data"]["slices"][number];

// As many as the API sends, so that the bars grow out of the flat line.
const FLAT: Slice[] = Array.from({ length: 72 }, () => ({
  height: 0,
  long_speech: false,
  new_warning: false,
}));

/** The call as a picture of its text. The band is there from the start with a flat line, so
 * nothing moves when the shape arrives or cannot be had. */
export function Waveform({ call }: { call: ListedCall }) {
  const answer = useApi(SHAPE, {
    path: { ticker: call.ticker, fiscal_quarter: call.fiscal_quarter },
  });
  const slices = answer.state === "ready" ? answer.data.slices : null;
  return (
    <figure className="waveform">
      <div
        className={slices ? "waveform-bars" : "waveform-bars flat"}
        role="img"
        aria-label={
          slices ? `The call from start to end, in ${slices.length} slices` : "A flat line"
        }
      >
        {(slices ?? FLAT).map((slice, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: a slice is its place in the call.
          <span key={index} className={slice.new_warning ? "marked" : undefined}>
            <span
              className={slice.long_speech ? "speech" : undefined}
              style={slices ? { height: `${6 + 94 * slice.height}%` } : undefined}
            />
          </span>
        ))}
      </div>
      <figcaption className="band">
        <p>
          Drawn from the transcript, not from sound. Tall is long sentences,{" "}
          <Key shade="speech" name="dark" /> is a long speech, <Key name="light" /> the quick
          exchange, <Key shade="marked" name="red" /> over the full height where a new warning is
          said, with the slice’s own height in white.
        </p>
        <p className="waveform-status">
          <Sentence text={status(answer, call)} />
        </p>
      </figcaption>
    </figure>
  );
}

/** A shade and its name, which stay on one line. */
function Key({ shade = "", name }: { shade?: string; name: string }) {
  return (
    <span className="key">
      <i className={`swatch ${shade}`} /> {name}
    </span>
  );
}

function status(answer: Answer<typeof SHAPE>, call: ListedCall): string {
  if (answer.state === "loading") return "Loading the shape of the call.";
  if (answer.state === "failed") {
    const { kind, text } = answer.problem;
    return kind === "missing" ? `${text} So the line is flat.` : text;
  }
  const { slices } = answer.data;
  const marked = slices.filter((slice) => slice.new_warning).length;
  if (marked > 0) {
    return `${marked} of ${slices.length} slices ${marked === 1 ? "is" : "are"} marked with a new warning, about ${placesOf(slices)} of the way through.`;
  }
  if (call.state === "older_format") {
    return "Nothing is marked, because the reading is stored in an older format.";
  }
  if (call.signals === null) return "Nothing is marked, because the call is not read.";
  return call.signals.some((signal) => signal.new_in_call)
    ? "Nothing is marked: no quote of a new warning was found in this call."
    : "No new warning was found in this call, so nothing is marked.";
}

const list = new Intl.ListFormat("en-GB");

/** The middle of each run of marked slices, such as "26% and 51%". */
function placesOf(slices: Slice[]): string {
  const places: string[] = [];
  let start = 0;
  slices.forEach((slice, index) => {
    if (!slice.new_warning) return;
    if (!slices[index - 1]?.new_warning) start = index;
    if (slices[index + 1]?.new_warning) return;
    places.push(`${Math.round(((start + index + 1) / 2 / slices.length) * 100)}%`);
  });
  return list.format(places);
}
