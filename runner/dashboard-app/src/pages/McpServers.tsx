import {type FormEvent, type ReactNode, useState} from "react";
import {type Schemas, request} from "../api/client";
import {useMcpServers} from "../api/queries";
import {Field, Note, Pending, Tone, nothing} from "../components/bits";
import {SafeLink} from "../components/SafeLink";
import {useSend} from "../lib/hooks";
import {clock} from "../lib/time";

type Server = Schemas["McpServer"];
type Send = ReturnType<typeof useSend>;

export function McpServers() {
  const query = useMcpServers();
  const sender = useSend();
  const {busy, said, send} = sender;
  const [editing, setEditing] = useState<string | null>(null); // a server's name, or "" for a new one
  const [removing, setRemoving] = useState("");
  const [signingIn, setSigningIn] = useState<string | null>(null);
  const servers = query.data?.servers ?? [];
  const edited = servers.find((s) => s.name === editing);

  const turn = (server: Server) => send(() =>
    request("patch", "/mcp-servers/{name}", {params: {name: server.name}, body: {enabled: !server.enabled}}));
  async function remove(name: string) {
    await send(() => request("delete", "/mcp-servers/{name}", {params: {name}}));
    setRemoving("");
    if (editing === name) setEditing(null);
    if (signingIn === name) setSigningIn(null);
  }
  const signOut = (name: string) => send(() => request("delete", "/mcp-servers/{name}/sign-in", {params: {name}}));

  return (
    <section className="card">
      <h2>MCP servers</h2>
      <p className="quiet">Extra tools for the agent. A change counts from the next task or reply on.</p>
      {nothing(query) ? <Pending query={query} /> : <>
        {query.data?.problem && <Unreadable problem={query.data.problem} sender={sender} />}
        <ul className="list tokens">
          {servers.map((s) => (
            <li key={s.name}>
              <div>{s.name}</div>
              <div className="meta">
                {s.built_in && <span>built in</span>}
                <span>{s.enabled ? usedBy(s) : "off"}</span>
                <span>{s.repos.length ? s.repos.join(", ") : "all repos"}</span>
                <span>{s.tools.length ? `only ${s.tools.join(", ")}` : "all tools"}</span>
                <Last last={s.last} />
                {s.enabled && s.paused_until && <Tone tone="bad">usage limit reached, paused until {clock(s.paused_until)}</Tone>}
                <Login login={s.sign_in} />
              </div>
              <div className="meta"><code>{s.type === "http" ? s.url : s.command}</code></div>
              <div className="bar">
                {removing === s.name ? <>
                  <button type="button" className="danger" disabled={busy} onClick={() => void remove(s.name)}>Remove it</button>
                  <button type="button" onClick={() => setRemoving("")}>Keep it</button>
                </> : <>
                  <button type="button" onClick={() => setEditing(s.name)}>Edit</button>
                  <button type="button" disabled={busy} onClick={() => void turn(s)}>{s.enabled ? "Turn off" : "Turn on"}</button>
                  {s.sign_in && (s.sign_in.state === "signed_in"
                    ? <button type="button" aria-label={`Sign out of ${s.name}`} disabled={busy} onClick={() => void signOut(s.name)}>Sign out</button>
                    : signingIn !== s.name && <button type="button" aria-label={`Sign in to ${s.name}`} onClick={() => setSigningIn(s.name)}>Sign in</button>)}
                  {!s.built_in && <button type="button" onClick={() => setRemoving(s.name)}>Remove</button>}
                </>}
              </div>
              {signingIn === s.name && <SignIn name={s.name} sender={sender} onDone={() => setSigningIn(null)} />}
            </li>
          ))}
          {!servers.length && <li className="empty">No servers yet.</li>}
        </ul>
        {editing === null || (editing && !edited)
          ? <div className="bar"><button type="button" onClick={() => setEditing("")}>Add a server</button></div>
          : <ServerForm key={editing} server={edited} repos={query.data?.repos ?? []} sender={sender} onDone={() => setEditing(null)} />}
      </>}
      <Note said={said} />
    </section>
  );
}

