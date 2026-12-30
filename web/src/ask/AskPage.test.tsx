import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { askQuestion } from "../api/api";
import { AskPage } from "./AskPage";

/** Answers each question with `reply`, and gives back the questions sent. */
function stubAsk(reply: () => Response | Promise<Response>): string[] {
  const questions: string[] = [];
  vi.stubGlobal("fetch", async (address: string, sent: RequestInit) => {
    expect([address, sent.method]).toEqual(["/ask", "POST"]);
    expect(new Headers(sent.headers).get("Content-Type")).toBe("application/json");
    questions.push(JSON.parse(String(sent.body)).question);
    return reply();
  });
  return questions;
}

const answered = (text: string, sources: string[] = []) =>
  Response.json({ answer: { text, facts: [] }, sources });

const field = () => screen.getByRole<HTMLInputElement>("textbox", { name: "Question" });
const button = () => screen.getByRole("button", { name: "Ask" });
function ask(question: string) {
  fireEvent.change(field(), { target: { value: question } });
  fireEvent.click(button());
}

test("an answer is shown with its sources, exactly as written", async () => {
  const text = "Revenue rose from US$391.0 billion\nto **US$416.2 billion**.";
  const questions = stubAsk(() => answered(text, ["AAA revenue FY2025: 416,161 USD"]));
  render(<AskPage />);
  ask("What was AAA's revenue?");

  const article = within(await screen.findByRole("article"));
  expect(questions).toEqual(["What was AAA's revenue?"]);
  expect(article.getByRole("heading", { level: 2 }).textContent).toBe("What was AAA's revenue?");
  expect(article.getByText(/Revenue rose/).textContent).toBe(text);
  expect(article.getAllByRole("listitem").map((source) => source.textContent)).toEqual([
    "AAA revenue FY2025: 416,161 USD",
  ]);
});

test("an answer without a source has no list of sources", async () => {
  stubAsk(() => answered("That is not available."));
  render(<AskPage />);
  ask("What?");
  await screen.findByRole("article");
  expect(screen.queryByText("Sources")).toBeNull();
});

test.each([
  [502, '{"detail": "the model request failed"}', "The model request failed."],
  [503, '{"detail": "no Companies are stored yet"}', "No Companies are stored yet."],
  [
    422,
    '{"detail": [{"loc": ["body", "question"], "msg": "too long"}]}',
    "The API refused the question: it is empty or too long.",
  ],
  [500, "Internal Server Error", "HTTP 500 with a body this page cannot read"],
  [200, "<html></html>", "HTTP 200 with a body this page cannot read"],
  [200, "{}", "HTTP 200 with a body this page cannot read"],
  [200, "null", "HTTP 200 with a body this page cannot read"],
])("HTTP %i with %s is explained", async (status, body, expected) => {
  const questions = stubAsk(() => new Response(body, { status }));
  render(<AskPage />);
  ask("What?");
  expect((await screen.findByRole("alert")).textContent).toContain(expected);
  // Asking again costs again, so only the reader does it.
  expect(questions).toHaveLength(1);
  expect(field().value).toBe("What?");
});

test("an API that is not running is explained", async () => {
  stubAsk(() => Promise.reject(new TypeError("Failed to fetch")));
  render(<AskPage />);
  ask("What?");
  const words = (await screen.findByRole("alert")).textContent;
  expect(words).toContain("The API cannot be reached.");
  // It looks the same as a connection lost after the question was sent.
  expect(words).toContain("The question may have been sent and have cost money all the same");
});

test("an answer may take three minutes, and no longer", async () => {
  const limit = vi.spyOn(AbortSignal, "timeout");
  stubAsk(() => answered("Yes."));
  await askQuestion("What?");
  expect(limit).toHaveBeenCalledWith(180_000);
  limit.mockRestore();
});

test("a question is sent once, however often it is clicked while it is on its way", async () => {
  let release = (_: Response) => {};
  const questions = stubAsk(
    () =>
      new Promise((resolve) => {
        release = resolve;
      }),
  );
  render(<AskPage />);
  fireEvent.change(field(), { target: { value: "What?" } });
  const form = field().form as HTMLFormElement;
  // In one act: the second comes before the page is drawn again.
  act(() => {
    form.requestSubmit();
    form.requestSubmit();
  });
  expect(screen.getByText(/Looking up filings and prices/)).toBeTruthy();
  expect(button().getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(button());
  expect(questions).toEqual(["What?"]);

  await act(async () => release(answered("Yes.")));
  expect(button().getAttribute("aria-disabled")).toBe("false");
  fireEvent.click(button());
  expect(questions).toHaveLength(2);
});

test("a blank question is not sent", () => {
  const questions = stubAsk(() => answered("Yes."));
  render(<AskPage />);
  ask("   ");
  expect(screen.getByRole("alert").textContent).toBe("Type a question first.");
  expect(questions).toEqual([]);
});

test("the page says before sending that a question costs money, and how long it may be", () => {
  render(<AskPage />);
  const described = field().getAttribute("aria-describedby")?.split(" ") ?? [];
  const words = described.map((id) => document.getElementById(id)?.textContent);
  expect(words).toEqual([
    "Every question sent costs money: an answer takes several calls to the model.",
    "0 of 1,000 characters",
  ]);
  expect(field().maxLength).toBe(1000);
});

test("an example fills the field and is not sent", () => {
  const questions = stubAsk(() => answered("Yes."));
  render(<AskPage />);
  const examples = within(screen.getByRole("group", { name: "Examples" })).getAllByRole("button");
  expect(examples).toHaveLength(3);
  for (const example of examples) {
    fireEvent.click(example);
    expect(field().value).toBe(example.textContent);
  }
  expect(questions).toEqual([]);
});

test("the page says that earnings calls have their own page", () => {
  render(<AskPage />);
  const words = screen.getByText(/Earnings calls are not covered here/);
  expect(within(words).getByRole("link").getAttribute("href")).toBe("/");
});
