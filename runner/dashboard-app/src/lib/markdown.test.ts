import {render} from "@testing-library/react";
import {createElement} from "react";
import {HashRouter} from "react-router";
import {describe, expect, test} from "vitest";
import {markdown} from "./markdown";

const page = (text: string) =>
  render(createElement(HashRouter, null, createElement("div", {id: "md"}, markdown(text)))).container.querySelector("#md")!;
// The page is read back as text only to compare it.
const html = (text: string) => new XMLSerializer().serializeToString(page(text))
  .replace(/^<div[^>]*>|<\/div>$/g, "").replaceAll(' target="_blank" rel="noopener noreferrer"', "").replaceAll(" />", ">");

describe("Markdown", () => {
  test("blocks", () => {
    expect(html("## Title\none\ntwo\n\n---\n> quoted\n\n```py\n<b> *x*\n```\nend")).toBe(
      "<h4>Title</h4><p>one<br>two</p><hr><blockquote><p>quoted</p></blockquote>"
      + "<pre><code>&lt;b&gt; *x*</code></pre><p>end</p>");
  });

  test("lists", () => {
    const got = page("- a\n  - b\n- [x] done\n- [ ] open\n\n3. three\n4. four");
    expect(got.querySelector("ul > li")?.textContent).toBe("ab");
    expect(got.querySelector("ul ul > li")?.textContent).toBe("b");
    expect([...got.querySelectorAll("input")].map((i) => [i.checked, i.disabled])).toEqual([[true, true], [false, true]]);
    expect(got.querySelector("ol")?.start).toBe(3);
    expect(got.querySelectorAll("ol > li")).toHaveLength(2);
  });

  test("tables and details", () => {
    const got = page("| a | b |\n|---|:-:|\n| `x|y` | 2 |\n\n<details><summary>More</summary>\n\n~~~~\n</details>\n~~~~\n\n"
      + "</details>\nafter");
    expect([...got.querySelectorAll("th, td")].map((c) => c.textContent)).toEqual(["a", "b", "x|y", "2"]);
    expect(got.querySelector("summary")?.textContent).toBe("More");
    expect(got.querySelector("details pre")?.textContent).toBe("</details>");
    expect(got.lastElementChild?.textContent).toBe("after");
  });

  test("inline", () => {
    expect(html(String.raw`**b** *i* ~~s~~ ${"`*c*`"} \*n\* snake_case_name <!-- gone -->queue task 10001`)).toBe(
      "<p><strong>b</strong> <em>i</em> <del>s</del> <code>*c*</code> *n* snake_case_name "
      + '<a href="#/task/10001" data-discover="true">queue task 10001</a></p>');
  });

  test("links", () => {
    const got = page("[x](https://e.test/a_(b)) https://e.test/z. ![pic](https://e.test/i.png)");
    expect([...got.querySelectorAll("a")].map((a) => a.getAttribute("href")))
      .toEqual(["https://e.test/a_(b)", "https://e.test/z", "https://e.test/i.png"]);
    expect([...got.querySelectorAll("a")].every((a) => a.rel === "noopener noreferrer")).toBe(true);
  });

  test("a link in a link is text", () => {
    const got = page("[https://e.test/in](https://e.test/out) [![pic](https://e.test/i.png)](https://e.test/run)");
    expect([...got.querySelectorAll("a")].map((a) => [a.getAttribute("href"), a.textContent]))
      .toEqual([["https://e.test/out", "https://e.test/in"], ["https://e.test/run", "pic"]]);
  });

  test.each([
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "[x](javascript:alert(1))",
    "[x](JaVaScRiPt:alert(1)) <javascript:alert(1)>",
    "![x](data:text/html,1)",
    "<details open ontoggle=alert(1)><summary onclick=x>s</summary>\n\nx\n</details>",
    "[x](//evil.test) [y](#/other) [z](/api/state) [w](#/task/1/../../x)",
  ])("nothing active gets through: %s", (text) => {
    for (const node of page(text).querySelectorAll("*")) {
      expect(["P", "BR", "DETAILS", "SUMMARY"]).toContain(node.tagName);
      expect(node.attributes).toHaveLength(0);
    }
  });

  test("hostile text is quick", () => {
    const n = 60_000;
    for (const s of ["> ", "- ", "[", "*", "`", "``` ", "<!--", "<details>", "_a", "|", "**a ", "<details>\n", "- \n ", "[a](",
      "`a``", "https://", "\\", "  - a\n    ", "a\n", "<!--x-->a\n", "|-|\n", "[![a](b)"]) {
      markdown(s.repeat(n).slice(0, n));
    }
  }, 20_000);
});
