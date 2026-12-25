import { act, renderHook } from "@testing-library/react";
import { expect, test } from "vitest";
import { addressOf, type Choices, choicesIn, useChoices } from "./choices";

const atFirst: Choices = {
  group: "validation",
  positionUsd: 1_000_000,
  company: null,
  industry: null,
  since: null,
  unreadOnly: false,
};

test("every choice stands in the address, and one that was not made does not", () => {
  const all: Choices = {
    group: "watch",
    positionUsd: 250_000,
    company: "KAT",
    industry: "evtol",
    since: "2027-01-26",
    unreadOnly: true,
  };
  const address =
    "/?group=watch&position=250000&company=KAT&industry=evtol&since=2027-01-26&unread=1";
  expect(addressOf(all)).toBe(address);
  expect(choicesIn(address.slice(1))).toEqual(all);
  expect(addressOf(atFirst)).toBe("/");
  expect(choicesIn("")).toEqual(atFirst);
});

test.each([
  "?group=none",
  "?group=toString",
  "?position=abc",
  "?position=",
  "?position=9999",
  "?position=10000001",
  "?position=20000.5",
  "?company=",
  "?industry=",
  "?since=yesterday",
  "?since=2027-02-30",
  "?unread=maybe",
  "?something=else",
])("%s counts as nothing chosen", (search) => {
  expect(choicesIn(search)).toEqual(atFirst);
});

test("back and forward change the choices", async () => {
  const { result } = renderHook(useChoices);
  const steps = window.history.length;
  act(() => result.current[1]({ company: "ONE" }));
  act(() => result.current[1]({ company: "TWO" }));
  expect(window.location.search).toBe("?company=TWO");
  expect(window.history.length).toBe(steps + 2);

  const moved = () => new Promise((done) => addEventListener("popstate", done, { once: true }));
  await act(async () => {
    const back = moved();
    window.history.back();
    await back;
  });
  expect(result.current[0].company).toBe("ONE");
  await act(async () => {
    const forward = moved();
    window.history.forward();
    await forward;
  });
  expect(result.current[0].company).toBe("TWO");
});

test("only a Company or a group adds a step to the history", () => {
  const { result } = renderHook(useChoices);
  const steps = window.history.length;
  act(() => result.current[1]({ since: "0002-01-26" }));
  act(() => result.current[1]({ since: "2027-01-26" }));
  act(() => result.current[1]({ industry: "evtol", unreadOnly: true, positionUsd: 20_000 }));
  expect(window.history.length).toBe(steps);
  expect(result.current[0]).toEqual({
    ...atFirst,
    since: "2027-01-26",
    industry: "evtol",
    unreadOnly: true,
    positionUsd: 20_000,
  });

  act(() => result.current[1]({ group: "watch" }));
  expect(window.history.length).toBe(steps + 1);
  act(() => result.current[1]({ group: "watch" }));
  expect(window.history.length).toBe(steps + 1);
});
