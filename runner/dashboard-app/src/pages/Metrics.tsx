import {useState} from "react";
import type {Schemas} from "../api/client";
import {useMetrics} from "../api/queries";
import {Addresses} from "../components/Addresses";
import {Bars, type Colour, Columns, Figure, Table, WeekLines} from "../components/charts";
import {SafeLink} from "../components/SafeLink";
import {useTitle} from "../lib/hooks";
import {kindName, runnerName} from "../lib/labels";
import {FAMILIES, type Measure, change, compact, cost, dayColumns, dayIn, family, hours, modelColumns, percent, usd} from "../lib/metrics";
import {nowMs, span} from "../lib/time";

type Metrics = Schemas["Metrics"];

const RANGES = [[7, "7 days"], [30, "30 days"], [90, "90 days"], [365, "1 year"]] as const;
const ENDS: [keyof Omit<Schemas["MetricsKind"], "kind">, string, Colour][] = [
  ["pr", "PR", "blue"], ["done", "Done without a PR", "aqua"], ["blocked", "Needs you", "yellow"],
  ["limit", "Interrupted", "violet"], ["failed", "Failed", "rose"],
];
const RESULTS: [keyof Omit<Schemas["MetricsPrSource"], "source">, string, Colour][] = [
  ["merged", "Merged", "blue"], ["open", "Still open", "grey"], ["closed", "Closed without merging", "rose"],
];
const SOURCES: Record<Schemas["MetricsPrSource"]["source"], string> = {
  task: "Your tasks", proposal: "Its own proposals", maintenance: "Maintenance", memory: "Memory", other: "Other",
};
const CAUSES: Record<Schemas["MetricsCause"]["cause"], string> = {
  question: "Had a question for you", failed: "Claude gave up or gave no result", turns: "Ran out of turns",
  timeout: "Ran out of time", tests: "Tests failed in the clean re-run", workflows: "Workflow change refused",
  environment: "Environment file refused", dependency: "Dependency refused", history: "Would have needed a force push",
  check: "Refused by a check (older run)", approval: "Workflow change waits for you", fixes: "Automatic fixes used up",
  setup: "Setup failed", clone: "Repo couldn't be cloned", release: "Release stopped", review: "Review gave no result",
  crash: "Error in the runner", unknown: "Not known",
};
const REASONS: Record<string, string> = {
  ci: "Failing checks", conflict: "Merge conflict", review: "Findings of the review", coverage: "Test coverage",
  feedback: "Your comments", asked: "A task that continued on the PR",
};
const VERDICTS = [["clean", "Nothing found"], ["low", "Low"], ["medium", "Medium"], ["high", "High"]] as const;
const PRICES = <SafeLink url="https://platform.claude.com/docs/en/about-claude/pricing">API list prices</SafeLink>;
const MEASURES: Record<Measure, [string, (v: number) => string]> = {
  cost: ["Estimated cost", usd], output: ["Output tokens", compact], runs: ["Runs", compact],
};
const date = (at: string) => new Date(at).toLocaleDateString([], {month: "short", day: "numeric"});
const time = (at: string) => new Date(at).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
const moment = (at: string) => `${date(at)}, ${time(at)}`;

function Choices<T extends string | number>({label, options, value, choose}: {
  label: string; options: readonly (readonly [T, string])[]; value: T; choose: (value: T) => void;
}) {
  return (
    <div className="choices" role="group" aria-label={label}>
      {options.map(([key, text]) =>
        <button key={key} type="button" aria-pressed={key === value} onClick={() => choose(key)}>{text}</button>)}
    </div>
  );
}

export function MetricsPage() {
  useTitle("Metrics · agentdiner");
  const [days, setDays] = useState<number>(30);
  const {data: m, error, isPlaceholderData} = useMetrics(days);
  return (
    <>
      <h1>Metrics</h1>
      <Choices label="Period" options={RANGES} value={days} choose={setDays} />
      {error && !m && <p className="error" role="alert">{error.message}</p>}
      {!m && !error && <p className="quiet">Loading…</p>}
      {m && (m.since === null
        ? <p className="quiet">Nothing is recorded yet. The numbers start with the next run.</p>
        : <div className={isPlaceholderData ? "stale" : undefined}><Report m={m} /></div>)}
    </>
  );
}

