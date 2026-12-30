import { useEffect } from "react";
import { Answered } from "../Answered";
import { useApi, type ValidationReport } from "../api/api";
import { Masthead } from "../Masthead";
import { isoDateIn } from "../time";
import { Awaited } from "./Awaited";
import { Checks } from "./Checks";
import { Costs } from "./Costs";
import { Definitions } from "./Definitions";
import { IncrementPart } from "./IncrementPart";
import { MeasuredCalls } from "./MeasuredCalls";
import { LeftOut, OtherResults, sumOf } from "./More";
import { Part } from "./Part";
import { EachRule, InTime, MainResult } from "./Result";
import { Status } from "./Status";
import { StoppingRule } from "./StoppingRule";
import { answer, backtestInWords, improvementIn, mainOf } from "./words";
import "./validation.css";

/** Whether the signals helped avoid shares that then lagged their peers. */
export function ValidationPage() {
  const report = useApi("/signals/validation", {});
  useEffect(() => {
    document.title = "Validation – Earnings Signals";
  }, []);
  return (
    <>
      <Masthead page="validation" />
      <main className="validation">
        <h1 className="band">Do the signals improve on the published numbers?</h1>
        <Answered answer={report} loading="Loading the validation.">
          {({ data }) => <Report report={data} />}
        </Answered>
      </main>
    </>
  );
}

const NOTES = "keep-in-mind";

/** A link alone would lead to a part that is still folded. */
function openNotes() {
  const notes = document.getElementById(NOTES);
  if (notes instanceof HTMLDetailsElement) notes.open = true;
}

const inUtc = isoDateIn("UTC");

function Report({ report }: { report: ValidationReport }) {
  const { announced_from, announced_to, notes } = report;
  // Null, or missing from a report of an older API.
  const card = report.card ?? null;
  const backtest = backtestInWords(report);
  const words = answer(improvementIn(report, mainOf(report)));
  return (
    <>
      <div className="band answer">
        <p className={words.length > 40 ? "answer-words long" : "answer-words"}>{words}</p>
        <p className="answer-limits">
          {backtest && <strong>{backtest} </strong>}
          An early indication from few calls in two industries, not investment advice.
          {notes.length > 0 && (
            <>
              {" "}
              <a href={`#${NOTES}`} onClick={openNotes}>
                {notes.length} notes on what limits this result
              </a>{" "}
              follow below.
            </>
          )}
        </p>
      </div>
      {card?.confirmed_on === null && (
        <p className="band proposal" role="note">
          <strong>This stopping rule is a proposal.</strong> The developer still has to confirm it
          before the first announcement of January 2027.
        </p>
      )}
      <Status card={card} />
      <Awaited report={report} />
      <MainResult report={report} />
      <InTime report={report} />
      <StoppingRule card={card} />
      <IncrementPart report={report} />
      <Checks report={report} />
      <EachRule report={report} />
      <MeasuredCalls calls={report.measured} />
      <Costs report={report} />
      {notes.length > 0 && (
        <Part
          id={NOTES}
          title="Keep in mind"
          hint={`${notes.length} notes on what limits this result`}
        >
          <ul className="notes-of-report">
            {notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </Part>
      )}
      <Definitions report={report} />
      <OtherResults report={report} />
      <LeftOut report={report} />
      <p className="band colophon">
        {report.calls} calls measured, {sumOf(report.excluded)} left out. Announced from{" "}
        {announced_from} {announced_to ? `to ${announced_to}` : "on"}. Read by{" "}
        {report.models.join(", ") || "no model"}. Computed on {inUtc(new Date(report.created_at))}.
      </p>
    </>
  );
}
