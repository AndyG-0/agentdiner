import {useState} from "react";
import {type Schemas, request} from "../api/client";
import {useSend} from "../lib/hooks";
import {usageLimits} from "../lib/labels";
import {clock} from "../lib/time";
import {Limits, Note} from "./bits";

const REFRESH = {
  call: "A refresh is one tiny call, and it starts a 5-hour session if none is active.",
  free: "A refresh uses nothing of the plan.",
  none: "",
};

const ends = ({phase, until}: NonNullable<Schemas["Cli"]["burn"]>) => (phase === "finishing" ? "Its burn finishes one task after the reset."
  : `Burning this session${until ? ` until ${clock(until)}` : ""}.`);

/** Burn one CLI's session, or stop that. */
export function Burn({cli: c, busy, act}: {cli: Schemas["Cli"]; busy: boolean; act: (action: "burn" | "stop-burn") => void}) {
  if (c.burn) return <button type="button" disabled={busy} onClick={() => act("stop-burn")}>Stop the {c.label} burn</button>;
  return c.can_burn ? <button type="button" disabled={busy} onClick={() => act("burn")}>Burn the {c.label} session</button> : null;
}

/** How much of a CLI's plan is used. Nothing if it never says. `named`: with the CLI's name above it. `burns`: with a button
 * to burn its session. */
export function Usage({cli: c, named, burns}: {cli: Schemas["Cli"]; named?: boolean; burns?: boolean}) {
  const {busy, said, send} = useSend();
  const [asked, setAsked] = useState<"refresh" | "burn">("refresh");
  const known = usageLimits(c.limits).length > 0, check = c.usage_check, checking = Boolean(check && !check.error);
  if (!known && c.refresh === "none") return null;
  const act = (action: "refresh-usage" | "burn" | "stop-burn") =>
    void send(() => request("post", "/clis/{name}/{action}", {params: {name: c.name, action}}));
  const failed = said.bad ? said.text : check?.error ?? "";
  return (
    <div className="usage" role="group" aria-label={`${c.label} usage`}>
      {named && <h3>{c.label}{" "}{c.state === "off" && <span className="tag">Off</span>}</h3>}
      {known ? <Limits limits={c.limits} /> : <p className="quiet">No usage reading yet.</p>}
      {c.burn && <p>{ends(c.burn)}</p>}
      {c.refresh !== "none" && <p className="quiet">
        Read after runs here. Use elsewhere shows after the next one, or a refresh. {REFRESH[c.refresh]}
      </p>}
      <div className="bar">
        {c.refresh !== "none" && <button type="button" disabled={busy || checking} aria-label={`Refresh the ${c.label} usage`}
          onClick={() => {
            setAsked("refresh");
            act("refresh-usage");
          }}>
          {checking ? "Checking…" : "Refresh usage"}
        </button>}
        {burns && <Burn cli={c} busy={busy} act={(action) => {
          setAsked("burn");
          act(action);
        }} />}
      </div>
      {asked === "burn" ? <Note said={said} /> : <Note said={{text: failed && !checking ? `Not refreshed. ${failed}` : "", bad: true}} />}
    </div>
  );
}
