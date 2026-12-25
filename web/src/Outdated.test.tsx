import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { App } from "./App";
import { Outdated } from "./Outdated";
import { listedCall, listing, milestoneDelay } from "./testing/invented";
import { stubApi } from "./testing/stubApi";

test("an answer of another version gives a message, not a blank page", async () => {
  // React reports the caught error there too.
  vi.spyOn(console, "error").mockImplementation(() => {});
  const { weights: _, ...older } = listing({ calls: [listedCall({ signals: [milestoneDelay] })] });
  stubApi(() => older);
  render(
    <Outdated>
      <App />
    </Outdated>,
  );
  expect((await screen.findByRole("alert")).textContent).toContain("different versions");
});
