import type { ValidationReport } from "../api/api";
import { Part } from "./Part";
import { mainOf } from "./words";

/** How every decision and figure is made. tests/test_shared_web_files.py compares the numbers with
 * those of the code. */
export function Definitions({ report }: { report: ValidationReport }) {
  const { days } = mainOf(report);
  return (
    <Part title="Fixed definitions" hint="What each rule, check and cost is">
      <ul className="definitions">
        <li>
          <strong>Which calls count:</strong> calls of the validation group announced from{" "}
          {report.announced_from} on, after the model’s knowledge cutoff, so it cannot remember what
          the shares did.
        </li>
        <li>
          <strong>Entry:</strong> the close of the first trading day after the announcement’s date
          in US Eastern time.
        </li>
        <li>
          <strong>In time:</strong> the call was read before 16:00 US Eastern time on the entry day.
          A later reading never replaces an earlier one that counts.
        </li>
        <li>
          <strong>Return:</strong> the share’s price change minus the average change of the other
          companies in its industry over the same trading days.
          {days !== undefined && ` The main measure is ${days} trading days.`}
        </li>
        <li>
          <strong>Fed or inflation weeks:</strong> calls with a Fed decision or a consumer price
          report between the announcement and the end of the main measure. The others are quiet.
        </li>
        <li>
          <strong>Published numbers</strong> (the baseline): avoids a call when at least two of
          these three warn: the company’s own earnings per share below the low end of the outlook it
          gave one quarter before, an outlook lowered in the earnings release, and a share that did
          worse than its peers from the last close before the announcement to the entry. Earnings
          that cannot be compared, for example because the company gave no such outlook, are no
          warning; the notes count each reason. That reaction is never counted as a result. Up to
          2026-12-28 the first of the three was the outside source’s figure below the analysts’
          estimate, so only calls announced after that day are an honest test.
        </li>
        <li>
          <strong>Earnings per share on one basis:</strong> GAAP is the official US accounting.
          Non-GAAP is the company’s own version, which leaves out some costs, often the shares it
          pays its employees with, and so is usually higher. Which of the two a figure is, is its
          basis. Only figures on one basis can be compared: otherwise a difference may come from the
          accounting alone.
        </li>
        <li>
          <strong>Signals only:</strong> avoids a call with a score of 2 or more. The score adds up
          the signals that are new in the call: guidance cut 3, customer delay 2, milestone delay 2,
          funding pressure 2, cautious tone 1.
        </li>
        <li>
          <strong>Numbers + signals:</strong> avoids a call that either of the two avoids.
        </li>
        <li>
          <strong>Checks:</strong> the reaction-only baseline avoids a call when the share did worse
          than its peers from the last close before the announcement to the entry. Without
          announcing peers leaves out those that announced from the announcement to the exit day.
          Beta is measured on daily returns over the 120 trading days before the announcement.
          New-period outlook looks at a release that compares no outlook with an earlier one: it
          warns when the middle of the outlook for the next quarter’s revenue is below the revenue
          just reported, which can be the season alone. A release without any outlook, or without
          one for the next quarter’s revenue, is no warning. An outlook more than 40% above or below
          the quarter just reported is not compared, since the scope has probably changed, for
          example by a merger; the notes name the call. The analysts’ estimate replaces the first of
          the three warnings by the outside source’s earnings per share below its estimate, only
          when the company’s own releases show both to be on its non-GAAP basis; otherwise it is no
          warning. A call that a check cannot measure, or for which a figure it needs is not known,
          is left out of that check only.
        </li>
        <li>
          <strong>Trading cost</strong> of buying and selling one share position: 0.05% plus twice
          the daily volatility times the square root of the position divided by the daily dollar
          volume, both from the 20 trading days before the announcement.
        </li>
        <li>
          <strong>Fixed in advance:</strong> the score’s weights and threshold were set before any
          result was seen. The checks were not: they came after a first result, and the one with the
          analysts’ estimate on 2026-12-28.
        </li>
      </ul>
    </Part>
  );
}
