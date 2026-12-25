import { render, screen, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { App } from "./App";
import { listedCall, listing } from "./testing/invented";
import { problem, stubApi } from "./testing/stubApi";

test("the masthead has the time in Taiwan and the pages that are still in Streamlit", () => {
  vi.useFakeTimers({ now: new Date("2027-01-28T13:00:00Z") });
  try {
    stubApi(() => new Promise(() => {}));
    render(<App />);
    expect(screen.getByRole("banner").textContent).toContain(
      "Thursday 28 January 2027, 21:00 in Taiwan",
    );
    const links = within(screen.getByRole("navigation")).getAllByRole("link");
    expect(links.map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
      ["Ask a question", "http://localhost:8501/"],
      ["Validation", "http://localhost:8501/validation"],
    ]);
  } finally {
    vi.useRealTimers();
  }
});

test("while the calls load the page says so", () => {
  stubApi(() => new Promise(() => {}));
  render(<App />);
  expect(screen.getByRole("status").textContent).toBe("Loading the calls.");
});

test("when the database cannot be reached the page says what to start", async () => {
  stubApi(() => problem(503, "is it running? Start it with `docker compose up -d`"));
  render(<App />);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toBe("Is it running? Start it with docker compose up -d.");
  expect(alert.querySelector("code")?.textContent).toBe("docker compose up -d");
});

test("the lead story and the list get the group's calls", async () => {
  const asked = stubApi(() => listing({ calls: [listedCall({ name: "Northlight Nuclear" })] }));
  render(<App />);
  expect((await screen.findByRole("heading", { level: 1 })).textContent).toContain(
    "Northlight Nuclear",
  );
  expect(screen.getByRole("region", { name: "All calls" })).toBeTruthy();
  expect(asked).toEqual(["/signals/calls?group=validation&position_usd=1000000"]);
});

test("without any call there is no lead story, and the rest stands", async () => {
  stubApi(() => listing({ calls: [] }));
  render(<App />);
  expect(await screen.findByText("No call is stored here yet.")).toBeTruthy();
  expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  expect(screen.getByRole("region", { name: "What the number means" })).toBeTruthy();
});

test("the last section takes the weights and the threshold from the API", async () => {
  stubApi(() => listing({ weights: { guidance_cut: 7, cautious_tone: 4 }, flag_score: 9 }));
  render(<App />);
  const section = await screen.findByRole("region", { name: "What the number means" });
  const terms = [...section.querySelectorAll("dl > div")].map((term) => term.textContent);
  expect(terms).toEqual(["Guidance cut7", "Cautious tone4"]);
  expect(section.textContent).toContain("flagged at 9 or more");
  expect(section.textContent).toContain("not a price forecast and not investment advice");
});
