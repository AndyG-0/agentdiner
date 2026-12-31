import type {Schemas} from "../api/client";

export type Address = Schemas["MetricsAddress"];

const quote = (rule: string) => JSON.stringify(rule);

/** An address as people write it: the port only if it isn't a usual one, and before the path if there is one. */
export const addressName = (a: Pick<Address, "host" | "port">) =>
  a.port === 80 || a.port === 443 ? a.host : a.host.replace(/(?=\/)|$/, `:${a.port}`);

/** The lines for the settings that allow these addresses: per repo, or for all of them if a run without a repo asked. */
export function asToml(addresses: Address[]): string {
  const everywhere = new Set<string>(), repos = new Map<string, string[]>();
  for (const a of addresses) {
    if (!a.rule) continue;
    if (!a.repos.length) everywhere.add(a.rule);
    for (const repo of a.repos) repos.set(repo, [...repos.get(repo) ?? [], a.rule]);
  }
  const list = (rules: Iterable<string>) => `[${[...rules].map(quote).join(", ")}]`;
  return [
    ...(everywhere.size ? [`# config.toml\n[egress]\nallow = ${list(everywhere)}\n`] : []),
    ...(repos.size ? ["# repos.toml: add each line to the table that the repo has\n"
      + [...repos].sort(([a], [b]) => a.localeCompare(b)).map(([repo, rules]) => `[repo.${quote(repo)}]\negress = ${list(rules)}\n`).join("\n")] : []),
  ].join("\n");
}