function Report({m}: {m: Metrics}) {
  const {totals: t, before: b} = m;
  const tiles: [string, string, string][] = [
    ["Tasks finished", compact(t.tasks), change(t.tasks, b?.tasks, m.days, compact)],
    ["PRs opened", compact(t.prs), change(t.prs, b?.prs, m.days, compact)],
    ["Agent time", hours(t.minutes), change(t.minutes, b?.minutes, m.days, hours)],
    ["Estimated cost", cost(t.cost), change(t.cost, b?.cost, m.days, usd)],
  ];
  return (
    <>
      {m.since && m.since > m.start && <p className="quiet">The first recorded run was on {date(m.since)}.</p>}
      <div className="tiles">
        {tiles.map(([name, value, diff]) => (
          <div key={name} className="card tile"><span>{name}</span><b>{value}</b><span className="quiet">{diff}</span></div>
        ))}
      </div>
      <p className="quiet cost-note">
        Costs are Claude Code's estimates of what the same tokens would cost at Anthropic's {PRICES}.
        A subscription has a fixed price, so this isn't what you pay.
      </p>
      <div className="grid">
        <Problems m={m} />
        <Tools tools={m.tools} />
        <Addresses addresses={m.addresses} />
        <Results m={m} />
        <Weeks m={m} />
        <Sessions sessions={m.sessions} />
        <Models m={m} />
        <ByModel rows={m.by_model} />
        <Kinds kinds={m.kinds} />
        <RunTimes rows={m.run_times} />
        <Prs prs={m.prs} />
        <Fixes fixes={m.fixes} />
        <Reviews found={m.reviews} />
        <Proposals path={m.proposals} />
        {m.repos.length > 0 && <section className="card">
          <h2>Repos</h2>
          <Table label="Repos" head={["Repo", "Tasks", "Stopped", "Runs", "Time", "Cost"]}
            rows={m.repos.map((r) => [r.repo || "No repo", r.tasks, r.stopped, r.runs, hours(r.minutes), cost(r.cost)])} />
        </section>}
        {m.runners.length > 0 && (m.runners.length > 1 || m.runners[0]?.runner !== "local") && <section className="card">
          <h2>Runners</h2>
          <Table label="Runners" head={["Runner", "Tasks", "Stopped", "Time"]}
            rows={m.runners.map((r) => [runnerName(r.runner), r.tasks, r.stopped, hours(r.minutes)])} />
        </section>}
        <Burns burns={m.burns} />
      </div>
    </>
  );
}

const share = (s: Schemas["MetricsStopped"]) => percent(s.tasks ? s.stopped / s.tasks : null);

function Problems({m: {problems: p, days}}: {m: Metrics}) {
  if (!p.tasks) return null;
  return (
    <section className="card">
      <h2>Problem points</h2>
      <p className="quiet">
        {p.stopped === 0 ? `None of the ${p.tasks} finished tasks stopped early.`
          : `${p.stopped} of ${p.tasks} finished tasks (${share(p)}) stopped before they were done, after ${hours(p.minutes)} of agent time${p.cost === null ? "" : ` and ${usd(p.cost)}`}.`}
        {p.before && p.before.tasks > 0 && ` In the ${days} days before: ${share(p.before)}.`}
      </p>
      {p.causes.length > 0 && <Table label="Problem points" head={["Why", "Tasks", "Period before", "Time", "Cost", "Latest"]}
        rows={p.causes.map((c) => [CAUSES[c.cause], c.tasks, c.before ?? "–", hours(c.minutes), cost(c.cost),
          <span className="latest" title={c.last.label}><SafeLink url={c.last.url}>{c.last.label || date(c.last.at)}</SafeLink></span>])} />}
    </section>
  );
}

