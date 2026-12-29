import { usd } from "../amounts";
import type { ExpectedCall, ListedCall } from "../api/api";
import { daysInWords } from "../coming/ComingDetails";
import { resultAnswer } from "../lead/outlookResult";
import { epsInShort, expected, outlookSaid } from "../lead/releaseWords";
import { change, peersInWords } from "../words";
import { Entries, Note } from "./Entries";
import { CONFIDENCE, NEXT_OUTLOOK, RESULTS } from "./words";
import "./expectations.css";

/** The entry that counts beside what came. It gives no verdict: that is the reader's. */
export function WhatCame({ entries, call }: Pick<ExpectedCall, "entries" | "call">) {
  const counting = entries.find(({ standing }) => standing === "counts");
  const others = entries.filter((entry) => entry !== counting);
  const came = call && inWords(call);
  return (
    <>
      {!call && <p>No release is stored yet, so there is nothing to compare with.</p>}
      {!counting && <p>No entry counts for this call.</p>}
      {counting && (
        <>
          <table className="came">
            <thead>
              <tr>
                <th scope="col">
                  <span className="unseen">About</span>
                </th>
                <th scope="col">You expected</th>
                <th scope="col">What came</th>
              </tr>
            </thead>
            <tbody>
              <Row name="Results" expected={RESULTS[counting.results]} came={came?.results} />
              <Row
                name="New outlook"
                expected={NEXT_OUTLOOK[counting.next_outlook]}
                came={came?.outlook}
              />
              <Row name="Reaction" expected="Not asked" came={came?.reaction} />
            </tbody>
          </table>
          <p>How sure you were: {CONFIDENCE[counting.confidence].toLowerCase()}.</p>
          <Note text={counting.note} />
        </>
      )}
      {others.length > 0 && (
        <details className="other-entries">
          <summary>
            {others.length === 1 ? "1 entry" : `${others.length} entries`} that{" "}
            {others.length === 1 ? "does" : "do"} not count
          </summary>
          <Entries entries={others} isAnnounced={call !== null} />
        </details>
      )}
    </>
  );
}

function Row({ name, expected, came }: { name: string; expected: string; came?: string[] }) {
  return (
    <tr>
      <th scope="row">{name}</th>
      <td>{expected}</td>
      <td>
        {(came ?? ["Not known yet"]).map((line) => (
          <span key={line}>{line}</span>
        ))}
      </td>
    </tr>
  );
}

function inWords({
  release,
  published,
  state,
  group,
  outlook_result,
  eps_pair_basis,
  eps_pair_not_shown,
}: ListedCall) {
  const { revenue, next_quarter, refused } = release;
  const { reaction, reaction_vs_peers, reaction_days, reported_earlier } = published;
  const [reported, estimate, basis] = published.eps
    ? epsInShort(published.eps, eps_pair_basis, eps_pair_not_shown)
    : [];
  return {
    results: [
      // The answer alone: the call's own page gives both sides.
      `Against its own outlook: ${resultAnswer(outlook_result)}`,
      revenue ? `Revenue ${usd(revenue.value)}` : "Revenue not known",
      ...(reported && basis
        ? [`EPS ${reported}, ${estimate}`, basis]
        : ["EPS against the estimate not known"]),
    ],
    outlook: [
      ...outlookSaid(release, state === "read").words,
      ...expected(next_quarter, "next_quarter", refused),
    ],
    reaction:
      reaction == null
        ? ["Not known yet"]
        : [
            `${change(reaction)}${reaction_days ? ` over ${daysInWords(reaction_days)}` : ""}`,
            reaction_vs_peers == null
              ? `Against ${group === "watch" ? "the group" : "its peers"} not known`
              : `${change(reaction_vs_peers)} against ${peersInWords(published)}`,
            ...(reported_earlier
              ? ["The results were out a day or more before, so it may miss the first move"]
              : []),
          ],
  };
}
