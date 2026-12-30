import type { ReactNode } from "react";
import { type Answer, type SignalCard, useApi } from "../api/api";
import { checkedInWords } from "../handCheck";
import { day } from "../time";
import { decisionInWords, isInterim } from "./words";

/** How far the test is, before any of its figures. */
export function Status({ card }: { card: SignalCard | null }) {
  // Only this answer of the API has the hand check.
  const calls = useApi("/signals/calls", { query: { group: "validation" } });
  return (
    <dl className="band status">
      <Entry
        label="Newly avoided calls"
        value={
          card && `${card.increment.flagged} of ${card.needed}${isInterim(card) ? "" : " needed"}`
        }
      >
        {card && (
          <>
            <Progress of={card.increment.flagged / card.needed} />
            <p>
              <strong>{decisionInWords(card)}</strong>
            </p>
            <p>
              Only calls announced after {card.counted_after} count.
              {isInterim(card) && ` The validation ends on ${card.ends_on} at the latest.`}
            </p>
          </>
        )}
      </Entry>
      <Entry label="Read in time" value={card && `${card.in_time} of ${card.announced}`}>
        {card && (
          <p>
            {card.announced === 0
              ? `No call announced after ${card.counted_after} is stored yet.`
              : `Of the calls announced after ${card.counted_after}: read before the entry day’s close, so somebody could have acted on them.`}
          </p>
        )}
      </Entry>
      <HandCheck answer={calls} />
      <Entry
        label="Next review"
        value={card && (card.next_review_on ? day(card.next_review_on) : "None")}
      >
        {card && (
          <p>
            {card.next_review_on
              ? "Of these counts. A review is not a decision."
              : "The last review is over, or the decision is due or made."}
          </p>
        )}
      </Entry>
    </dl>
  );
}

function Entry({
  label,
  value,
  children,
}: {
  label: string;
  /** Null for a report from before this was counted. */
  value: string | null;
  children: ReactNode;
}) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>
        <span className="status-value">{value ?? "Not in this report"}</span>
        {children}
      </dd>
    </div>
  );
}

function HandCheck({ answer }: { answer: Answer<"/signals/calls"> }) {
  if (answer.state !== "ready") {
    const value = answer.state === "loading" ? "Loading" : "Could not be loaded";
    return (
      <Entry label="Hand check" value={value}>
        {null}
      </Entry>
    );
  }
  const check = answer.data.hand_check;
  return (
    <Entry
      label="Hand check"
      value={check ? `${check.agreed} of ${check.calls} agreed` : "Not done yet"}
    >
      <p>{checkedInWords(check)}</p>
    </Entry>
  );
}

/** The words beside it say the same. */
function Progress({ of }: { of: number }) {
  return (
    <div className="progress" aria-hidden="true">
      <div style={{ width: `${Math.min(of, 1) * 100}%` }} />
    </div>
  );
}