function usedBy(server: Server): string {
  const uses = [server.tasks && "tasks", server.chat && "chat"].filter(Boolean);
  return uses.length ? `for ${uses.join(" and ")}` : "not used by anything";
}

function Last({last}: {last: Server["last"]}) {
  if (!last) return <span>not used yet</span>;
  const good = last.status === "connected";
  return <Tone tone={good ? "good" : "bad"}>{good ? "connected" : `didn't connect (${last.status})`} {clock(last.at)}</Tone>;
}

function Login({login}: {login: Server["sign_in"]}) {
  if (login?.state === "signed_in") {
    return <Tone tone="good">signed in at {login.service}{login.scopes.length > 0 && ` (${login.scopes.join(", ")})`}</Tone>;
  }
  if (login?.state === "again") return <Tone tone="bad">sign in again: {login.service} ended the login</Tone>;
  if (login?.state === "needed") return <Tone tone="bad">needs a sign-in</Tone>;
  return null;
}

function Unreadable({problem, sender: {busy, send}}: {problem: string; sender: Send}) {
  const [sure, setSure] = useState(false);
  return (
    <div className="card held">
      <h3>The stored secrets can't be read</h3>
      <p>{problem}</p>
      <p>Until this is solved, the agent gets no MCP servers. If it can't be solved, such as after a reinstall, clear the
        secrets. Then enter them and sign in again.</p>
      <div className="bar">
        {sure ? <>
          <button type="button" className="danger" disabled={busy}
            onClick={() => void send(() => request("post", "/mcp-servers/clear-secrets", {}))}>Clear them</button>
          <button type="button" onClick={() => setSure(false)}>Keep them</button>
        </> : <button type="button" onClick={() => setSure(true)}>Clear the secrets</button>}
      </div>
    </div>
  );
}

/** Get a link, open it, and bring back the address where the browser ended up. */
function SignIn({name, sender, onDone}: {name: string; sender: Send; onDone: () => void}) {
  const {busy, setSaid, send} = sender;
  const [begun, setBegun] = useState<Schemas["McpSignIn"] | null>(null);
  const [scopes, setScopes] = useState<string[]>([]);
  const [client, setClient] = useState({id: "", secret: ""});
  const [address, setAddress] = useState("");
  const link = begun?.link;
  const changed = scopes.length !== begun?.scopes.length || scopes.some((s) => !begun.scopes.includes(s));

  async function start(event: FormEvent) {
    event.preventDefault();
    const got = await send(() => request("post", "/mcp-servers/{name}/sign-in", {params: {name}, body: {
      ...(link ? {scopes} : {}), ...(client.id ? {client_id: client.id, client_secret: client.secret} : {}),
    }}));
    if (!got) return;
    setBegun(got);
    setScopes(got.scopes);
    if (got.link) setClient({id: "", secret: ""}); // the server keeps them for this sign-in
  }
  async function finish(event: FormEvent) {
    event.preventDefault();
    const sent = address;
    setAddress(""); // it has a code in it
    const got = await send(() => request("post", "/mcp-servers/{name}/sign-in/finish", {params: {name}, body: {address: sent}}));
    if (!got) return;
    setSaid({text: `Signed in to ${name}.`});
    onDone();
  }

  return (
    <div className="card">
      <h3>Sign in to {name}</h3>
      <form onSubmit={(e) => void start(e)}>
        {!begun && <p className="quiet">This asks the server where to sign in. Tasks then use your account there, with the permissions you give.</p>}
        {begun?.needs_client && <>
          <p>{begun.needs_client}</p>
          <Field label="Client ID">
            <input required autoComplete="off" autoCapitalize="none" spellCheck={false} value={client.id}
              onChange={(e) => setClient({...client, id: e.target.value})} />
          </Field>
          <Field label="Client secret" help="Only if the service gave you one.">
            <input type="password" autoComplete="new-password" value={client.secret}
              onChange={(e) => setClient({...client, secret: e.target.value})} />
          </Field>
        </>}
        {link && begun.offered.length > 0 && <fieldset className="scopes">
          <legend>Permissions</legend>
          <p className="quiet">Give as few as you can. Without offline_access, the login may end after an hour or so.</p>
          {begun.offered.map((s) => (
            <Check key={s} on={scopes.includes(s)} set={(on) => setScopes(on ? [...scopes, s] : scopes.filter((x) => x !== s))}>{s}</Check>
          ))}
        </fieldset>}
        <div className="bar">
          {(!link || changed) && <button className="primary" disabled={busy}>{link ? "Update the link" : "Get the link"}</button>}
          <button type="button" onClick={onDone}>Cancel</button>
        </div>
      </form>
      {link && !changed && <form onSubmit={(e) => void finish(e)}>
        <ol>
          <li><SafeLink url={link}>Sign in at {begun.service}</SafeLink>, within 10 minutes. If you don't know that address, stop here.</li>
          <li>Afterwards the browser opens a page on <code>localhost</code> that <strong>doesn't load</strong>. That is expected.</li>
          <li>Copy the whole address of that page from the address bar, and paste it here.</li>
        </ol>
        <Field label="Address of the page that didn't load">
          <input required autoComplete="off" autoCapitalize="none" spellCheck={false} placeholder="http://localhost:18090/callback?…"
            value={address} onChange={(e) => setAddress(e.target.value)} />
        </Field>
        <div className="bar"><button className="primary" disabled={busy}>Finish</button></div>
      </form>}
    </div>
  );
}

