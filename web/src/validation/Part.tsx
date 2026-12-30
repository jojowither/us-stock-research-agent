import type { ReactNode } from "react";

/** A part of the report, folded until the reader wants it. `hint` says what is inside, with
 * whatever limits it, so that nothing is hidden without a word. */
export function Part({
  title,
  hint,
  open = false,
  id,
  children,
}: {
  title: string;
  hint: string;
  open?: boolean;
  id?: string;
  children: ReactNode;
}) {
  return (
    <details id={id} className="band part" open={open}>
      <summary>
        <h2>{title}</h2>
        <span>{hint}</span>
      </summary>
      {children}
    </details>
  );
}
