"""The documentation: links that lead somewhere, and an entry for each problem that a runner can have."""

import ast
import re
import subprocess
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
PAGES = [*sorted(ROOT.glob("*.md")), *sorted(DOCS.rglob("*.md")), *sorted((ROOT / "examples").rglob("*.md"))]
LINK = re.compile(r"\]\((?!https?:|mailto:)([^)\s]*)\)")
OWN = re.compile(
    r"\]\(https://github\.com/AndyG-0/agentdiner/(?:blob|tree)/main/([^)\s]*)\)"
)  # out of docs/, for the site
NAMED = re.compile(r"(?<!trunk/)\bdocs/[\w./-]+\.md(?:#[\w-]+)?")  # in code, for people to open
CODE = {".py", ".sh", ".ts", ".tsx", ".toml", ".yml", ".md"}


def prose(page: Path) -> str:
    return re.sub(r"(?ms)^ *```.*?^ *```", "", page.read_text())


def anchors(page: Path) -> set[str]:
    """As GitHub makes them from the headings, and the ones that a page names itself."""
    text, out = prose(page), set()
    for title in re.findall(r"(?m)^#+ (.+)$", text):
        plain = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", title).strip().lower()
        out.add(re.sub(r"[^\w\- ]", "", plain).replace(" ", "-"))
    return out | set(re.findall(r'<a id="([^"]+)">', text))


def broken(at: Path, anchor: str) -> bool:
    return not at.exists() or bool(anchor and at.suffix == ".md" and anchor not in anchors(at))


class Links(unittest.TestCase):
    def test_links_between_pages(self) -> None:
        for page in PAGES:
            for link in LINK.findall(prose(page)):
                path, _, anchor = link.partition("#")
                with self.subTest(page=str(page.relative_to(ROOT)), link=link):
                    self.assertFalse(broken((page.parent / path).resolve() if path else page, anchor))

    def test_links_to_this_repo_on_github(self) -> None:
        for page in PAGES:
            for link in OWN.findall(prose(page)):
                path, _, anchor = link.partition("#")
                with self.subTest(page=str(page.relative_to(ROOT)), link=link):
                    self.assertFalse(broken(ROOT / path, anchor))

    def test_pages_that_the_code_names(self) -> None:
        files = subprocess.run(["git", "-C", ROOT, "ls-files"], capture_output=True, text=True, check=True).stdout
        for name in files.splitlines():
            file = ROOT / name
            if file.suffix not in CODE or name.startswith("runner/tests/") or "/dist/" in name or not file.is_file():
                continue  # the tests have made-up ones
            for link in NAMED.findall(file.read_text()):
                path, _, anchor = link.partition("#")
                with self.subTest(file=name, link=link):
                    self.assertFalse(broken(ROOT / path, anchor))

    def test_the_index_has_every_page(self) -> None:
        listed = {(DOCS / link.partition("#")[0]).resolve() for link in LINK.findall(prose(DOCS / "manual.md"))}
        for part in ("getting-started", "guides", "reference"):
            self.assertEqual(set((DOCS / part).glob("*.md")) - listed, set())


class Site(unittest.TestCase):
    """What the documentation site (zensical.toml) needs, and its strict build doesn't check."""

    def test_the_menu_has_every_page(self) -> None:
        def pages(item: object) -> list[str]:
            if isinstance(item, dict):
                item = list(item.values())
            return [p for i in item for p in pages(i)] if isinstance(item, list) else [str(item)]

        nav = pages(tomllib.loads((ROOT / "zensical.toml").read_text())["project"]["nav"])
        self.assertEqual(sorted(nav), sorted(str(p.relative_to(DOCS)) for p in DOCS.rglob("*.md")))

    def test_lists_look_like_lists_there(self) -> None:
        """GitHub is happy with less, but there such a list becomes one paragraph."""
        for page in DOCS.rglob("*.md"):
            before, in_list = "", False
            for line in prose(page).splitlines():
                item = re.match(r"( *)(?:[-*]|\d+\.) ", line)
                with self.subTest(page=str(page.relative_to(ROOT)), line=line):
                    if item and item[1]:
                        self.assertEqual(len(item[1]) % 4, 0, "indent it by four spaces")
                    elif item:
                        self.assertTrue(
                            in_list or not before.strip() or before[0] == "#", "put an empty line before it"
                        )
                in_list = bool(item) or (in_list and (not line.strip() or line[0] == " "))
                before = line


def words(node: ast.AST | None) -> set[str]:
    return (
        {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)} if node else set()
    )


def problem_ids() -> set[str]:
    """Every id that admin.py's checks and health.problem() are called with."""
    out = {"machine", "login", "server"}  # the default of a check, and what runner.py gets from needs()
    for name in ("admin.py", "runner.py", "worker_service.py"):
        for call in ast.walk(ast.parse((ROOT / "runner/bin" / name).read_text())):
            if not isinstance(call, ast.Call):
                continue
            func = call.func
            if isinstance(func, ast.Name) and func.id == "fail":
                given = {k.arg: k.value for k in call.keywords}
                out |= words(given.get("id") or (call.args[2] if len(call.args) > 2 else None))
            elif isinstance(func, ast.Attribute) and func.attr == "problem" and len(call.args) > 1:
                if isinstance(func.value, ast.Name) and func.value.id in ("health", "H"):
                    out |= words(call.args[0]) if isinstance(call.args[0], ast.Constant) else set()
    return out


class Problems(unittest.TestCase):
    def test_each_has_its_entry(self) -> None:
        """The dashboard links to them."""
        ids = problem_ids()
        self.assertLessEqual({"offline", "job", "update", "podman-machine", "disk"}, ids)  # so the search still works
        self.assertEqual(ids - anchors(DOCS / "guides/fix-a-runner.md"), set())