function ServerForm({server, repos, sender, onDone}: {
  server: Server | undefined; repos: string[]; sender: Send; onDone: () => void;
}) {
  const {busy, setSaid, send} = sender;
  const [name, setName] = useState("");
  const [type, setType] = useState<Server["type"]>(server?.type ?? "http");
  const [target, setTarget] = useState(server?.url ?? server?.command ?? "");
  const [dropped, setDropped] = useState<string[]>([]);
  const [added, setAdded] = useState<{name: string; value: string}[]>([]);
  const [everywhere, setEverywhere] = useState(!server?.repos.length);
  const [chosen, setChosen] = useState(server?.repos ?? []);
  const [tasks, setTasks] = useState(server?.tasks ?? true);
  const [chat, setChat] = useState(server?.chat ?? true);
  const [tools, setTools] = useState(server?.tools.join(", ") ?? "");
  const http = type === "http";
  const kind = http ? "header" : "variable";

  async function save(event: FormEvent) {
    event.preventDefault();
    // An empty list means every repo, so it must not be sent by accident.
    if (!everywhere && !chosen.length) return setSaid({bad: true, text: "Choose at least one repo, or all of them."});
    const values: Record<string, string | null> = Object.fromEntries(dropped.map((n) => [n, null]));
    for (const one of added) values[one.name.trim()] = one.value;
    const body = {
      ...(server?.built_in ? {} : http ? {url: target} : {command: target}), values, repos: everywhere ? [] : chosen, tasks, chat,
      tools: tools.split(/[\s,]+/).filter(Boolean),
    };
    const got = await send(() => server
      ? request("patch", "/mcp-servers/{name}", {params: {name: server.name}, body})
      : request("post", "/mcp-servers", {body: {...body, name, type}}));
    if (!got) return;
    setSaid({text: `${got.name} is saved.`});
    onDone();
  }
  const change = (i: number, some: Partial<{name: string; value: string}>) =>
    setAdded(added.map((one, j) => (j === i ? {...one, ...some} : one)));

  return (
    <form onSubmit={(e) => void save(e)}>
      <h3>{server ? `Edit ${server.name}` : "New server"}</h3>
      {!server && <>
        <Field label="Name" help="Lowercase letters, digits and hyphens.">
          <input required maxLength={40} autoComplete="off" autoCapitalize="none" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label="Type">
          <select value={type} onChange={(e) => setType(e.target.value as Server["type"])}>
            <option value="http">Remote: a web address</option>
            <option value="local">Local: a command in the agent's container</option>
          </select>
        </Field>
      </>}
      <Field label={http ? "Address" : "Command"} help={server?.built_in ? "Built in, so it can't be changed." : http ? "Shown on this page. Put a key in a header instead. For a sign-in in the browser, save first."
        : "Shown on this page. The container has npx, uvx, node and python3. Pin the version, for example: npx -y some-server@1.2.3"}>
        <input required maxLength={2000} readOnly={server?.built_in} autoComplete="off" autoCapitalize="none" spellCheck={false} value={target}
          onChange={(e) => setTarget(e.target.value)} />
      </Field>
      <fieldset className="scopes">
        <legend>{http ? "Headers" : "Environment variables"}</legend>
        <p className="quiet">For keys and other secrets. They are stored encrypted. A value can't be read again here; to replace one, add it with the same name.</p>
        {server?.values.map((n) => (
          <div className="bar" key={n}>
            <code>{n}</code><span className="quiet">{dropped.includes(n) ? "will be removed" : "is set"}</span>
            <button type="button" aria-label={`${dropped.includes(n) ? "Keep" : "Remove"} ${n}`} onClick={() =>
              setDropped(dropped.includes(n) ? dropped.filter((d) => d !== n) : [...dropped, n])}>
              {dropped.includes(n) ? "Keep" : "Remove"}
            </button>
          </div>
        ))}
        {added.map((one, i) => (
          <div className="pair" key={i}>
            <input required aria-label={`Name of the ${kind}`} placeholder={http ? "Authorization" : "API_KEY"} autoComplete="off"
              autoCapitalize="none" spellCheck={false} value={one.name} onChange={(e) => change(i, {name: e.target.value})} />
            <input required type="password" aria-label={`Value of the ${kind}`} placeholder={http ? "Bearer …" : "Value"}
              autoComplete="new-password" value={one.value} onChange={(e) => change(i, {value: e.target.value})} />
            <button type="button" aria-label={`Leave out this ${kind}`} onClick={() => setAdded(added.filter((_, j) => j !== i))}>×</button>
          </div>
        ))}
        <div className="bar">
          <button type="button" onClick={() => setAdded([...added, {name: "", value: ""}])}>Add a {kind}</button>
        </div>
      </fieldset>
      <fieldset className="scopes">
        <legend>Who gets it</legend>
        <Check on={tasks} set={setTasks}>The agent when it works on a task</Check>
        <Check on={chat} set={setChat}>The agent when it answers a message. It is told to only look things up, but the server's tools may be able to change things.</Check>
      </fieldset>
      <fieldset className="scopes">
        <legend>Repos</legend>
        <Check on={everywhere} set={setEverywhere}>All repos, and tasks without one</Check>
        {!everywhere && [...new Set([...repos, ...(server?.repos ?? [])])].map((repo) => (
          <Check key={repo} on={chosen.includes(repo)} set={(on) => setChosen(on ? [...chosen, repo] : chosen.filter((r) => r !== repo))}>
            {repo}
          </Check>
        ))}
      </fieldset>
      <Field label="Tools" help="Only these, by the names the server gives them, with commas between them. Empty: all.">
        <input autoComplete="off" autoCapitalize="none" spellCheck={false} value={tools} onChange={(e) => setTools(e.target.value)} />
      </Field>
      <div className="card held">
        <h3>Before you save</h3>
        <ul>
          {!http && <li>This is other people's code, and it runs next to the agent, its Claude login and your repo. Only use one you
            trust.</li>}
          <li>The agent can use every secret you give a server, and could leak it. Use a key that can do as little as possible.</li>
          <li>A server's answers can carry planted instructions. Name only the tools you need.</li>
        </ul>
      </div>
      <div className="bar">
        <button className="primary" disabled={busy}>Save</button>
        <button type="button" onClick={onDone}>Cancel</button>
      </div>
    </form>
  );
}

const Check = ({on, set, children}: {on: boolean; set: (on: boolean) => void; children: ReactNode}) =>
  <label><input type="checkbox" checked={on} onChange={(e) => set(e.target.checked)} /><span>{children}</span></label>;
