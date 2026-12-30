// The charts of the Metrics page: SVG, drawn at the width there is. Each works with a mouse, a finger and the arrow keys,
// and has its numbers as a table too.
import {type KeyboardEvent, type PointerEvent, type ReactNode, useEffect, useId, useRef, useState} from "react";

export type Colour = "blue" | "orange" | "aqua" | "yellow" | "pink" | "violet" | "rose" | "grey";
export type Part = {name: string; colour: Colour; value: number};
type Format = (value: number) => string;

const sumOf = (parts: Part[]) => parts.reduce((sum, p) => sum + p.value, 0);

const LEFT = 44, RIGHT = 8, TOP = 12, HEIGHT = 170, FOOT = 22;

/** The width of an element, and its new one when it changes. */
function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  useEffect(() => {
    if (!ref.current || typeof ResizeObserver === "undefined") return;
    const seen = new ResizeObserver(([entry]) => entry && entry.contentRect.width > 0 && setWidth(entry.contentRect.width));
    seen.observe(ref.current);
    return () => seen.disconnect();
  }, []);
  return [ref, width] as const;
}

/** Round numbers from 0 to at least `max`. */
export function ticks(max: number, whole = false): number[] {
  if (!(max > 0)) return [0, 1];
  const rough = max / 4, size = 10 ** Math.floor(Math.log10(rough));
  let step = ([1, 2, 5].find((n) => n * size >= rough * 0.999) ?? 10) * size;
  if (whole) step = Math.max(1, Math.round(step));
  return Array.from({length: Math.ceil(max / step - 1e-9) + 1}, (_, i) => Number((i * step).toPrecision(6)));
}

const Key = ({colour, line}: {colour: Colour; line?: boolean}) => (
  <svg width="12" height="10" aria-hidden="true">
    <rect className={`mark c-${colour}`} y={line ? 4 : 0} width={line ? 12 : 10} height={line ? 2 : 10} rx={line ? 1 : 2} />
  </svg>
);

