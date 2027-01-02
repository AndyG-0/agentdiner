// Small pieces that several pages use.
import {type ReactNode, useState} from "react";
import {ApiError, type Schemas} from "../api/client";
import type {Said} from "../lib/hooks";
import {CODE_KINDS, EFFORTS, MODELS, type Tone as ToneName, runnerName, usageLimits} from "../lib/labels";
import {clock, since, span, until} from "../lib/time";

export const Tone = ({tone, children}: {tone: ToneName; children: ReactNode}) =>
  <span className={tone || undefined}>{children}</span>;

export const Risk = ({risk}: {risk: string | null | undefined}) => risk
  ? <Tone tone={({low: "good", medium: "warn", high: "bad"} as const)[risk] ?? ""}>{risk} risk</Tone> : null;

/** What sort of work it is. Nothing when the server doesn't know. */
export const Effort = ({effort}: {effort: Schemas["KnownEffort"] | undefined}) =>
  effort ? <span className="tag">{EFFORTS[effort]}</span> : null;

export const Note = ({said}: {said: Said}) =>
  <p className={said.bad ? "note error" : "note"} role="status">{said.text}</p>;

export const Count = ({n}: {n: number}) => (n ? <span className="count">{n}</span> : null);

export const Field = ({label, help, children}: {label: string; help?: string; children: ReactNode}) =>
  <label className="field"><span>{label}</span>{children}{help && <span className="quiet">{help}</span>}</label>;

/** The choices of a select for a task's model. */
export const ModelOptions = () =>
  <>{Object.entries(MODELS).map(([model, text]) => <option key={model} value={model}>{text}</option>)}</>;

/** The choice of a task's runner. Nothing while there is only the server, unless one is chosen: that can be undone. */
export function RunnerField({runners = [], value, disabled, onChange}: {
  runners?: Schemas["Runner"][]; value: string; disabled?: boolean; onChange: (name: string) => void;
}) {
  if (runners.length < 2 && !value) return null;
  const names = runners.map((r) => r.name);
  return (
    <Field label="Runner" help="A task for one runner waits while that one is off.">
      <select value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
        <option value="">Any</option>
        {(value && !names.includes(value) ? [...names, value] : names).map((n) => <option key={n} value={n}>{runnerName(n)}</option>)}
      </select>
    </Field>
  );
}

export const KindOptions = () => <>{CODE_KINDS.map((k) => <option key={k} value={k}>{EFFORTS[k]}</option>)}</>;

/** What to show while `nothing()` is true. */
export function Pending({query}: {query: {data: unknown; error: Error | null}}) {
  if (query.error instanceof ApiError && query.error.status > 0) return <p className="error">{query.error.message}</p>;
  return <p className="quiet">Loading…</p>;
}
/** The page has nothing (more) to show: no answer yet, or what it was about is gone. */
export const nothing = (query: {data: unknown; error: Error | null}) =>
  query.data === undefined || (query.error instanceof ApiError && query.error.status === 404);

/** A CLI's usage limits as bars. */
export function Limits({limits}: {limits: Schemas["Status"]["limits"]}) {
  return <div className="limits">
    {usageLimits(limits).map(({name, used, resets, seen, reset}) => reset ? (
      <div key={name} className="limit"><span>{name}: reset at {clock(resets)}, no reading since</span></div>
    ) : (
      <div key={name} className="limit">
        <span>{name}: {used}%</span>
        <span>{resets ? `${span(until(resets))} left` : "not started"}</span>
        <span className="quiet">{[resets && `resets ${clock(resets)}`, seen && `seen ${span(since(seen))} ago`].filter(Boolean).join(", ")}</span>
        <progress max={100} value={used} aria-label={name} />
      </div>
    ))}
  </div>;
}

const LIMIT = 10;
/** A list that starts with ten items. The items need keys. */
export function List({items, empty, limit = LIMIT}: {items: ReactNode[]; empty?: string; limit?: number}) {
  const [all, setAll] = useState(false);
  return (
    <ul className="list">
      {all ? items : items.slice(0, limit)}
      {!items.length && empty && <li className="empty">{empty}</li>}
      {items.length > limit && <li className="more">
        <button type="button" className="link" onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show all (${items.length})`}
        </button>
      </li>}
    </ul>
  );
}
