import {useLayoutEffect, useRef} from "react";
import {useActivity} from "../api/queries";
import {shortTime} from "../lib/time";

/** What the agent did or is doing in one run. It stays at the newest line, unless you scrolled up. */
export function Activity({log, live}: {log: string; live: boolean}) {
  const {data, error} = useActivity(log, live);
  const box = useRef<HTMLOListElement>(null);
  const atEnd = useRef(true);
  useLayoutEffect(() => {
    if (box.current && atEnd.current) box.current.scrollTop = box.current.scrollHeight;
  }, [data]);

  const say = !data ? (error ? error.message : "Loading…")
    : data.missing ? (live ? "Preparing…" : "The log of this run is gone.")
    : data.cut ? "Earlier activity isn't shown." : "";
  return (
    <ol className="feed" ref={box} tabIndex={0} aria-label="What the agent did"
      onScroll={(e) => {
        const {scrollHeight, scrollTop, clientHeight} = e.currentTarget;
        atEnd.current = scrollHeight - scrollTop - clientHeight < 40;
      }}>
      {say && <li className="tool"><time /><span className="body">{say}</span></li>}
      {data?.items.map((i, n) => (
        <li key={n} className={i.kind}>
          <time>{shortTime(i.at)}</time>
          <span className="body">{i.tool && <><b>{i.tool}</b> </>}{i.text}</span>
        </li>
      ))}
    </ol>
  );
}
