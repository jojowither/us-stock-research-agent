import type { ReactNode } from "react";

/** A part of the report, folded until the reader wants it. `hint` says what is inside, with
 * whatever limits it, so that nothing is hidden without a word. */
export function Part({
  title,
  hint,
  open = false,
  children,
}: {
  title: string;
  hint: string;
  open?: boolean;
  children: ReactNode;
}) {
  return (
    <details className="band part" open={open}>
      <summary>
        <h2>{title}</h2>
        <span>{hint}</span>
      </summary>
      {children}
    </details>
  );
}