function Tools({tools}: {tools: Metrics["tools"]}) {
  if (!tools?.length) return null;
  const has = (problem: string) => tools.some((t) => t.problem === problem);
  return (
    <section className="card">
      <h2>Tools agents couldn't use</h2>
      <Table label="Tools agents couldn't use" head={["Tool", "Problem", "Runs", "Times", "Repos", "Latest"]}
        rows={tools.map((t) => [t.tool ? <code>{t.tool}</code> : "Not clear which", t.problem === "refused" ? "Not allowed" : "Not installed", t.runs, t.times,
          <span className="latest" title={t.repos.join(", ")}>{t.repos.join(", ") || "–"}</span>,
          <span className="latest" title={t.last.label}><SafeLink url={t.last.url}>{t.last.label || date(t.last.at)}</SafeLink></span>])} />
      {has("refused") && <p className="quiet">
        Not allowed: the permission rules refused it. To allow it, add it to the repo's <code>allowed_tools</code> in <code>repos.toml</code>, but
        only if an agent may run it with nobody watching. It may also be missing from the image.
      </p>}
      {has("missing") && <p className="quiet">
        Not installed: it isn't in the agent's image. Add it to <code>runner/container/Containerfile</code>, or see if an entry
        for <code>extras</code> in <code>config.toml</code> has it.
      </p>}
    </section>
  );
}

function Results({m}: {m: Metrics}) {
  if (!m.results.length) return null;
  const used = ENDS.filter(([key]) => m.results.some((r) => r[key] > 0));
  const columns = dayColumns(m.results, m.days, dayIn(m.timezone, nowMs()), (rows) =>
    used.map(([key, name, colour]) => ({name, colour, value: rows.reduce((sum, r) => sum + r[key], 0)})));
  return (
    <Figure title="Results over time" note={`How tasks ended, per ${m.days > 31 ? "week" : "day"}.`}
      legend={used.map(([, name, colour]) => ({name, colour}))}
      table={{head: [m.days > 31 ? "Week" : "Day", ...used.map(([, name]) => name)],
        rows: [...columns].reverse().map((c) => [c.name, ...c.parts.map((p) => p.value)])}}>
      <Columns label="Results over time" whole format={compact} columns={columns} />
    </Figure>
  );
}

function ByModel({rows}: {rows: Metrics["by_model"]}) {
  if (!rows.length) return null;
  return (
    <section className="card">
      <h2>Results per model</h2>
      <p className="quiet">A task counts for the main model of its last run. Models can get different kinds of work, which also makes a difference.</p>
      <Table label="Results per model" head={["Model", "Tasks", "Stopped", "Share", "Time per task", "Cost per task"]}
        rows={rows.map((r) => [r.model || "Unknown", r.tasks, r.stopped, share(r), r.tasks ? span(r.minutes / r.tasks) : "–",
          cost(r.cost === null || !r.tasks ? null : r.cost / r.tasks)])} />
    </section>
  );
}

function Fixes({fixes: f}: {fixes: Metrics["fixes"]}) {
  if (!f.reasons.length && !f.merged) return null;
  const name = (reason: string) => REASONS[reason] ?? reason;
  return (
    <Figure title="Why PRs needed more work"
      note={`How often the bot went back to a PR. One time can have several reasons.${f.merged && f.at_once !== null
        ? ` Of the ${f.merged} merged PRs opened in this period, ${f.at_once} (${percent(f.at_once / f.merged)}) needed none.` : ""}`}
      table={{head: ["Reason", "Times", "PRs"], rows: f.reasons.map((r) => [name(r.reason), r.times, r.prs])}}>
      <Bars rows={f.reasons.map((r) => ({
        key: r.reason, name: name(r.reason), parts: [{name: "Times", colour: "blue", value: r.times}], more: [{name: "PRs", value: String(r.prs)}],
      }))} />
    </Figure>
  );
}

