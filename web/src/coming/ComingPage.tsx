import { type ReactNode, useEffect, useRef, useState } from "react";
import { Answered } from "../Answered";
import {
  type ComingCall,
  type ComingCalls,
  type ComingCompany,
  type Group,
  type PastReaction,
  useApi,
} from "../api/api";
import { csvAddress } from "../csv";
import { ExpectationOf } from "../expectations/ExpectationOf";
import { PastExpectations } from "../expectations/PastExpectations";
import { inShort, useExpectations } from "../expectations/useExpectations";
import { FreshnessNotice } from "../FreshnessNotice";
import { goTo } from "../goTo";
import { Masthead } from "../Masthead";
import { isOutdated } from "../ReadingNotes";
import { Sentence } from "../Sentence";
import { day } from "../time";
import { change, GROUPS, readable, STATES } from "../words";
import { ComingCard } from "./ComingCard";
import { daysInWords } from "./ComingDetails";
import { type ComingChoices, useComingChoices } from "./choices";
import { asCsv } from "./csv";
import {
  industriesOf,
  missingIn,
  NO_RELEASE,
  nobodyExpected,
  readThisWeek,
  sectionsOf,
  shownOf,
  whyNotListed,
} from "./shown";
import "../list/controls.css";
import "./coming.css";

/** The Companies of both groups that are expected to announce soon, for preparing the week. */
export function ComingPage() {
  const answer = useApi("/signals/coming", {});
  useEffect(() => {
    document.title = "Coming calls – Earnings Signals";
  }, []);
  return (
    <>
      <Masthead page="coming" />
      <FreshnessNotice />
      <main className="coming">
        <h1 className="band">Coming calls</h1>
        <Answered answer={answer} loading="Loading the coming calls.">
          {({ data }) => <Coming coming={data} />}
        </Answered>
      </main>
    </>
  );
}

type Choose = (change: Partial<ComingChoices>) => void;

function Coming({ coming }: { coming: ComingCalls }) {
  const [choices, choose] = useComingChoices();
  const { calls, withoutEstimate, industry } = shownOf(coming, choices);
  const { as_of, days_ahead, days_overdue, flag_score } = coming;
  const { company } = choices;
  const expectations = useExpectations();

  // Only for the address the page was opened with, not for each Company opened on it. The browser
  // looked for the mark (#) before the cards were there.
  const heading = useRef(window.location.hash.slice(1) || (company && headingOf(company)));
  useEffect(() => {
    if (heading.current) goTo(heading.current, { atOnce: true });
  }, []);

  const [opened, setOpened] = useState(company ? [company] : []);
  const toggle = (ticker: string) => {
    const isOpen = opened.includes(ticker);
    const next = opened.filter((one) => one !== ticker);
    if (!isOpen) next.push(ticker);
    setOpened(next);
    if (!isOpen || company === ticker) {
      // The address names one: the last opened of those that are on the page.
      const shown = next.filter((one) => calls.some((call) => call.ticker === one));
      choose({ company: shown.at(-1) ?? null });
    }
  };

  const missing = missingIn(calls);
  const isListed = [...calls, ...withoutEstimate].some(({ ticker }) => ticker === company);
  const isStored =
    coming.calls.length + coming.without_estimate.length + coming.not_listed.length > 0;
  const thisWeek = readThisWeek(calls, as_of);
  return (
    <>
      <div className="band coming-head">
        {company !== null && !isListed && isStored && (
          <p role="status" className="coming-why">
            {whyNotListed(coming, company)}
          </p>
        )}
        <p>
          {day(as_of)} in New York. Each day below is last year’s announcement plus 364 days, never
          a date the company gave. It is usually right within a week, but a company can announce
          much earlier.
        </p>
        <Filters coming={coming} choices={choices} industry={industry} choose={choose}>
          {calls.length + withoutEstimate.length > 0 && (
            <a
              className="download"
              download={`coming-calls-${as_of}${choices.group ? `-${choices.group}` : ""}.csv`}
              href={csvAddress(asCsv(coming.weights, calls, withoutEstimate))}
            >
              Download this list as CSV
            </a>
          )}
        </Filters>
        {thisWeek && (
          <p className="coming-missing">
            <strong>{thisWeek}</strong>
          </p>
        )}
        {calls.length > 0 && (
          <p className="coming-missing">
            <strong>What is missing.</strong>{" "}
            {missing.length > 0
              ? missing.join(" ")
              : "Nothing: every last call here is read, its outlook is known, and there are past reactions."}
          </p>
        )}
        {calls.some(({ group }) => group === "watch") && (
          <p role="note">
            <strong>Signals for the watch group are not validated:</strong> they have not been
            tested against later share prices.
          </p>
        )}
      </div>
      {/* Always there, since a screen reader only announces what changes in it. */}
      <div role="status">
        {calls.length === 0 && (
          <p className="band notice">
            <Sentence
              text={
                coming.calls.length > 0
                  ? "No coming call fits these filters."
                  : nobodyExpected(coming, choices.group)
              }
            />
          </p>
        )}
      </div>
      <Index calls={calls} />
      {sectionsOf(calls).map(({ title, calls: own }) => (
        <section key={title} className="band coming-week" aria-label={title}>
          <h2>{title}</h2>
          {own.map((call) => (
            <ComingCard
              key={call.ticker}
              call={call}
              weights={coming.weights}
              headingId={headingOf(call.ticker)}
              isOpen={opened.includes(call.ticker)}
              toggle={() => toggle(call.ticker)}
              expectation={inShort(expectations, call)}
            >
              <ExpectationOf call={call} expectations={expectations} />
            </ComingCard>
          ))}
        </section>
      ))}
      <WithoutEstimate companies={withoutEstimate} />
      <PastExpectations
        expectations={expectations}
        coming={coming.calls}
        group={choices.group}
        industry={industry}
      />
      <div className="band coming-notes">
        <p>
          A company is listed from {days_ahead} days before its estimated day until it announces, or
          until {days_overdue} days after that day. The score adds the weights of the warnings that
          were new in the last call. At {flag_score} or more the call is flagged, and its score is
          red. It is not a price forecast and not investment advice.
        </p>
        <p>
          A reaction is the share’s own move over the days after an announcement, in percent. Moves
          over one and over two trading days do not compare.
        </p>
      </div>
    </>
  );
}

