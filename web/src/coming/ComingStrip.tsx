import { type ComingCalls, type Group, useApi } from "../api/api";
import { Sentence } from "../Sentence";
import { day } from "../time";
import { GROUPS } from "../words";
import { comingAddress } from "./choices";
import { mondayOf, nobodyExpected } from "./shown";
import "../lead/strip.css";
import "./coming-strip.css";

const MOST = 5;

/** The next few to announce, and the way to the page that prepares for them. */
export function ComingStrip({ group }: { group: Group }) {
  const answer = useApi("/signals/coming", {});
  return (
    <section className="band strip coming-strip" aria-labelledby="coming-title">
      <h2 id="coming-title">Coming calls</h2>
      {answer.state === "loading" && <p>Loading the coming calls.</p>}
      {answer.state === "failed" && (
        <p>
          The coming calls could not be loaded. <Sentence text={answer.problem.text} />
        </p>
      )}
      {answer.state === "ready" && <Next coming={answer.data} group={group} />}
    </section>
  );
}

function Next({ coming, group }: { coming: ComingCalls; group: Group }) {
  const { calls } = coming;
  const own = calls.filter((call) => call.group === group);
  const next = own.filter((call) => !call.overdue).slice(0, MOST);
  const late = own.filter((call) => call.overdue).map(({ ticker }) => ticker);
  const [first] = next;
  const week = first && mondayOf(first.expected_on);
  // The strip shows one group, and the week is prepared for both.
  const others = calls.filter(
    (call) => call.group !== group && !call.overdue && mondayOf(call.expected_on) === week,
  );
  return (
    <>
      {next.length > 0 ? (
        <>
          <p>Estimated from last year, usually within a week.</p>
          <ol>
            {next.map(({ ticker, name, expected_on }) => (
              <li key={ticker}>
                <a href={comingAddress({ company: ticker })}>{name}</a>
                <p>
                  {ticker}, {day(expected_on)}
                </p>
              </li>
            ))}
          </ol>
        </>
      ) : (
        <p>
          <Sentence text={nobodyExpected(coming, group)} />
        </p>
      )}
      {late.length > 0 && <p>Past their estimated day, no release found yet: {late.join(", ")}.</p>}
      {week && others[0] && (
        <p>
          Also in the week of {day(week)}: {others.length} of the {GROUPS[others[0].group]}.
        </p>
      )}
      <p className="coming-all">
        <a href={comingAddress()}>
          {calls.length > 0
            ? `Prepare all ${calls.length} coming calls, both groups`
            : "Open the coming calls"}
        </a>
      </p>
    </>
  );
}
