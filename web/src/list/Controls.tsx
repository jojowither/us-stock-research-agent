import type { Group } from "../api/api";
import type { Choices } from "../choices";
import { GROUPS } from "../words";
import "./controls.css";

export interface ControlsProps {
  choices: Choices;
  choose: (change: Partial<Choices>) => void;
}

/** What decides which data is asked for. It stands outside the data, so that it stays usable
 * while that loads and when it cannot be had. */
export function Controls({ choices, choose }: ControlsProps) {
  const choosePosition = (input: HTMLInputElement) => {
    // Empty for whatever is not a number; the API says what is out of range.
    const positionUsd = Number(input.value);
    if (input.value !== "" && positionUsd !== choices.positionUsd) choose({ positionUsd });
  };
  return (
    <div className="band controls">
      <fieldset aria-label="Group">
        {(Object.keys(GROUPS) as Group[]).map((group) => (
          <button
            key={group}
            type="button"
            aria-pressed={group === choices.group}
            onClick={() => choose({ group })}
          >
            {GROUPS[group]}
          </button>
        ))}
      </fieldset>
      <label>
        Position in USD, for the trading cost
        <input
          type="number"
          step={10_000}
          defaultValue={choices.positionUsd}
          onBlur={(event) => choosePosition(event.currentTarget)}
          onKeyDown={(event) => event.key === "Enter" && choosePosition(event.currentTarget)}
        />
      </label>
    </div>
  );
}