/** Who comes when, in short: in January the rows below fill many screens. */
function Index({ calls }: { calls: ComingCall[] }) {
  if (calls.length === 0) return null;
  return (
    <nav className="band coming-index" aria-label="Companies at a glance">
      <p>
        At a glance. Days estimated from last year, usually within a week. A reaction is the share’s
        own move
      </p>
      {calls.map(({ ticker, name, group, overdue, expected_on, last_call, past_reactions }) => (
        <a key={ticker} href={`#${headingOf(ticker)}`}>
          <span>
            <strong>
              {name}
              {group === "watch" && ", watch group"}
            </strong>{" "}
            <span className={last_call?.flagged ? "flagged" : undefined}>
              {scoreInShort(last_call)}
            </span>
          </span>{" "}
          <span>
            <span>{overdue ? NO_RELEASE : day(expected_on)}</span>
            {past_reactions[0] && (
              <>
                {" "}
                <span>{reactionInShort(past_reactions[0], last_call)}</span>
              </>
            )}
          </span>
        </a>
      ))}
    </nav>
  );
}

/** "Reaction -6.25%", with its days and its quarter where they are not the usual ones. */
function reactionInShort(past: PastReaction, last: ComingCall["last_call"]): string {
  return [
    `Reaction ${change(past.reaction)}`,
    ...(past.reaction_days === 1 ? [] : [daysInWords(past.reaction_days)]),
    ...(past.fiscal_quarter === last?.fiscal_quarter ? [] : [past.fiscal_quarter]),
  ].join(", ");
}

/** "Score 3, flagged, in doubt, outdated". */
function scoreInShort(call: ComingCall["last_call"]): string {
  if (call === null) return "Not known";
  if (call.state === "older_format") return STATES.older_format;
  if (call.caution_score === null) return "Not read";
  return [
    `Score ${call.caution_score}`,
    ...(call.flagged ? ["flagged"] : []),
    ...(call.doubt ? ["in doubt"] : []),
    ...(isOutdated(call) ? ["outdated"] : []),
  ].join(", ");
}

const headingOf = (ticker: string) => `coming-${ticker}`;

function Filters({
  coming,
  choices,
  industry,
  choose,
  children,
}: {
  coming: ComingCalls;
  choices: ComingChoices;
  industry: string | null;
  choose: Choose;
  children: ReactNode;
}) {
  const groups: [Group | null, string][] = [
    [null, "Both groups"],
    ...(Object.entries(GROUPS) as [Group, string][]),
  ];
  return (
    <div className="controls">
      <fieldset aria-label="Group">
        {groups.map(([group, name]) => (
          <button
            key={name}
            type="button"
            aria-pressed={group === choices.group}
            // The other group has other industries.
            onClick={() => group !== choices.group && choose({ group, industry: null })}
          >
            {name}
          </button>
        ))}
      </fieldset>
      <label>
        Industry
        <select
          value={industry ?? ""}
          onChange={(event) => choose({ industry: event.target.value || null })}
        >
          <option value="">All industries</option>
          {industriesOf(coming, choices).map((one) => (
            <option key={one} value={one}>
              {readable(one)}
            </option>
          ))}
        </select>
      </label>
      {children}
    </div>
  );
}

function WithoutEstimate({ companies }: { companies: ComingCompany[] }) {
  if (companies.length === 0) return null;
  return (
    <section className="band coming-week" aria-label="Without an estimate">
      <h2>Without an estimate</h2>
      <p>
        There is no estimated date for these, so they can announce on any day:{" "}
        {companies.map(({ name, ticker }) => `${name} (${ticker})`).join(", ")}.
      </p>
    </section>
  );
}
