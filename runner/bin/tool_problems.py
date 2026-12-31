"""The commands that an agent couldn't run: refused by the permission rules, or not in the image. For the dashboard's
Metrics page, as the owner can change both. Stdlib only.

Only a short name of the command is kept (`docker compose`, `uvx actionlint`), never its arguments: those can hold
anything. This is a reading of shell commands with regular expressions, so it is a good guess, not a parser.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator

REFUSED, MISSING = "refused", "missing"
WORDS = ('"tool_use', '"tool_result"')  # what the messages that find() needs have in them, for Cli.read()

# How the CLIs say that a rule refused a call: Claude Code, OpenCode, agy.
DENIED = re.compile(
    r"\s*(?:<tool_use_error>)?\s*(?:Permission to use \S+ .{0,20000}?has been denied"
    r"|The user has specified a rule which prevents you|permission check failed)",
    re.S,
)
NAME = r"([A-Za-z0-9_][\w.+-]*)"  # no path: a missing .venv/bin/x is the repo's setup, not the image
NOT_FOUND = re.compile(
    rf"^(?:\S+: (?:line \d+: |\d+: )?{NAME}: command not found"
    rf"|\S+: \d+: {NAME}: not found"  # dash, which is the image's sh
    rf"|(?:\S*/)?env: ['‘]?{NAME}['’]?: No such file or directory)\s*$",
    re.M,
)

COMMAND_MAX = 50_000  # characters: a longer one isn't looked into
HEREDOC = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(['\"]?)([\w.-]+)\1([^\n]*)\n(?:.*?^[ \t]*\2[ \t]*$|.*)", re.S | re.M)
ARITHMETIC = re.compile(r"\$\(\([^()]*\)\)")
INNER = re.compile(r"[$<>]\(([^()]*)\)")  # $(…), <(…)
INNER_DEPTH = 20
QUOTED = re.compile(r"""\\.|"(?:\\.|[^"\\])*"|'[^']*'""", re.S)
TOKEN = re.compile(
    r"""(?P<space>[ \t\r]+|\\\n|\#[^\n]*)
    |(?P<redirect>(?:\d+(?=[<>])|&(?=>))?[<>]+[&|]?)
    |(?P<end>[;|&()\n]+)
    |(?P<word>(?:\\.|'[^']*'|"(?:\\.|[^"\\])*"|[^\s;|&()<>'"\\])+)""",
    re.S | re.X,
)
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time", "nohup"}  # a command follows
NO_COMMAND = {"for", "case", "select", "function", "done", "fi", "esac", "}"}

# Programs that Claude Code runs without a rule, or that are part of the shell. When a command with one of these was
# refused, something else in it was the reason.
UNRULED = set(
    "cd echo printf pwd true false test [ [[ ]] : set unset export local read shift exit return break continue wait "
    "ls cat head tail wc grep egrep fgrep rg find sed sort uniq cut tr diff cmp comm stat du df which type command "
    "basename dirname realpath readlink sleep date whoami id uname file seq nl tac paste column".split()
)
# Programs whose first argument says what they do, as in `Bash(git status *)`.
WITH_SUBCOMMAND = set(
    "git gh docker podman docker-compose kubectl helm terraform npm pnpm yarn corepack bun deno cargo go rustup uv pip "
    "pip3 poetry pdm hatch gem bundle composer dotnet mvn gradle brew apt apt-get systemctl".split()
)
SUBCOMMAND = re.compile(r"[a-z][a-z0-9-]*|--?[A-Za-z][A-Za-z-]*")
RUNNERS = {"uvx", "npx", "bunx", "pipx"}  # they fetch a program and run it: that one's name matters
RUNNER_VALUES = {"--from", "--with", "--python", "-p", "--package", "--index-url", "--registry", "--spec"}
SHOWN = re.compile(r"[\w@.+/-]+(?: [\w@.+/-]+){0,2}")
SHOWN_MAX = 60


def _parts(command: str) -> list[list[str]] | None:
    """The simple commands in a shell command, as lists of words. None if it can't be read."""
    if len(command) > COMMAND_MAX:
        return None
    text = QUOTED.sub(lambda m: m[0].replace("(", "_") if m[0][0] == "'" else m[0], HEREDOC.sub(r"\3\n", command))
    todo = [ARITHMETIC.sub("0", text)]  # in single quotes, "$(" is only text
    out: list[list[str]] = []
    for _ in range(INNER_DEPTH):  # from the inside out
        todo += INNER.findall(todo[0])
        todo[0] = INNER.sub("_", todo[0])
    for text in todo:
        words: list[str] = []
        at, skip = 0, False
        while at < len(text):
            token = TOKEN.match(text, at)
            if not token:
                return None  # a quote without its end
            at = token.end()
            if token["end"]:
                out.append(words)
                words, skip = [], False
            elif token["redirect"]:
                skip = True  # the file's name
            elif token["word"] and not skip:
                words.append(token["word"])
            elif token["word"]:
                skip = False
        out.append(words)
    return [p for p in map(_strip, out) if p]


