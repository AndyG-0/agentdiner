import {expect, test} from "vitest";
import {metrics} from "../test/server";
import {asToml} from "./egress";

test("addresses as TOML: per repo, and for all repos if a run had none", () => {
  const [cdn, nas] = metrics().addresses!;
  expect(asToml([nas!])).toBe("");
  expect(asToml([{...cdn!, repos: ["me/site", "me/app"]}, {...cdn!, rule: "x.example.com:8443", repos: []}, {...cdn!, rule: "b.example.com"}])).toBe(
    `# config.toml
[egress]
allow = ["x.example.com:8443"]

# repos.toml: add each line to the table that the repo has
[repo."me/app"]
egress = ["cdn.example.com", "b.example.com"]

[repo."me/site"]
egress = ["cdn.example.com"]
`);
});
