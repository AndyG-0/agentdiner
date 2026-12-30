// Markdown to React elements, for task texts and comments. It handles what the bot and you write on GitHub, not all of
// Markdown. Everything goes in as text through createElement(), never as HTML, and only SafeLink makes links.
import {Children, type ReactElement, type ReactNode, createElement} from "react";
import {SafeLink} from "../components/SafeLink";

const MD_DEPTH = 12; // deeper nesting stays plain text
const MD_FENCE = /^ {0,3}(`{3,}|~{3,})([^`]*)$/;
const MD_ITEM = /^( {0,40})([-*+]|\d{1,9}[.)])(?: +(.*))?$/;
const MD_HEADING = /^ {0,3}(#{1,6}) +(.*)$/;
// Every repeat has a limit, so that a hostile text can't hang the page.
const MD_INLINE = new RegExp([
  /\\(?<escaped>[!-/:-@[-`{-~])/,
  /(?<!`)(?<ticks>`{1,10})(?!`)(?<code>[^]{1,1000}?)(?<!`)\k<ticks>(?!`)/,
  /<!--[^]{0,1000}?-->/,
  /(?<br><br {0,3}\/?>)/,
  /!?\[(?<label>(?:[^[\]]|\[[^[\]]{0,100}\]){0,300})\]\(<?(?<url>[^\s()<>]{1,1000}(?:\([^\s()<>]{0,200}\)[^\s()<>]{0,200})?)>?(?: {1,3}"[^"\n]{0,200}")?\)/,
  /<(?<angle>https?:\/\/[^\s<>]{1,1000})>/,
  /(?<bare>https?:\/\/[^\s<>"'`\])|]{1,1000})/,
  /(?<!\w)(?<bold>\*\*|__)(?=\S)(?<strong>[^]{1,1000}?)(?<=\S)\k<bold>(?!\w)/,
  /~~(?=\S)(?<strike>[^~]{1,1000})~~/,
  /(?<![\w*])\*(?=[^\s*])(?<em>[^*]{1,1000})(?<=\S)\*(?![\w*])/,
  /(?<![\w_])_(?=[^\s_])(?<em2>[^_]{1,1000})(?<=\S)_(?!\w)/,
  /\bqueue task (?<task>\d{1,15})\b/,
].map((r) => r.source).join("|"), "g");

type Part = string | ReactElement;
type Item = {indent: string; mark: string; text: string};

// toArray() sets the keys. A hostile text can make more parts than a call can take as arguments, so none are spread.
const el = (tag: string, props: Record<string, unknown> | null, ...kids: (Part | Part[])[]) =>
  createElement(tag, {...props, children: kids.length ? Children.toArray(kids) : undefined});
const link = (url: string, kids: Part[]) => createElement(SafeLink, {url, children: Children.toArray(kids)});
const add = (out: Part[], parts: Part[]) => {
  for (const part of parts) out.push(part);
};

function itemOf(line: string | undefined): Item | null {
  const m = MD_ITEM.exec(line ?? "");
  return m && {indent: m[1] ?? "", mark: m[2] ?? "", text: m[3] ?? ""};
}

/** `linked`: inside a link already, so nothing in it becomes one. */
function inline(text: string, depth = 0, linked = false): Part[] {
  if (depth > 5) return [text];
  const out: Part[] = [];
  let plain = "", at = 0;
  const push = (...parts: Part[]) => {
    if (plain) out.push(plain);
    plain = "";
    out.push(...parts);
  };
  const linkTo = (url: string, kids: Part[]) => (linked ? push(...kids) : push(link(url, kids)));
  for (const m of text.matchAll(MD_INLINE)) {
    const g = m.groups ?? {};
    const em = g.em || g.em2;
    plain += text.slice(at, m.index);
    at = m.index + m[0].length;
    if (g.escaped) plain += g.escaped;
    else if (g.code) push(el("code", null, /^ .*[^ ].* $/s.test(g.code) ? g.code.slice(1, -1) : g.code));
    else if (g.br) push(el("br", null));
    else if (g.url) linkTo(g.url, inline(g.label || g.url, depth + 1, true));
    else if (g.angle) linkTo(g.angle, [g.angle]);
    else if (g.bare) {
      const url = g.bare.replace(/[.,;:!?*_~]{1,20}$/, "");
      linkTo(url, [url]);
      plain += g.bare.slice(url.length);
    } else if (g.strong) push(el("strong", null, inline(g.strong, depth + 1, linked)));
    else if (g.strike) push(el("del", null, inline(g.strike, depth + 1, linked)));
    else if (em) push(el("em", null, inline(em, depth + 1, linked)));
    else if (g.task) linkTo(`#/task/${g.task}`, [m[0]]);
  }
  plain += text.slice(at);
  if (plain) out.push(plain);
  return out;
}

function lines2nodes(lines: string[]): Part[] { // GitHub shows a line break in a comment as one
  return inline(lines.map((l) => l.trim()).join("\n")).flatMap((part) => typeof part !== "string" ? [part]
    : part.split("\n").flatMap((t, i): Part[] => (i ? [el("br", null), t] : [t])).filter((t) => t !== ""));
}

const isRule = (line: string) => /^(-{3,}|\*{3,}|_{3,})$/.test(line.replace(/ /g, "")) && !/^ {4}/.test(line);

function isTable(lines: string[], i: number): boolean {
  const line = lines[i] ?? "", next = lines[i + 1] ?? "";
  return line.includes("|") && next.includes("|") && next.includes("-") && /^[\s|:-]+$/.test(next);
}

function cells(line: string): Part[][] {
  const out: string[] = [];
  let cell = "", code = false;
  const row = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  for (let i = 0; i < row.length; i++) {
    if (row[i] === "\\" && row[i + 1] === "|") {
      cell += "|";
      i++;
      continue;
    }
    if (row[i] === "`") code = !code;
    if (row[i] === "|" && !code) {
      out.push(cell);
      cell = "";
    } else cell += row[i];
  }
  return [...out, cell].map((c) => inline(c.trim()));
}

// The last line of the block that starts at `i`: a fence, or <details> with whatever is in it.
function fenceEnd(lines: string[], i: number): number {
  const mark = MD_FENCE.exec(lines[i] ?? "")?.[1] ?? "```";
  const closes = (l: string) => {
    const t = l.trim();
    return t.length >= mark.length && t === mark.charAt(0).repeat(t.length);
  };
  let end = i + 1;
  while (end < lines.length && !closes(lines[end] ?? "")) end++;
  return end;
}

function detailsEnd(lines: string[], i: number): number {
  let open = 0;
  for (let j = i; j < lines.length; j++) {
    const line = lines[j] ?? "";
    if (j > i && MD_FENCE.test(line)) {
      j = fenceEnd(lines, j);
      continue;
    }
    open += line.split(/<details\b/i).length - line.split(/<\/details>/i).length;
    if (open <= 0) return j;
  }
  return lines.length - 1;
}

function details(lines: string[], depth: number): ReactElement {
  const text = lines.join("\n");
  let body = text.slice(text.indexOf(">") + 1);
  const end = body.toLowerCase().lastIndexOf("</details>");
  if (end >= 0) body = body.slice(0, end);
  const from = body.search(/<summary\b/i), to = body.search(/<\/summary>/i);
  let summary = "Details";
  if (from >= 0 && to > from) {
    summary = body.slice(body.indexOf(">", from) + 1, to).trim().replace(/<\/?(?:b|strong|i|em|code)>/gi, "");
    body = body.slice(0, from) + body.slice(to + "</summary>".length);
  }
  return el("details", null, el("summary", null, inline(summary)), blocks(body.split("\n"), depth + 1));
}

function list(lines: string[], start: number, first: Item, depth: number): [ReactElement, number] {
  const ordered = /\d/.test(first.mark), kind = first.mark.slice(-1);
  const items: ReactElement[] = [];
  let i = start;
  while (i < lines.length) {
    const item = itemOf(lines[i]);
    if (!item || item.indent.length > first.indent.length + 3 || item.mark.slice(-1) !== kind || isRule(lines[i] ?? "")) break;
    const at = item.indent.length, width = at + item.mark.length + 1, inner = [item.text];
    for (i++; i < lines.length; i++) {
      const line = lines[i] ?? "", indent = line.search(/\S/);
      if (indent < 0) {
        const next = lines[i + 1];
        if (next === undefined || next.search(/\S/) < Math.min(width, at + 2)) break;
        inner.push("");
      } else if (indent > at + 1) inner.push(line.slice(Math.min(indent, width)));
      else if (MD_ITEM.test(line) || startsBlock(lines, i) || lines[i - 1]?.trim() === "") break;
      else inner.push(line);
    }
    while (i < lines.length && !lines[i]?.trim() && itemOf(lines[i + 1])) i++;
    const box = /^\[([ xX])\] /.exec(item.text);
    if (box) inner[0] = item.text.slice(4);
    const nodes = blocks(inner, depth + 1, true);
    if (box) nodes.unshift(el("input", {type: "checkbox", disabled: true, readOnly: true, checked: box[1] !== " "}), " ");
    items.push(el("li", box && {className: "check"}, nodes));
  }
  const number = ordered ? parseInt(first.mark, 10) : 1;
  return [el(ordered ? "ol" : "ul", number !== 1 ? {start: number} : null, items), i];
}

function startsBlock(lines: string[], i: number): boolean {
  const line = lines[i] ?? "";
  return MD_FENCE.test(line) || MD_HEADING.test(line) || /^ {0,3}(>|<details\b|<!--)/i.test(line) || isRule(line)
    || isTable(lines, i);
}

function blocks(source: string[], depth: number, tight = false): Part[] {
  if (depth > MD_DEPTH) return [source.join("\n")];
  const out: Part[] = [], lines = [...source];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    if (!line.trim()) {
      i++;
      continue;
    }
    if (/^ {0,3}<!--/.test(line)) {
      let end = i;
      while (end < lines.length && !lines[end]?.includes("-->")) end++;
      const last = lines[end];
      if (last !== undefined) {
        const rest = last.slice(last.indexOf("-->") + 3);
        if (rest.trim()) lines[end] = rest;
        else end++;
        i = end;
        continue;
      }
    }
    if (MD_FENCE.test(line)) {
      const end = fenceEnd(lines, i);
      out.push(el("pre", null, el("code", null, lines.slice(i + 1, end).join("\n"))));
      i = end + 1;
      continue;
    }
    const heading = MD_HEADING.exec(line);
    if (heading) { // the page itself has h1 and h2
      out.push(el(`h${Math.min(6, (heading[1] ?? "").length + 2)}`, null, inline((heading[2] ?? "").trim())));
      i++;
      continue;
    }
    if (isRule(line)) {
      out.push(el("hr", null));
      i++;
      continue;
    }
    if (/^ {0,3}<details\b/i.test(line)) {
      const end = detailsEnd(lines, i);
      out.push(details(lines.slice(i, end + 1), depth));
      i = end + 1;
      continue;
    }
    if (/^ {0,3}>/.test(line)) {
      const inner: string[] = [];
      for (; i < lines.length && /^ {0,3}>/.test(lines[i] ?? ""); i++) inner.push((lines[i] ?? "").replace(/^ {0,3}> ?/, ""));
      out.push(el("blockquote", null, blocks(inner, depth + 1)));
      continue;
    }
    if (isTable(lines, i)) {
      const row = (tag: string, l: string) => el("tr", null, cells(l).map((c) => el(tag, null, c)));
      const body: ReactElement[] = [];
      for (i += 2; lines[i]?.includes("|"); i++) body.push(row("td", lines[i] ?? ""));
      out.push(el("div", {className: "table"},
        el("table", null, el("thead", null, row("th", line)), el("tbody", null, body))));
      continue;
    }
    const item = itemOf(line);
    if (item) {
      const [node, next] = list(lines, i, item, depth);
      out.push(node);
      i = Math.max(next, i + 1);
      continue;
    }
    const from = i++;
    while (i < lines.length && lines[i]?.trim() && !startsBlock(lines, i) && !itemOf(lines[i])) i++;
    const nodes = lines2nodes(lines.slice(from, i));
    if (nodes.length) add(out, tight ? nodes : [el("p", null, nodes)]);
  }
  return out;
}

export const markdown = (text: string): ReactNode[] => Children.toArray(
  blocks(text.replace(/\r\n?/g, "\n").replace(/\t/g, "    ").split("\n"), 0));
