import type { ReactNode } from "react";
import type { SignalCard } from "../api/api";
import { Sentence } from "../Sentence";
import { Part } from "./Part";
import { decisionInWords, endsOf, inSentence, interval, OLDER_REPORT, points } from "./words";

const TITLE = "When the signals are judged";

/** When the score is judged, by which rule, and how far that is. */
export function StoppingRule({ card }: { card: SignalCard | null }) {
  if (card === null) {
    return (
      <Part title={TITLE} hint="Not in this report">
        <p>
          <Sentence text={OLDER_REPORT} />
        </p>
      </Part>
    );
  }
  const { increment, needed, waiting_for_release: waiting } = card;
  return (
    <Part
      title={TITLE}
      hint="The stopping rule, what counts for it, and why not passing is no proof of no effect"
    >
      <p>
        <strong>{decisionInWords(card)}</strong>
      </p>
      <Reasons card={card} />
      <ul>
        <Item name="Definition fixed on">
          {card.fixed_on}
          {confirmation(card)}
          {card.eps_condition_fixed_on && `, its EPS condition on ${card.eps_condition_fixed_on}`}.
          Only calls announced after {card.counted_after} count here
        </Item>
        <Item name="Comparisons in this report">
          {card.comparisons} intervals. The more there are, the more likely one of them leaves out
          zero by chance
        </Item>
        <Item name="Read in time">
          {card.in_time} of {card.announced} announced calls
        </Item>
        <Item name="Newly avoided calls">
          {increment.flagged}. The published numbers keep them and the signals flag them. Not in
          time, but counted all the same: {increment.flagged_not_in_time}
        </Item>
        <Item name="Overlap">{increment.overlap}</Item>
        <Item name="Not counted yet">
          {waiting.length} measured calls for which an earnings release that the published numbers
          need is not read yet
          {waiting.length > 0 &&
            `: ${waiting.map((call) => `${call.ticker} ${call.fiscal_quarter} (the release of ${call.release_of})`).join(", ")}`}
        </Item>
        <Item name="Never counted">
          {card.read_too_late} measured calls that were read only after the close of their fifth
          trading day, when the result could be seen, or whose reading has no proven time
        </Item>
        {card.next_review_on && (
          <Item name="Next review of these counts">{card.next_review_on}</Item>
        )}
      </ul>
      <p className="explained">
        {card.confirmed_on === null ? "The rule as proposed" : "The rule"}: one decision, at{" "}
        {needed} newly avoided calls. With that many in too few weeks for an interval, it waits for
        one. If the lower end of the increment’s 95% interval is then above zero, the score stays as
        a filter. Otherwise the score is retired and the quotes stay. Without an interval from{" "}
        {needed} calls by {card.ends_on}, the answer is “could not be measured”, and the validation
        ends. Only calls known on the day that allowed the decision count, and a day is looked at a
        week later, so the day of the run changes nothing. A call counts from its fifth day on, once
        the releases that the published numbers need are read. Only calls read before the close of
        their fifth trading day count, so nobody can choose what to read by the finished result. Not
        passing means no evidence, not proof of no effect: 40 calls can only show a difference of
        about 4 points reliably. With a true effect of 3 points the score would be retired about 3
        times in 10. Both are estimates from a simulation. It assumes that the shares of the
        companies added for calls from 2027 on move about as much as those of the first 50; if they
        move more, a difference is missed more often.
      </p>
    </Part>
  );
}

/** What a decision that is made rests on. */
function Reasons({ card: { decided_by: by, due_since } }: { card: SignalCard }) {
  if (by === null) return null;
  return (
    <p>
      It rests on {due_since && `the calls known on ${due_since}: `}
      {by.flagged} newly avoided calls, {by.flagged_not_in_time} of them not in time, and{" "}
      {by.unflagged} not flagged: {by.value !== null && `increment ${points(by.value)}, `}95%
      interval {inSentence(interval(endsOf(by)))}. Later calls never change it.
    </p>
  );
}

function confirmation({ confirmed_on, known_at_confirmation: known }: SignalCard): string {
  const confirmed = confirmed_on === null ? "" : `, confirmed on ${confirmed_on}`;
  if (known == null) return confirmed;
  const weaker = known > 0 ? ", which weakens the test" : "";
  return `${confirmed} (newly avoided calls known by then: ${known}${weaker})`;
}

const Item = ({ name, children }: { name: string; children: ReactNode }) => (
  <li>
    <strong>{name}:</strong> {children}
  </li>
);
