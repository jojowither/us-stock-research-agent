import type { Line } from "../lead/releaseWords";

/** The first line large, the others below it. */
export function Lines({ lines: [first, ...rest] }: { lines: Line[] }) {
  return (
    <>
      {first !== undefined && <strong className="first">{wordsOf(first)}</strong>}
      {rest.map((line) => (
        <span key={wordsOf(line)} className={typeof line === "string" ? undefined : "stressed"}>
          {wordsOf(line)}
        </span>
      ))}
    </>
  );
}

const wordsOf = (line: Line) => (typeof line === "string" ? line : line.stressed);
