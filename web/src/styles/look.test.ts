import { expect, test } from "vitest";
import page from "../../index.html?raw";
import tokens from "./tokens.css?raw";

const styles = import.meta.glob<string>("../**/*.css", {
  query: "?raw",
  import: "default",
  eager: true,
});

function luminance(name: string): number {
  const hex = tokens.match(new RegExp(`--${name}: #([0-9a-f]{6});`))?.[1];
  if (hex === undefined) throw new Error(`no colour --${name}`);
  const channel = (start: number) => {
    const value = Number.parseInt(hex.slice(start, start + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(0) + 0.7152 * channel(2) + 0.0722 * channel(4);
}

test.each([
  ["text", "ground"],
  ["soft", "ground"],
  ["quiet", "ground"],
  ["warning", "ground"],
  ["light-text", "light-ground"],
  ["light-quiet", "light-ground"],
  ["light-warning", "light-ground"],
  ["last-text", "last-ground"],
])("%s on %s has a contrast of at least 4.5 to 1", (text, ground) => {
  const [dark, light] = [luminance(text), luminance(ground)].sort((a, b) => a - b) as [
    number,
    number,
  ];
  expect((light + 0.05) / (dark + 0.05)).toBeGreaterThanOrEqual(4.5);
});

test("neither the page nor its styles name an outside address", () => {
  expect(Object.keys(styles).length).toBeGreaterThan(3);
  for (const text of [page, ...Object.values(styles)]) expect(text).not.toMatch(/\/\/\w/);
});
