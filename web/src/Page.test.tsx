import { render, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { Page } from "./Page";
import { stubApi } from "./testing/stubApi";

test.each([
  ["/", "Latest calls", "Earnings signals"],
  ["/?page=coming", "Coming calls", "Coming calls"],
  ["/?page=validation", "Validation", "Do the signals improve on the published numbers?"],
  ["/?page=ask", "Ask a question", "Ask a question"],
])("%s opens a page of its own, which the masthead marks", (address, name, heading) => {
  window.history.replaceState(null, "", address);
  stubApi(() => new Promise(() => {}));
  render(<Page />);
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(heading);
  const links = within(screen.getByRole("navigation"));
  expect(links.getByRole("link", { current: "page" }).textContent).toBe(name);
  expect(links.getByRole("link", { name }).getAttribute("href")).toBe(address);
});
