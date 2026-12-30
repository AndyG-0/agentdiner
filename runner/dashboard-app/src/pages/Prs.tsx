import {usePrs} from "../api/queries";
import {Count, List, Pending, nothing} from "../components/bits";
import {PrItem} from "../components/items";
import {useTitle} from "../lib/hooks";
import {GROUPS} from "../lib/labels";

export function Prs() {
  const query = usePrs();
  const prs = query.data?.prs ?? [];
  useTitle("PRs · claude-queue");
  return (
    <div className="stack">
      <h1>PRs</h1>
      {nothing(query) ? <Pending query={query} /> : !prs.length && <p className="quiet">The bot has no open PRs.</p>}
      {GROUPS.map(([id, title]) => {
        const own = prs.filter((p) => p.group === id);
        return own.length > 0 && (
          <section key={id} className="card">
            <h2>{title} <Count n={own.length} /></h2>
            <List items={own.map((p) => <PrItem key={p.key} pr={p} local />)} limit={Infinity} />
          </section>
        );
      })}
    </div>
  );
}