function Reviews({found}: {found: Metrics["reviews"]}) {
  const all = VERDICTS.reduce((sum, [key]) => sum + found[key], 0);
  if (!all) return null;
  return (
    <Figure title="Independent reviews" note="By the worst finding of each review."
      table={{head: ["Worst finding", "Reviews", "Share"], rows: VERDICTS.map(([key, name]) => [name, found[key], percent(found[key] / all)])}}>
      <Bars rows={VERDICTS.map(([key, name]) => ({
        key, name, parts: [{name: "Reviews", colour: "blue", value: found[key]}], more: [{name: "Of all", value: percent(found[key] / all)}],
      }))} />
    </Figure>
  );
}

function Weeks({m}: {m: Metrics}) {
  const {weeks} = m;
  if (!weeks.length) return null;
  const name = (w: Schemas["MetricsWeek"]) => (Date.parse(w.reset) > nowMs() ? "This week" : `Week of ${date(w.start)}`);
  const drawn = weeks.filter((w) => w.points.length).reverse();
  const table = {
    head: ["Week", "Limit used", "Tasks", "Runs", "Agent time", "Estimated cost"],
    rows: [...weeks].reverse().map((w) => [name(w), percent(w.used), w.tasks, w.runs, hours(w.minutes), cost(w.cost)]),
  };
  if (!drawn.length) return (
    <Figure title="Weekly usage" note="Estimated cost per week. Claude Code hasn't reported the weekly limit, so its percentage isn't known." table={table}>
      <Columns label="Estimated cost per week" format={usd} columns={weeks.map((w) => ({
        key: w.reset, name: name(w), tick: date(w.start), parts: [{name: "Estimated cost", colour: "blue", value: w.cost ?? 0}],
        more: [{name: "Agent time", value: hours(w.minutes)}, {name: "Tasks", value: String(w.tasks)}],
      }))} />
    </Figure>
  );
  const main = drawn[0];
  return (
    <Figure title="Weekly usage" line table={table}
      note={`How much of the weekly limit was used, from reset to reset.${m.week_hours > 0 ? ` Shaded: the burn window, the last ${m.week_hours} hours.` : ""}`}
      legend={drawn.length > 1 && main ? [{name: name(main), colour: "blue"}, {name: "Earlier weeks", colour: "grey"}] : []}>
      <WeekLines label="Weekly limit used, by day of the week" band={m.week_hours} lines={drawn.map((w) => ({
        key: w.reset, name: name(w), main: w === main,
        points: w.points.map((p) => ({x: (Date.parse(p.at) - Date.parse(w.start)) / 3600000, y: p.used})),
      }))} />
    </Figure>
  );
}

function Sessions({sessions}: {sessions: Metrics["sessions"]}) {
  if (!sessions.length) return null;
  const mean = sessions.reduce((sum, s) => sum + s.tasks, 0) / sessions.length;
  const burned = sessions.some((s) => s.burn);
  return (
    <Figure title="Tasks per session"
      note={`Tasks finished in each 5-hour session in which Claude ran${sessions.length >= 60 ? ", the last 60" : ""}. On average ${mean.toFixed(1)}.`}
      legend={burned ? [{name: "Session", colour: "blue"}, {name: "Session with a burn", colour: "orange"}] : []}
      table={{
        head: ["Session", "Tasks", "Runs", "Limit used", "Agent time", "Estimated cost", "Burn"],
        rows: [...sessions].reverse().map((s) =>
          [moment(s.start), s.tasks, s.runs, percent(s.used), hours(s.minutes), cost(s.cost), s.burn ? "Yes" : ""]),
      }}>
      <Columns label="Tasks finished per session" whole format={compact} columns={sessions.map((s) => ({
        key: s.reset, name: `${moment(s.start)} to ${time(s.reset)}`, tick: date(s.start),
        parts: [{name: "Tasks", colour: s.burn ? "orange" : "blue", value: s.tasks}],
        more: [{name: "Limit used", value: percent(s.used)}, {name: "Runs", value: String(s.runs)},
          {name: "Estimated cost", value: cost(s.cost)}, ...(s.burn ? [{name: "Session burn", value: "Yes"}] : [])],
      }))} />
    </Figure>
  );
}

