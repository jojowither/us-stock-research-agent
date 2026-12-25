import { useEffect, useRef } from "react";
import type { Group } from "../api/api";
import { type Choices, POSITION } from "../choices";
import { GROUPS } from "../words";
import "./controls.css";

export interface ControlsProps {
  choices: Choices;
  choose: (change: Partial<Choices>) => void;
}

/** What decides which data is asked for. It stands outside the data, so that it stays usable
 * while that loads and when it cannot be had. */
export function Controls({ choices, choose }: ControlsProps) {
  const position = useRef<HTMLInputElement>(null);
  // The field keeps what is being typed; "back" and "forward" change it from outside.
  useEffect(() => {
    if (position.current) position.current.value = String(choices.positionUsd);
  }, [choices.positionUsd]);
  const choosePosition = (input: HTMLInputElement) => {
    // Empty for whatever is not a number; the API says what is out of range.
    const positionUsd = Number(input.value);
    if (input.value !== "" && positionUsd !== choices.positionUsd) choose({ positionUsd });
  };
  // The other group has other Companies and industries.
  const chooseGroup = (group: Group) =>
    group !== choices.group && choose({ group, company: null, quarter: null, industry: null });
  return (
    <div className="band controls">
      <fieldset aria-label="Group">
        {(Object.keys(GROUPS) as Group[]).map((group) => (
          <button
            key={group}
            type="button"
            aria-pressed={group === choices.group}
            onClick={() => chooseGroup(group)}
          >
            {GROUPS[group]}
          </button>
        ))}
      </fieldset>
      <label>
        Position in USD, for the trading cost
        <input
          ref={position}
          type="number"
          min={POSITION.least}
          max={POSITION.most}
          step={10_000}
          defaultValue={choices.positionUsd}
          onBlur={(event) => choosePosition(event.currentTarget)}
          onKeyDown={(event) => event.key === "Enter" && choosePosition(event.currentTarget)}
        />
      </label>
    </div>
  );
}
