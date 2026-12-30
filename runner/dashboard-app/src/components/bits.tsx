// Small pieces that several pages use.
import {type ReactNode, useState} from "react";
import {ApiError, type Schemas} from "../api/client";
import type {Said} from "../lib/hooks";
import {EFFORTS, MODELS, type Tone as ToneName} from "../lib/labels";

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

/** What to show while `nothing()` is true. */
export function Pending({query}: {query: {data: unknown; error: Error | null}}) {
  if (query.error instanceof ApiError && query.error.status > 0) return <p className="error">{query.error.message}</p>;
  return <p className="quiet">Loading…</p>;
}
/** The page has nothing (more) to show: no answer yet, or what it was about is gone. */
export const nothing = (query: {data: unknown; error: Error | null}) =>
  query.data === undefined || (query.error instanceof ApiError && query.error.status === 404);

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
