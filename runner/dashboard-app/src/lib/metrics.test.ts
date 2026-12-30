import {expect, test} from "vitest";
import {ticks} from "../components/charts";
import {change, compact, family, modelColumns, usd} from "./metrics";

const row = (day: string, model: string, cost: number) => ({day, model, cost, output: 10, runs: 1});

test("a column per day from the first one with data, empty days too", () => {
  const models = [row("2026-03-06", "claude-opus-5", 2), row("2026-03-08", "claude-opus-4", 1), row("2026-03-08", "claude-haiku", 0.5)];
  const got = modelColumns({models, days: 30}, "2026-03-09", "cost"); // the clocks change on the 8th in the US
  expect(got.map((c) => c.key)).toEqual(["2026-03-06", "2026-03-07", "2026-03-08", "2026-03-09"]);
  expect(got.map((c) => c.parts.map((p) => p.value))).toEqual([[2, 0], [0, 0], [1, 0.5], [0, 0]]);
});

test("a long period has a column per week, and loses no day", () => {
  const models = [row("2026-01-05", "x", 1), row("2026-01-11", "x", 1), row("2026-01-12", "x", 1), row("2026-01-18", "x", 1)];
  const got = modelColumns({models, days: 90}, "2026-01-18", "cost");
  expect(got.map((c) => [c.key, c.parts[0]?.value])).toEqual([["2026-01-05", 2], ["2026-01-12", 2]]);
  expect(modelColumns({models: [row("2025-10-21", "x", 1)], days: 90}, "2026-01-18", "cost")
    .reduce((sum, c) => sum + (c.parts[0]?.value ?? 0), 0)).toBe(1);
});

test("numbers", () => {
  expect(ticks(0)).toEqual([0, 1]);
  expect(ticks(0.3)).toEqual([0, 0.1, 0.2, 0.3]);
  expect(ticks(3, true)).toEqual([0, 1, 2, 3]);
  expect(ticks(97).at(-1)).toBe(100);
  expect([usd(3), usd(1234.5), compact(1234567)]).toEqual(["$3.00", "$1,235", "1.2M"]);
  expect(change(5, 5, 7, compact)).toBe("Same as the 7 days before");
  expect(change(5, null, 7, compact)).toBe("");
  expect([family("claude-sonnet-5"), family("")]).toEqual(["Sonnet", "Other"]);
});
