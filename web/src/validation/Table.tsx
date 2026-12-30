import type { ReactNode } from "react";

export interface TableColumn<Row> {
  name: string;
  cell: (row: Row) => ReactNode;
  /** Text wide enough to need a line length of its own. */
  long?: boolean;
}

/** A table that scrolls by itself when the window is narrower, with the first column in sight. The
 * keyboard can reach it, or nothing could scroll it there. */
export function Table<Row>({
  label,
  columns,
  rows,
}: {
  label: string;
  columns: TableColumn<Row>[];
  rows: Row[];
}) {
  return (
    // biome-ignore lint/a11y/noNoninteractiveTabindex: see above.
    <section className="table-scroll" aria-label={label} tabIndex={0}>
      <table>
        <thead>
          <tr>
            {columns.map(({ name, long }) => (
              <th key={name} scope="col" className={long ? "long" : undefined}>
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: a report never changes.
            <tr key={index}>
              {columns.map(({ name, cell, long }, at) =>
                at === 0 ? (
                  <th key={name} scope="row">
                    {cell(row)}
                  </th>
                ) : (
                  <td key={name} className={long ? "long" : undefined}>
                    {cell(row)}
                  </td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
