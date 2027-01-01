import {Copy} from "./Copy";

/** What to do about a problem on a runner, and the command for it with a button that copies it. */
export function Fix({hint, command, what}: {hint: string; command: string; what: string}) {
  return (
    <>
      {hint && <div className="quiet fix-hint">{hint}</div>}
      {command && <div className="fix">
        <pre><code>{command}</code></pre>
        <Copy text={() => command} what={`Copy the command for: ${what}`} />
      </div>}
    </>
  );
}
