// The numbers of the Metrics page, as people read them.
import type {Colour, Column} from "../components/charts";
import type {Schemas} from "../api/client";

type Metrics = Schemas["Metrics"];

export const usd = (v: number) => `$${v.toLocaleString("en-US", v < 100
  ? {minimumFractionDigits: 2, maximumFractionDigits: 2} : {maximumFractionDigits: 0})}`;
export const compact = (v: number) => v.toLocaleString("en-US", v < 10000 ? {} : {notation: "compact", maximumFractionDigits: 1});
export const hours = (minutes: number) => (minutes < 60 ? `${Math.round(minutes)} min` : `${compact(Math.round(minutes / 6) / 10)} h`);
export const percent = (v: number | null) => (v === null ? "–" : `${Math.round(v * 100)}%`);
export const cost = (v: number | null) => (v === null ? "–" : usd(v));

/** "Up 2 from the 30 days before", for a number that has one to compare with. */
export function change(now: number | null, before: number | null | undefined, days: number, format: (v: number) => string): string {
  if (now === null || before === null || before === undefined) return "";
  const diff = now - before;
  return format(Math.abs(diff)) === format(0) ? `Same as the ${days} days before`
    : `${diff > 0 ? "Up" : "Down"} ${format(Math.abs(diff))} from the ${days} days before`;
}

export const FAMILIES: {name: string; colour: Colour}[] = [
  {name: "Opus", colour: "blue"}, {name: "Sonnet", colour: "orange"}, {name: "Haiku", colour: "aqua"},
  {name: "Fable", colour: "yellow"}, {name: "Other", colour: "pink"},
];
export const family = (model: string) => FAMILIES.find((f) => model.toLowerCase().includes(f.name.toLowerCase()))?.name ?? "Other";

export type Measure = "cost" | "output" | "runs";

const DAY = 86400000;
const noon = (day: string) => new Date(`${day}T12:00:00`);
const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const short = (d: Date) => d.toLocaleDateString([], {month: "short", day: "numeric"});

/** A column per day, or per 7 days if there are many. Only from the first day that has anything. `rows`: by day. */
export function dayColumns<T extends {day: string}>(rows: T[], days: number, today: string, parts: (rows: T[]) => Column["parts"]): Column[] {
  const first = rows[0]?.day;
  if (!first) return [];
  const size = days > 31 ? 7 : 1, end = noon(today).getTime();
  const count = Math.min(Math.ceil(days / size), Math.floor(Math.round((end - noon(first).getTime()) / DAY) / size) + 1);
  return Array.from({length: Math.max(1, count)}, (_, i) => {
    const last = new Date(noon(today)), start = new Date(last);
    last.setDate(last.getDate() - (count - 1 - i) * size);
    start.setTime(last.getTime());
    start.setDate(start.getDate() - size + 1);
    return {
      key: iso(start), tick: short(start), name: size > 1 ? `${short(start)} to ${short(last)}` : short(start),
      parts: parts(rows.filter((r) => r.day >= iso(start) && r.day <= iso(last))),
    };
  });
}

export function modelColumns({models, days}: Pick<Metrics, "models" | "days">, today: string, measure: Measure): Column[] {
  const used = FAMILIES.filter((f) => models.some((m) => family(m.model) === f.name));
  return dayColumns(models, days, today, (rows) => used.map((f) =>
    ({...f, value: rows.filter((m) => family(m.model) === f.name).reduce((sum, m) => sum + m[measure], 0)})));
}

/** The day it is at that time in the server's time zone. */
export const dayIn = (timezone: string, ms: number) => new Date(ms).toLocaleDateString("en-CA", {timeZone: timezone});