function Models({m}: {m: Metrics}) {
  const [measure, setMeasure] = useState<Measure>("cost");
  if (!m.models.length) return null;
  const [name, format] = MEASURES[measure];
  const sums = new Map<string, {cost: number; output: number; runs: number}>();
  for (const row of m.models) {
    const sum = sums.get(row.model) ?? {cost: 0, output: 0, runs: 0};
    sums.set(row.model, {cost: sum.cost + row.cost, output: sum.output + row.output, runs: sum.runs + row.runs});
  }
  return (
    <Figure title="Models" note={measure === "runs" ? "A run counts for the model that cost the most in it."
      : measure === "cost" ? <>Estimated at {PRICES}.</> : undefined}
      legend={FAMILIES.filter((f) => m.models.some((r) => family(r.model) === f.name))}
      table={{
        head: ["Model", "Estimated cost", "Output tokens", "Runs"],
        rows: [...sums].sort((a, b) => b[1].cost - a[1].cost).map(([model, s]) =>
          [model || "Unknown", usd(s.cost), compact(s.output), s.runs]),
      }}>
      <Choices label="Measure" value={measure} choose={setMeasure}
        options={(Object.keys(MEASURES) as Measure[]).map((k) => [k, MEASURES[k][0]] as const)} />
      <Columns label={`${name} by model ${m.days > 31 ? "per week" : "per day"}`} format={format} whole={measure === "runs"}
        axis={measure === "cost" ? (v) => `$${compact(v)}` : compact}
        columns={modelColumns(m, dayIn(m.timezone, nowMs()), measure)} />
    </Figure>
  );
}

function Kinds({kinds}: {kinds: Metrics["kinds"]}) {
  if (!kinds.length) return null;
  return (
    <Figure title="How tasks ended" note="By kind of work."
      legend={ENDS.filter(([key]) => kinds.some((k) => k[key] > 0)).map(([, name, colour]) => ({name, colour}))}
      table={{head: ["Kind", ...ENDS.map(([, name]) => name)], rows: kinds.map((k) => [kindName(k.kind), ...ENDS.map(([key]) => k[key])])}}>
      <Bars rows={kinds.map((k) => ({
        key: k.kind, name: kindName(k.kind), parts: ENDS.map(([key, name, colour]) => ({name, colour, value: k[key]})),
      }))} />
    </Figure>
  );
}

function RunTimes({rows}: {rows: Metrics["run_times"]}) {
  if (!rows.length) return null;
  return (
    <Figure title="Time per run" note="By kind of work: half of the runs took no longer than this. A run is one start of Claude."
      table={{
        head: ["Kind", "Runs", "Median", "9 of 10 within", "Longest", "Total", "Turns"],
        rows: rows.map((r) => [kindName(r.kind), r.runs, span(r.median), span(r.most), span(r.longest), hours(r.total), r.turns ?? "–"]),
      }}>
      <Bars format={span} rows={rows.map((r) => ({
        key: r.kind, name: kindName(r.kind), parts: [{name: "Median", colour: "blue", value: r.median}],
        more: [{name: "9 of 10 within", value: span(r.most)}, {name: "Longest", value: span(r.longest)}, {name: "Runs", value: String(r.runs)},
          ...(r.turns === null ? [] : [{name: "Median turns", value: compact(r.turns)}])],
      }))} />
    </Figure>
  );
}

const NotRead = ({title}: {title: string}) => (
  <section className="card"><h2>{title}</h2><p className="quiet">Not read yet. This comes with the runner's next start.</p></section>
);

