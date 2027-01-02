import {useId} from "react";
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

export const burnEnds = ({phase, until}: NonNullable<Schemas["Cli"]["burn"]>) => (phase === "finishing" ? "Its burn finishes one task after the reset."
  : `Burning this session${until ? ` until ${clock(until)}` : ""}.`);

/** Burn one CLI's session, or stop that. If it can't be burned, it says why, unless the CLI's state does already. */
export function Burn({cli: c, busy, act}: {cli: Schemas["Cli"]; busy: boolean; act: (action: "burn" | "stop-burn") => void}) {
  const id = useId(), why = ["ready", "window"].includes(c.state) ? c.cannot_burn : "";
  if (c.burn) return <button type="button" disabled={busy} aria-label={`Stop burn: ${c.label}`} onClick={() => act("stop-burn")}>Stop burn</button>;
  return <>
    <button type="button" disabled={busy || !c.can_burn} aria-label={`Burn this session: ${c.label}`} aria-describedby={why ? id : undefined}
      onClick={() => act("burn")}>Burn this session</button>
    {why && <span id={id} className="quiet">{why}</span>}
  </>;
}

/** How much of a CLI's plan is used. Nothing if it never says. `named`: with the CLI's name above it. */
export function Usage({cli: c, named}: {cli: Schemas["Cli"]; named?: boolean}) {
  const {busy, said, send} = useSend();
  const known = usageLimits(c.limits).length > 0, check = c.usage_check, checking = Boolean(check && !check.error);
  if (!known && c.refresh === "none") return null;
  const failed = said.bad ? said.text : check?.error ?? "";
  return (
    <div className="usage" role="group" aria-label={`${c.label} usage`}>
      {named && <h3>{c.label}{" "}{c.state === "off" && <span className="tag">Off</span>}</h3>}
      {known ? <Limits limits={c.limits} /> : <p className="quiet">No usage reading yet.</p>}
      {c.burn && <p>{burnEnds(c.burn)}</p>}
      {c.refresh !== "none" && <p className="quiet">
        Read after runs here. Use elsewhere shows after the next one, or a refresh. {REFRESH[c.refresh]}
      </p>}
      <div className="bar">
        {c.refresh !== "none" && <button type="button" disabled={busy || checking} aria-label={`Refresh the ${c.label} usage`}
          onClick={() => void send(() => request("post", "/clis/{name}/{action}", {params: {name: c.name, action: "refresh-usage"}}))}>
          {checking ? "Checking…" : "Refresh usage"}
        </button>}
      </div>
      <Note said={{text: failed && !checking ? `Not refreshed. ${failed}` : "", bad: true}} />
    </div>
  );
}