export function Table({head, rows, label}: {head: string[]; rows: ReactNode[][]; label: string}) {
  return (
    <div className="scroll">
      <table aria-label={label}>
        <thead><tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

/** A chart with its title, legend, and the switch to its table. */
export function Figure({title, note, legend = [], line, table, children}: {
  title: string; note?: ReactNode; legend?: {name: string; colour: Colour}[]; line?: boolean;
  table: {head: string[]; rows: ReactNode[][]}; children: ReactNode;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <section className="card">
      <div className="figure-head">
        <h2>{title}</h2>
        <button type="button" className="link" aria-pressed={asTable} aria-label={`Show as table: ${title}`}
          onClick={() => setAsTable(!asTable)}>{asTable ? "Show the chart" : "Show as table"}</button>
      </div>
      {note && <p className="quiet">{note}</p>}
      {asTable ? <Table label={title} {...table} /> : <>
        {legend.length > 1 && <ul className="legend">
          {legend.map((l) => <li key={l.name}><Key colour={l.colour} line={line} />{l.name}</li>)}
        </ul>}
        {children}
      </>}
    </section>
  );
}

function Tip({x, width, title, children}: {x: number; width: number; title: string; children: ReactNode}) {
  // React sets this through the DOM, which the page's CSP allows; a style attribute in HTML it doesn't.
  const side = x < width / 2 ? {left: x + 12} : {right: width - x + 12};
  return <div className="tip" style={side}><div className="quiet">{title}</div>{children}</div>;
}
const TipRow = ({name, value, colour}: {name: string; value: string; colour?: Colour}) =>
  <p><b>{value}</b><span>{colour && <Key colour={colour} line />}{name}</span></p>;

/** Which of `count` things is pointed at, by pointer or keyboard. `nearest` gives the one at an x. */
function usePointed(count: number, nearest: (x: number) => number) {
  const [at, setAt] = useState<number | null>(null);
  const point = (e: PointerEvent<SVGSVGElement>) => setAt(nearest(e.clientX - e.currentTarget.getBoundingClientRect().left));
  const on = {
    tabIndex: 0,
    onPointerMove: point,
    onPointerDown: point,
    onPointerLeave: (e: PointerEvent) => { if (e.pointerType === "mouse") setAt(null); },
    onFocus: () => setAt((old) => old ?? count - 1),
    onBlur: () => setAt(null),
    onKeyDown: (e: KeyboardEvent) => {
      const step = {ArrowLeft: -1, ArrowRight: 1}[e.key];
      if (e.key === "Escape") setAt(null);
      if (!step) return;
      e.preventDefault();
      setAt((old) => Math.min(count - 1, Math.max(0, (old ?? count) + step)));
    },
  };
  return [at !== null && at < count ? at : null, on] as const;
}

function Grid({steps, y, width, format}: {steps: number[]; y: (v: number) => number; width: number; format: Format}) {
  return <>{steps.map((v) => (
    <g key={v}>
      <line className="rule" x1={LEFT} x2={width - RIGHT} y1={y(v)} y2={y(v)} />
      <text x={LEFT - 8} y={y(v) + 4} textAnchor="end">{format(v)}</text>
    </g>
  ))}</>;
}

/** A column from `y`, with its top rounded if it is the end of the data. */
function bar(x: number, y: number, w: number, h: number, round: boolean): string {
  const r = round ? Math.min(4, w / 2, h) : 0;
  return `M${x} ${y + h}V${y + r}q0 ${-r} ${r} ${-r}h${w - 2 * r}q${r} 0 ${r} ${r}V${y + h}z`;
}

export type Column = {key: string; name: string; tick: string; parts: Part[]; more?: {name: string; value: string}[]};

/** Columns over time, stacked if they have several parts. */
export function Columns({label, columns, format, axis = format, whole}: {
  label: string; columns: Column[]; format: Format; axis?: Format; whole?: boolean;
}) {
  const [ref, width] = useWidth();
  const total = (c: Column) => sumOf(c.parts);
  const steps = ticks(Math.max(0, ...columns.map(total)), whole);
  const top = steps.at(-1) ?? 1, slot = (width - LEFT - RIGHT) / Math.max(1, columns.length);
  const y = (v: number) => TOP + HEIGHT * (1 - v / top);
  const w = Math.max(1, Math.min(24, slot - 2, slot * 0.75));
  const [at, on] = usePointed(columns.length, (x) => Math.min(columns.length - 1, Math.max(0, Math.floor((x - LEFT) / slot))));
  const every = Math.ceil(64 / slot); // columns per date, so that dates don't touch
  const shown = at === null ? undefined : columns[at];
  return (
    <div className="plot" ref={ref}>
      <svg height={TOP + HEIGHT + FOOT} role="img" aria-label={label} {...on}>
        <Grid steps={steps} y={y} width={width} format={axis} />
        {columns.map((c, i) => {
          const parts = c.parts.filter((p) => p.value > 0), x = LEFT + slot * i + (slot - w) / 2;
          let sum = 0;
          return (
            <g key={c.key} className={at !== null && at !== i ? "dim" : undefined}>
              {parts.map((p, j) => {
                const from = y(sum), to = y(sum += p.value), gap = j > 0 && from - to > 3 ? 2 : 0;
                return <path key={p.name} className={`mark c-${p.colour}`}
                  d={bar(x, to, w, Math.max(0.5, from - to - gap), j === parts.length - 1)} />;
              })}
            </g>
          );
        })}
        {columns.map((c, i) => (columns.length - 1 - i) % every === 0 && LEFT + slot * (i + 0.5) > LEFT + 14 && (
          <text key={c.key} x={Math.min(LEFT + slot * (i + 0.5), width - 20)} y={TOP + HEIGHT + 17} textAnchor="middle">{c.tick}</text>
        ))}
      </svg>
      {shown && at !== null && (
        <Tip x={LEFT + slot * (at + 0.5)} width={width} title={shown.name}>
          {shown.parts.filter((p) => p.value > 0 || shown.parts.length === 1).map((p) => (
            <TipRow key={p.name} name={p.name} value={format(p.value)} colour={shown.parts.length > 1 ? p.colour : undefined} />
          ))}
          {shown.parts.length > 1 && <TipRow name="Total" value={format(total(shown))} />}
          {shown.more?.map((m) => <TipRow key={m.name} {...m} />)}
        </Tip>
      )}
    </div>
  );
}

export type Line = {key: string; name: string; main: boolean; points: {x: number; y: number}[]};

/** Lines from 0 to 1 over the hours of a week. The main one is coloured, the others are for comparison. */
export function WeekLines({label, lines, band}: {label: string; lines: Line[]; band: number}) {
  const [ref, width] = useWidth();
  const clip = useId();
  const HOURS = 168, right = width < 480 ? RIGHT : 60;
  const x = (h: number) => LEFT + (width - LEFT - right) * (h / HOURS), y = (v: number) => TOP + HEIGHT * (1 - v);
  const [at, on] = usePointed(HOURS / 4 + 1, (px) =>
    Math.min(HOURS / 4, Math.max(0, Math.round(((px - LEFT) / (width - LEFT - right)) * (HOURS / 4)))));
  const hour = (at ?? 0) * 4;
  // What was used at that time: the last reading before it. Nothing after the last one, as nobody knows.
  const value = (l: Line) => {
    const i = l.points.findLastIndex((p) => p.x <= hour + 2);
    const known = l.points[i];
    return known && (i < l.points.length - 1 || hour - known.x <= 4) ? known.y : undefined;
  };
  const main = lines.find((l) => l.main), end = main?.points.at(-1);
  return (
    <div className="plot" ref={ref}>
      <svg height={TOP + HEIGHT + FOOT} role="img" aria-label={label} {...on}>
        <clipPath id={clip}><rect x={LEFT} y={0} width={width - LEFT - right} height={TOP + HEIGHT + 4} /></clipPath>
        {band > 0 && <rect className="band" x={x(HOURS - band)} y={TOP} width={x(HOURS) - x(HOURS - band)} height={HEIGHT} />}
        <Grid steps={[0, 0.25, 0.5, 0.75, 1]} y={y} width={width - right + RIGHT} format={(v) => `${Math.round(v * 100)}%`} />
        <g clipPath={`url(#${clip})`}>
          {[...lines].sort((a, b) => Number(a.main) - Number(b.main)).map((l) => (
            <path key={l.key} className={`line ${l.main ? "c-blue" : "c-grey dim"}`}
              d={l.points.map((p, i) => `${i ? "L" : "M"}${x(p.x).toFixed(1)} ${y(p.y).toFixed(1)}`).join("")} />
          ))}
        </g>
        {end && <circle className="ring c-blue" cx={x(end.x)} cy={y(end.y)} r={4} />}
        {end && width >= 480 && <text className="end" x={x(end.x) + 9} y={y(end.y) + 4}>{Math.round(end.y * 100)}%</text>}
        {at !== null && <line className="cross" x1={x(hour)} x2={x(hour)} y1={TOP} y2={TOP + HEIGHT} />}
        {[0, 1, 2, 3, 4, 5, 6].map((d) => (
          <text key={d} x={x(d * 24 + 12)} y={TOP + HEIGHT + 17} textAnchor="middle">{width < 480 ? d + 1 : `Day ${d + 1}`}</text>
        ))}
      </svg>
      {at !== null && (
        <Tip x={x(hour)} width={width} title={`Day ${Math.min(7, Math.floor(hour / 24) + 1)}, ${hour} h after the reset`}>
          {lines.map((l) => {
            const v = value(l);
            return v === undefined ? null
              : <TipRow key={l.key} name={l.name} value={`${Math.round(v * 100)}%`} colour={l.main ? "blue" : "grey"} />;
          })}
          {lines.every((l) => value(l) === undefined) && <p>Nothing reported</p>}
        </Tip>
      )}
    </div>
  );
}

export type Row = {key: string; name: string; parts: Part[]; more?: {name: string; value: string}[]};

/** One horizontal bar per row, in parts, all on one scale. */
export function Bars({rows, format = String}: {rows: Row[]; format?: Format}) {
  const max = Math.max(1, ...rows.map((r) => sumOf(r.parts)));
  return <div className="rows">{rows.map((r) => <Bar key={r.key} row={r} max={max} format={format} />)}</div>;
}

function Bar({row: {name, parts, more}, max, format}: {row: Row; max: number; format: Format}) {
  const [ref, width] = useWidth();
  const [at, on] = usePointed(1, () => 0);
  const some = parts.filter((p) => p.value > 0);
  const said = some.map((p) => `${p.name} ${format(p.value)}`).join(", ");
  return (
    <div>
      <div className="row-name"><span>{name}</span><span>{format(sumOf(parts))}</span></div>
      <div className="plot" ref={ref}>
        <svg height={16} role="img" aria-label={`${name}: ${said}`} {...on}>
          {some.map((p, i) => {
            const w = (width * p.value) / max, last = i === some.length - 1;
            const from = (width * sumOf(some.slice(0, i))) / max;
            const size = Math.max(1, w - (last ? 0 : 2)), r = last ? Math.min(4, size) : 0;
            return <path key={p.name} className={`mark c-${p.colour}`}
              d={`M${from} 0h${size - r}q${r} 0 ${r} ${r}v${16 - 2 * r}q0 ${r} ${-r} ${r}h${r - size}z`} />;
          })}
        </svg>
        {at !== null && <Tip x={0} width={width} title={name}>
          {some.map((p) => <TipRow key={p.name} name={p.name} value={format(p.value)} colour={parts.length > 1 ? p.colour : undefined} />)}
          {more?.map((m) => <TipRow key={m.name} {...m} />)}
        </Tip>}
      </div>
    </div>
  );
}