function Prs({prs}: {prs: Metrics["prs"]}) {
  const title = "What became of PRs";
  if (!prs) return <NotRead title={title} />;
  const sum = (key: "merged" | "closed") => prs.sources.reduce((n, s) => n + s[key], 0);
  const merged = sum("merged"), ended = merged + sum("closed");
  if (!prs.sources.length) return <section className="card"><h2>{title}</h2><p className="quiet">None were opened in this period.</p></section>;
  return (
    <Figure title={title}
      note={`PRs opened in this period, by what they were for. ${ended
        ? `Of the ${ended} that ended, ${merged} ${merged === 1 ? "was" : "were"} merged (${percent(merged / ended)}).` : "None has ended yet."}${
        prs.to_merge === null ? "" : ` Half of the merges came within ${span(prs.to_merge)}.`}`}
      legend={RESULTS.filter(([key]) => prs.sources.some((s) => s[key] > 0)).map(([, name, colour]) => ({name, colour}))}
      table={{head: ["For", ...RESULTS.map(([, name]) => name)], rows: prs.sources.map((s) => [SOURCES[s.source], ...RESULTS.map(([key]) => s[key])])}}>
      <Bars rows={prs.sources.map((s) => ({
        key: s.source, name: SOURCES[s.source], parts: RESULTS.map(([key, name, colour]) => ({name, colour, value: s[key]})),
      }))} />
    </Figure>
  );
}

function Proposals({path: p}: {path: Metrics["proposals"]}) {
  const title = "From proposal to merge";
  if (!p) return <NotRead title={title} />;
  const prs = p.merged + p.open + p.closed, runs = prs + p.no_pr, all = runs + p.waiting + p.dropped;
  const yours = p.needs_user ? ` ${p.needs_user} more ${p.needs_user === 1 ? "is" : "are"} for you to do.` : "";
  if (!all) return <section className="card"><h2>{title}</h2><p className="quiet">Nothing was proposed in this period.{yours}</p></section>;
  const steps: [string, number, number | null, string][] = [
    ["Proposed", all, null, ""], ["Run", runs, p.to_run, "after the proposal"],
    ["PR opened", prs, p.to_pr, "after the run began"], ["Merged", p.merged, p.to_merge, "after the PR"],
  ];
  const rest = ([
    ["waiting for a run", p.waiting], ["closed without a run", p.dropped], ["run without a PR", p.no_pr],
    ["with an open PR", p.open], ["whose PR was closed", p.closed],
  ] as const).filter(([, n]) => n > 0);
  return (
    <Figure title={title} note={`The bot's proposals from this period, and how far they got. New ones can still be on their way.${yours}`}
      table={{head: ["Step", "Proposals", "Typical wait"], rows: steps.map(([name, n, wait]) => [name, n, wait === null ? "–" : span(wait)])}}>
      <Bars rows={steps.map(([name, n, wait, after]) => ({
        key: name, name: wait === null ? name : `${name}, typically ${span(wait)} ${after}`,
        parts: [{name: "Proposals", colour: "blue", value: n}], more: [{name: "Of all", value: percent(n / all)}],
      }))} />
      {rest.length > 0 && <p className="quiet rest">Not merged: {rest.map(([name, n]) => `${n} ${name}`).join(", ")}.</p>}
    </Figure>
  );
}

function Burns({burns}: {burns: Metrics["burns"]}) {
  return (
    <section className="card">
      <h2>Session burns</h2>
      {burns.length === 0 ? <p className="quiet">None in this period.</p>
        : <Table label="Session burns" head={["Started", "CLI", "Length", "Tasks", "5-hour limit"]} rows={burns.map((b) => [
          moment(b.start), b.cli,
          b.end ? span((Date.parse(b.end) - Date.parse(b.start)) / 60000) : "Still going",
          b.tasks, b.used_from === null && b.used_to === null ? "–" : `${percent(b.used_from)} → ${percent(b.used_to)}`,
        ])} />}
    </section>
  );
}
