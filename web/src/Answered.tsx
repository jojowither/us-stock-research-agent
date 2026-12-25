import type { ReactNode } from "react";
import type { Answer, Path, Ready } from "./api/api";
import { Sentence } from "./Sentence";

/** `children` of an answer from the API once it is there; until then that it is loading, or
 * what went wrong and what to do. */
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
  if (answer.state === "failed") {
    return (
      <p className="band notice" role="alert">
        <Sentence text={answer.problem.text} />
      </p>
    );
  }
  return <div aria-busy={answer.stale}>{children(answer)}</div>;
}
