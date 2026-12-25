import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { App } from "./App";
import { listedCall, listing } from "./testing/invented";
import { problem, stubApi as stubEveryPath } from "./testing/stubApi";

/** Answers the list; what the lead story asks for itself stays on its way (LeadStory.test.tsx). */
const stubApi: typeof stubEveryPath = (reply) =>
  stubEveryPath((path, query) =>
    path === "/signals/calls" ? reply(path, query) : new Promise(() => {}),
  );

const oneHeading = () => screen.getByRole("heading", { level: 1 }).textContent;
const position = () => screen.getByRole<HTMLInputElement>("spinbutton", { name: /Position/ });
function enterPosition(value: number) {
  position().focus();
  fireEvent.change(position(), { target: { value } });
  fireEvent.keyDown(position(), { key: "Enter" });
}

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
      ["Latest calls", "/"],
      ["Coming calls", "/?page=coming"],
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
  expect(oneHeading()).toBe("Earnings signals");
});

test("when the database cannot be reached the page says what to start", async () => {
  stubApi(() => problem(503, "is it running? Start it with `docker compose up -d`"));
  render(<App />);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toBe("Is it running? Start it with docker compose up -d.");
  expect(alert.querySelector("code")?.textContent).toBe("docker compose up -d");
  expect(oneHeading()).toBe("Earnings signals");
});

test("the lead story and the list get the group's calls", async () => {
  const asked = stubApi(() => listing({ calls: [listedCall({ name: "Northlight Nuclear" })] }));
  render(<App />);
  expect(await screen.findByRole("region", { name: /Northlight Nuclear/ })).toBeTruthy();
  expect(oneHeading()).toBe("No warning in this call");
  expect(screen.getByRole("region", { name: "All calls" })).toBeTruthy();
  // Every read quarter is only asked for when somebody wants to see it.
  expect(asked.filter((address) => address.startsWith("/signals/calls?"))).toEqual([
    "/signals/calls?group=validation&position_usd=1000000&quarters=newest",
    "/signals/calls?group=validation&position_usd=1000000&quarters=flagged",
  ]);
});

test("without any call there is no lead story, and the rest stands", async () => {
  stubApi(() => listing({ calls: [] }));
  render(<App />);
  expect(await screen.findByText("No call is stored here yet.")).toBeTruthy();
  expect(oneHeading()).toBe("Earnings signals");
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

test("a position that fails keeps the page and its focus, so that it can be corrected", async () => {
  stubApi((_, query) =>
    query.get("position_usd") === "5"
      ? Response.json(
          { detail: [{ loc: ["query", "position_usd"], msg: "Input should be at least 10000" }] },
          { status: 422 },
        )
      : listing(),
  );
  render(<App />);
  await screen.findByRole("region", { name: "All calls" });
  const input = position();
  enterPosition(5);
  expect((await screen.findByRole("alert")).textContent).toBe(
    "The API does not accept this choice (position usd: input should be at least 10000). What follows is from before this choice.",
  );
  expect(screen.getByRole("region", { name: "All calls" })).toBeTruthy();
  expect(document.activeElement).toBe(input);

  enterPosition(20_000);
  await vi.waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

test("the choices can be changed when the first answer failed", async () => {
  stubApi((_, query) =>
    query.get("group") === "watch" ? listing({ group: "watch" }) : problem(503, "no data"),
  );
  render(<App />);
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Watch group" }));
  expect(await screen.findByRole("region", { name: "All calls" })).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("while another group loads the page says so and marks the old one as busy", async () => {
  stubApi((_, query) => (query.get("group") === "watch" ? new Promise(() => {}) : listing()));
  render(<App />);
  const list = await screen.findByRole("region", { name: "All calls" });
  expect(screen.queryByRole("status")).toBeNull();
  expect(list.closest("[aria-busy=true]")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Watch group" }));
  expect(screen.getByRole("status").textContent).toBe("Loading the calls.");
  expect(list.closest("[aria-busy=true]")).not.toBeNull();
});
