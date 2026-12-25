import { type FormEvent, useId, useState } from "react";
import { type ExpectedCall, type NewExpectation, writeExpectation } from "../api/api";
import { Sentence } from "../Sentence";
import { CONFIDENCE, NEXT_OUTLOOK, RESULTS } from "./words";
import "./expectations.css";

/** The API refuses a longer one. */
const LONGEST_NOTE = 500;

type Chosen = Partial<Pick<NewExpectation, "results" | "next_outlook" | "confidence">>;

/** Asks what the developer expects of one coming call. Nothing is chosen beforehand, so that no
 * answer is one they did not give. */
export function ExpectationForm({
  ticker,
  quarter,
  written,
}: {
  ticker: string;
  quarter: string;
  written: (call: ExpectedCall) => void;
}) {
  const [chosen, setChosen] = useState<Chosen>({});
  const [note, setNote] = useState("");
  const [sending, setSending] = useState(false);
  const [outcome, setOutcome] = useState<{ text: string; isProblem: boolean } | null>(null);
  const noteId = useId();

  async function send(event: FormEvent) {
    event.preventDefault();
    const { results, next_outlook, confidence } = chosen;
    if (sending || !results || !next_outlook || !confidence) return;
    setSending(true);
    setOutcome(null);
    const entry = { ticker, fiscal_quarter: quarter, results, next_outlook, confidence, note };
    const reply = await writeExpectation(entry);
    setSending(false);
    if ("problem" in reply) {
      const { kind, text } = reply.problem;
      // An answer that got lost says nothing about the entry.
      const after = kind === "unreachable" ? " Look here whether it was stored all the same." : "";
      setOutcome({ text: `Not confirmed as written down. ${text}${after}`, isProblem: true });
      return;
    }
    setChosen({});
    setNote("");
    setOutcome({ text: "Written down.", isProblem: false });
    written(reply.data);
  }

  return (
    <form className="expectation-form" onSubmit={send}>
      <Choice
        legend="The results, against the company’s own outlook"
        words={RESULTS}
        value={chosen.results}
        choose={(results) => setChosen({ ...chosen, results })}
      />
      <Choice
        legend="The tone of its new outlook"
        words={NEXT_OUTLOOK}
        value={chosen.next_outlook}
        choose={(next_outlook) => setChosen({ ...chosen, next_outlook })}
      />
      <Choice
        legend="How sure you are"
        words={CONFIDENCE}
        value={chosen.confidence}
        choose={(confidence) => setChosen({ ...chosen, confidence })}
      />
      <div className="expectation-note">
        <label htmlFor={noteId}>
          Why, if you like, in at most {LONGEST_NOTE} characters
          {note && ` (${LONGEST_NOTE - note.length} left)`}
        </label>
        <textarea
          id={noteId}
          rows={3}
          maxLength={LONGEST_NOTE}
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
      </div>
      <button type="submit" aria-disabled={sending}>
        {sending ? "Writing it down" : "Write it down"}
      </button>
      {/* Always there, since a screen reader only announces what changes in it. */}
      <div role="status">
        {outcome && <p>{outcome.isProblem ? <Sentence text={outcome.text} /> : outcome.text}</p>}
      </div>
    </form>
  );
}

function Choice<Value extends string>({
  legend,
  words,
  value,
  choose,
}: {
  legend: string;
  words: Record<Value, string>;
  value: Value | undefined;
  choose: (value: Value) => void;
}) {
  const name = useId();
  return (
    <fieldset>
      <legend>{legend}</legend>
      {(Object.entries(words) as [Value, string][]).map(([one, label]) => (
        <label key={one}>
          <input
            type="radio"
            name={name}
            required
            checked={one === value}
            onChange={() => choose(one)}
          />
          {label}
        </label>
      ))}
    </fieldset>
  );
}
