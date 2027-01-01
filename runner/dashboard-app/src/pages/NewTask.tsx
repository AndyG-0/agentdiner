import {useRef, useState} from "react";
import {useNavigate} from "react-router";
import {type Schemas, request} from "../api/client";
import {useForms, useStatus} from "../api/queries";
import {Field, KindOptions, ModelOptions, Note, Pending, RunnerField} from "../components/bits";
import {useDraft} from "../lib/drafts";
import {useSend, useTitle} from "../lib/hooks";
import {type Kind, type Model, despitePause} from "../lib/labels";

type Type = Schemas["Task"]["type"];
type Draft = {type: Type; effort?: Kind; model?: Model; runner?: string; title: string; fields: Record<string, string>};
type FormField = Schemas["Form"]["fields"][number];
const EMPTY: Draft = {type: "code", title: "", fields: {}};
const TITLES: Partial<Record<Type, string>> = {
  code: "Show why a login failed", plan: "Sign in with a passkey", research: "Pick a PDF export library", "new-repo": "Plant watering tracker",
};

export function NewTask() {
  const query = useForms();
  const {data: status} = useStatus();
  const [draft, setDraft, drop] = useDraft<Draft>("new", EMPTY);
  const {busy, said, send} = useSend();
  const navigate = useNavigate();
  const box = useRef<HTMLFormElement>(null);
  useTitle("New task · agentdiner");

  if (!query.data) return <section className="card"><h1>New task</h1><Pending query={query} /></section>;
  const {forms, repos} = query.data;
  const type = forms[draft.type] ? draft.type : "code";
  const form = forms[type];
  const runner = status?.runners.some((r) => r.name === draft.runner) ? draft.runner ?? "" : ""; // a draft can be old

  async function submit(runNow: boolean) {
    if (!box.current?.reportValidity()) return;
    // Only this type's own fields: the draft also keeps what you typed for another type.
    const fields = Object.fromEntries((form?.fields ?? []).map((f) => [f.id, draft.fields[f.id] ?? ""]));
    const title = type === "release" ? "" : draft.title;
    const got = await send(() => request("post", "/tasks", {body: {
      type, title, fields, run_now: runNow, ...(type === "code" && {effort: draft.effort ?? "feature"}),
      ...(type !== "release" && draft.model && {model: draft.model}),
      ...(type !== "release" && runner && {runner}),
    }}));
    if (!got) return;
    drop();
    void navigate(`/task/${got.number}`, {state: {said: got.message}});
  }

  return (
    <section className="card narrow">
      <h1>New task</h1>
      <form ref={box} onSubmit={(e) => {
        e.preventDefault();
        void submit(false);
      }}>
        <fieldset className="types">
          <legend>Type</legend>
          {Object.entries(forms).map(([id, f]) => (
            <label key={id}>
              <input type="radio" name="type" checked={id === type} onChange={() => setDraft({...draft, type: id as Type})} />
              {f.label}
            </label>
          ))}
        </fieldset>
        <p className="quiet">{form?.help}</p>
        {type === "code" && <Field label="Kind of work" help="Security and bug fixes run before features, maintenance after them.">
          <select value={draft.effort ?? "feature"} onChange={(e) => setDraft({...draft, effort: e.target.value as Kind})}>
            <KindOptions />
          </select>
        </Field>}
        {form?.fields.map((f) => (
          <Field key={f.id} label={f.required ? f.label : `${f.label} (optional)`} help={f.help}>
            <Control field={f} repos={type === "new-repo" ? null : repos} value={draft.fields[f.id] ?? ""}
              onChange={(value) => setDraft({...draft, fields: {...draft.fields, [f.id]: value}})} />
          </Field>
        ))}
        {type !== "release" && <Field label="Title (optional)" help="Empty: the first line of the text.">
          <input value={draft.title} maxLength={200} placeholder={TITLES[type]}
            onChange={(e) => setDraft({...draft, title: e.target.value})} />
        </Field>}
        {type !== "release" && <Field label="Model" help="Default: what the settings say for this kind of work.">
          <select value={draft.model ?? ""} onChange={(e) => setDraft({...draft, model: e.target.value as Model})}>
            <ModelOptions />
          </select>
        </Field>}
        {type !== "release" && <RunnerField runners={status?.runners} value={runner}
          onChange={(name) => setDraft({...draft, runner: name})} />}
        <div className="bar">
          <button className="primary" disabled={busy}>Queue</button>
          <button type="button" disabled={busy} onClick={() => void submit(true)}>{despitePause("Run now", status)}</button>
          <span className="quiet">Run now doesn't wait for the burn window or a pause.</span>
        </div>
      </form>
      <Note said={said} />
    </section>
  );
}

type ControlProps = {field: FormField; value: string; onChange: (value: string) => void};

/** `repos`: what a repository is chosen from. Null: it is a new one, so its name is typed. */
function Control({field: f, repos, value, onChange}: ControlProps & {repos: string[] | null}) {
  if (f.kind === "text") {
    return <textarea required={f.required} rows={f.required ? 7 : 3} value={value} placeholder={f.example}
      onChange={(e) => onChange(e.target.value)} />;
  }
  if (f.kind === "choice") {
    return (
      <select required={f.required} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Choose</option>
        {f.options?.map((o) => <option key={o}>{o}</option>)}
      </select>
    );
  }
  if (f.kind === "repo" && repos) return <RepoSelect field={f} repos={repos} value={value} onChange={onChange} />;
  return <Line field={f} value={value} onChange={onChange} />;
}

const Line = ({field: f, value, onChange, label}: ControlProps & {label?: string}) =>
  <input required={f.required} value={value} autoComplete="off" autoCapitalize="none" spellCheck={false}
    placeholder={f.example} aria-label={label} onChange={(e) => onChange(e.target.value)} />;

const OTHER = "other"; // no repo is called that: they all have a slash

/** The enabled repos, and a text field for one that isn't listed, such as a repo in the bot's own account. */
function RepoSelect({field: f, repos, value, onChange}: ControlProps & {repos: string[]}) {
  const unlisted = value !== "" && !repos.includes(value);
  const [typing, setTyping] = useState(unlisted); // stays on while the typed text is empty or matches a listed repo
  const other = typing || unlisted;
  return (
    <>
      <select required={f.required} value={other ? OTHER : value} onChange={(e) => {
        const chosen = e.target.value;
        setTyping(chosen === OTHER);
        onChange(chosen === OTHER ? "" : chosen);
      }}>
        <option value="">{f.required ? "Choose" : "None"}</option>
        {repos.map((r) => <option key={r}>{r}</option>)}
        <option value={OTHER}>Another repository…</option>
      </select>
      {other && <Line field={f} value={value} onChange={onChange} label="Another repository" />}
    </>
  );
}
