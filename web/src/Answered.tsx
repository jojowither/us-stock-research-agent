import type { ReactNode } from "react";
import type { Answer, Path, Problem, Ready } from "./api/api";
import { Sentence } from "./Sentence";

/** `children` of an answer from the API once it is there; until then that it is loading, or
 * what went wrong and what to do. Data that a new query replaces stays, with a note that the new
 * one is on its way or why it failed. */
export function Answered<P extends Path>({
  answer,
  loading,
  children,
}: {
  answer: Answer<P>;
  /** What is on its way, as a sentence: "Loading the calls." */
  loading: string;
  children: (ready: Ready<P>) => ReactNode;
}) {
  if (answer.state === "loading") {
    return (
      <p className="band notice" role="status">
        {loading}
      </p>
    );
  }
  if (answer.state === "failed") return <Failure problem={answer.problem} />;
  return (
    <>
      {answer.stale && (
        <p className="band under-way" role="status">
          {loading}
        </p>
      )}
      {answer.problem && (
        <Failure problem={answer.problem} after=" What follows is from before this choice." />
      )}
      <div aria-busy={answer.stale}>{children(answer)}</div>
    </>
  );
}

function Failure({ problem, after = "" }: { problem: Problem; after?: string }) {
  return (
    <p className="band notice" role="alert">
      <Sentence text={problem.text + after} />
    </p>
  );
}