def _strip(words: list[str]) -> list[str]:
    """Without what can stand before a program."""
    while words:
        if words[0] in NO_COMMAND:
            return []
        if words[0] in KEYWORDS or ASSIGNMENT.match(words[0]):
            words = words[1:]
        elif words[0] == "timeout":
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[2 if words[0] in ("-k", "-s") else 1 :]
            words = words[1:]  # the time
        else:
            break
    return words


def _name(words: list[str]) -> str:
    """A short name for a command, in the form that a rule starts with. '' if it has none that is safe to show."""
    program, args = words[0].strip("'\""), words[1:]
    if program.startswith("/"):
        program = program.rsplit("/", 1)[1]
    more = ""
    if program in WITH_SUBCOMMAND:
        more = args[0] if args and SUBCOMMAND.fullmatch(args[0]) else ""
    elif program in RUNNERS:
        skip = False
        for arg in args:
            if not skip and not arg.startswith("-") and arg != "run":
                more = arg.strip("'\"").split("@")[0] or arg
                break
            skip = arg in RUNNER_VALUES
    elif re.fullmatch(r"python[\d.]*", program) and args[:1] == ["-m"] and len(args) > 1:
        more = f"-m {args[1]}"
    for name in (f"{program} {more}".strip(), program):
        if name != "_" and len(name) <= SHOWN_MAX and SHOWN.fullmatch(name):
            return name
    return ""


def _patterns(rules: object) -> list[re.Pattern[str]]:
    """The `Bash(...)` ones among Claude Code's permission rules."""
    out = []
    for rule in rules if isinstance(rules, list) else []:
        if rule == "Bash":
            rule = "Bash(*)"
        if found := re.fullmatch(r"Bash\((.*)\)", str(rule), re.S):
            text = re.sub(r":\*$", " *", found[1])
            start = text.removesuffix(" *")
            tail = r"(?:\s.*)?" if start != text else ""  # `ls *` is also about `ls` alone
            out.append(re.compile(".*".join(map(re.escape, start.split("*"))) + tail, re.S))
    return out


def _covered(words: list[str], patterns: list[re.Pattern[str]]) -> bool:
    text = " ".join(words)
    return any(p.fullmatch(text) for p in patterns)


def _forbidden(words: list[str], deny: list[re.Pattern[str]]) -> bool:
    """Whether a deny rule is about this, also as `git -C folder push`."""
    plain = [w for w in words[1:] if SUBCOMMAND.fullmatch(w) and not w.startswith("-")]
    return _covered(words, deny) or bool(plain) and _covered([words[0], plain[0]], deny)


def _blamed(command: str, allow: list[re.Pattern[str]], deny: list[re.Pattern[str]]) -> set[str]:
    """What a refusal of this command was about. None of it if that was a deny rule, which is as it should be."""
    parts = _parts(command)
    if parts is None:
        return {""}
    if any(_forbidden(p, deny) for p in parts):
        return set()
    names = {_name(p) for p in parts if p[0] not in UNRULED and not _covered(p, allow)}
    return names - {""} or {""}


def _programs(command: str) -> set[str]:
    out = set()
    for words in _parts(command) or []:
        out.add(words[0].strip("'\""))
        if re.fullmatch(r"(?:\S*/)?(?:ba|z)?sh", words[0]) and len(words) > 2 and re.fullmatch(r"-\w*c", words[1]):
            out |= {p[0] for p in _parts(words[2].strip("'\"")) or []}  # how Codex runs every command
    return out


def _text(content: object) -> str:
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else ""


def _blocks(messages: Iterable[dict]) -> Iterator[dict]:
    for msg in messages:
        message = msg.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        yield from (b for b in content if isinstance(b, dict)) if isinstance(content, list) else ()


def find(messages: Iterable[dict], rules: dict) -> Counter[tuple[str, str]]:
    """How many calls had each (problem, tool). `messages`: a run's, in the common form (clis/base.py). `rules`: the
    `permissions` it ran with. The tool is '' if it isn't clear what was refused."""
    allow, deny = _patterns(rules.get("allow")), _patterns(rules.get("deny"))
    asked: dict[str, str] = {}  # the id of a call -> its command
    out: Counter[tuple[str, str]] = Counter()
    for block in _blocks(messages):
        if block.get("type") == "tool_use" and block.get("name") == "Bash":
            args = block.get("input")
            asked[str(block.get("id"))] = str(args.get("command") or "") if isinstance(args, dict) else ""
        elif block.get("type") == "tool_result" and (command := asked.pop(str(block.get("tool_use_id")), "")):
            text, failed = _text(block.get("content")), bool(block.get("is_error"))
            if failed and DENIED.match(text):
                out.update((REFUSED, name) for name in _blamed(command, allow, deny))
                continue
            gone = {next(filter(None, m.groups())) for m in NOT_FOUND.finditer(text)}
            if gone and not failed:  # `x | tail` works without x. But the text can also be from a log that was read
                gone &= _programs(command)
            out.update((MISSING, name) for name in gone if len(name) <= SHOWN_MAX)
    return out
