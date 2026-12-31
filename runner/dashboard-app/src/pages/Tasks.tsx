import {useDeferredValue, useEffect, useState} from "react";
import {Link, Outlet, useParams} from "react-router";
import type {Schemas} from "../api/client";
import {type TaskState, useForms, useTasks} from "../api/queries";
import {List, Pending, nothing} from "../components/bits";
import {TaskItem} from "../components/items";
import {useTitle, useWide} from "../lib/hooks";
import {EFFORTS, STATUS} from "../lib/labels";

type Filters = {q: string; state: TaskState; status: string; repo: string; effort: string};
let kept: Filters = {q: "", state: "open", status: "", repo: "", effort: ""}; // stay while you look at a task

/** Wide screens show the list next to the task. Narrow ones show one of the two. */
export function TasksLayout() {
  const {n} = useParams();
  const wide = useWide();
  if (!wide) return n ? <Outlet /> : <TaskList />;
  return <div className="split"><TaskList current={Number(n)} /><div><Outlet /></div></div>;
}

function useDebounced(value: string, wait: number) {
  const [late, setLate] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setLate(value), wait);
    return () => clearTimeout(timer);
  }, [value, wait]);
  return late;
}

const KEYS = ["status", "repo", "effort"] as const;
type Key = typeof KEYS[number];
const ANY: Record<Key, string> = {status: "Any status", repo: "All repos", effort: "All types"};
const nameOf = (key: Key, value: string) => key === "status" ? STATUS[value as Schemas["TaskStatus"]][0]
  : key === "effort" ? EFFORTS[value as Schemas["Effort"]] : value;

const SECTIONS: [string, Schemas["TaskStatus"][]][] = [
  ["Needs you", ["approve", "blocked", "yours"]], ["Working", ["working"]], ["Queued", ["queued"]], ["To review", ["review"]],
  ["Not queued", ["idle"]], ["Finished", ["closed"]],
];

function TaskList({current}: {current?: number}) {
  const [filters, setFilters] = useState(kept);
  const change = (some: Partial<Filters>) => {
    kept = {...filters, ...some};
    setFilters(kept);
  };
  const query = useTasks(filters.state, useDebounced(filters.q, 250));
  const all = useDeferredValue(query.data?.tasks ?? []);
  const rows = all.filter((r) => r.status !== "proposal"); // they have their own page
  // The page of proposals is linked if a search or a repo has some: a repo can have nothing else.
  const proposals = filters.q || filters.repo
    ? all.filter((r) => r.status === "proposal" && (!filters.repo || r.repo === filters.repo)).length : 0;
  const found = rows.filter((r) => KEYS.every((k) => !filters[k] || r[k] === filters[k]));
  // Every enabled repo can be chosen, also one without a task in this list.
  const repos = useForms().data?.repos ?? [];
  const choices = (key: Key) =>
    [...new Set([...(key === "repo" ? repos : []), ...rows.map((r) => r[key]), filters[key]])].filter(Boolean).sort();
  const more = query.data?.more ?? 0;
  useTitle(current ? undefined : "Tasks · agentdiner");
  return (
    <section className="card">
      <h1>Tasks</h1>
      <div className="filters">
        <input type="search" placeholder="Search" aria-label="Search tasks" value={filters.q}
          onChange={(e) => change({q: e.target.value})} />
        <select aria-label="Open or finished" value={filters.state}
          onChange={(e) => change({state: e.target.value as TaskState, status: ""})}>
          <option value="open">Open</option><option value="closed">Finished</option><option value="all">All</option>
        </select>
        {KEYS.map((key) => (
          <select key={key} aria-label={key === "effort" ? "type" : key} value={filters[key]} onChange={(e) => change({[key]: e.target.value})}>
            <option value="">{ANY[key]}</option>
            {choices(key).map((value) =>
              <option key={value} value={value}>{nameOf(key, value)}</option>)}
          </select>
        ))}
      </div>
      {nothing(query) ? <Pending query={query} /> : <>
        <p className="quiet" role="status">
          {found.length} {found.length === 1 ? "task" : "tasks"}
          {more > 0 && `. ${more} older finished ones aren't shown; search to find them.`}
        </p>
        {proposals > 0 && <p className="quiet"><Link to="/proposals">
          {proposals} {proposals === 1 ? "proposal matches" : "proposals match"} too</Link></p>}
        {SECTIONS.map(([name, statuses]) => {
          const part = found.filter((t) => statuses.includes(t.status));
          return part.length > 0 && <section key={name} className="part" aria-label={name}>
            <h2>{name} <span className="count">{part.length}</span></h2>
            <List items={part.map((t) => <TaskItem key={t.number} task={t} current={t.number === current} />)} limit={50} />
          </section>;
        })}
      </>}
    </section>
  );
}
