#!/usr/bin/env bash
# Does a new install work? Follows the README's own commands on an empty Debian 13 VM, then goes through setup without
# its GitHub and Claude logins: server check, settings, image, services, dashboard, and the proxy that limits the network.
# No account or token is needed, and no agent runs. The VM can't see this computer's files and is deleted at the end.
# Needs Lima (https://lima-vm.io) and a few minutes.
# Usage: scripts/test-install.sh [--keep] [stable|test|edge|a branch on GitHub]
set -euo pipefail
cd "$(dirname "$0")/.."
keep=""
if [[ "${1:-}" == "--keep" ]]; then keep=1; shift; fi
ref="${1:-stable}"
[[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || { echo "usage: $0 [--keep] [channel or branch]" >&2; exit 2; }
command -v limactl >/dev/null || { echo "install Lima first: https://lima-vm.io" >&2; exit 2; }
vm="agentdiner-install-$$"
tmp="$(mktemp -d)"

finish() {
  code=$?
  rm -rf "$tmp"
  if [[ -n "$keep" ]]; then
    echo "The VM is still there. Look: limactl shell --workdir / $vm   Delete: limactl delete -f $vm"
  else
    limactl delete -f "$vm" >/dev/null 2>&1 || true
  fi
  if (( code )); then echo "FAILED: a new install of $ref doesn't work (see above)"; else echo "PASSED: a new install of $ref works"; fi
}
trap finish EXIT

# The README's commands as they are, so that a mistake in them fails here. Two lines are for a person, not a script: the
# one that opens the other user's shell, and setup itself.
block() {
  awk -v want="$1" '/^## /{on = $0 == "## Install"} on && /^```$/{code = 0} code && n == want; on && /^```sh$/{code = 1; n++}' README.md
}
{
  echo 'set -euxo pipefail'
  echo "echo 'APT::Get::Assume-Yes \"true\";' | sudo tee /etc/apt/apt.conf.d/90yes >/dev/null"
  echo 'export DEBIAN_FRONTEND=noninteractive'
  block 1
  block 2 | grep -v '^sudo machinectl shell'
} > "$tmp/root.sh"
{
  echo 'set -euxo pipefail'
  block 3 | grep -v '^app/agentdiner setup$' | sed "s#--branch stable#--branch $ref#"
} > "$tmp/user.sh"
for want in "root.sh:apt install" "root.sh:useradd" "user.sh:--branch $ref "; do
  grep -q -- "${want#*:}" "$tmp/${want%%:*}" || { echo "README.md's install steps changed: update $0" >&2; exit 1; }
done

cat >> "$tmp/user.sh" <<'USER'
set +x
python3 -B - <<'PY'
# Setup's own steps, with made-up logins. What asks GitHub is left out: bot_login, publish, repo_access, the dry run.
import builtins, json, subprocess, sys, time, tomllib, urllib.error, urllib.request
from pathlib import Path

home = Path("/srv/agent-runner")
sys.path.insert(0, str(home / "app/runner/bin"))
import admin, egress, runner

server = admin.Server(home)
setup = admin.Setup(server)
if not admin.show(admin.system_checks(admin.FIRST_BUILD_GB)):
    sys.exit("setup's check of the server failed")
for name in ("secrets", "mirrors", "work", "logs", "state"):
    (home / name).mkdir(exist_ok=True)
server.secrets.chmod(0o700)
admin.write_secret(server.secrets / "gh-bot.env", "GH_TOKEN=not-a-token\n")
admin.write_secret(server.secrets / "claude.env", "CLAUDE_CODE_OAUTH_TOKEN=not-a-token\n")
(home / "PAUSE").write_text("# install test\n")
setup.bot = {"login": "octo-bot"}
subprocess.run(["git", "init", "-q", "-b", "main", str(server.queue)], check=True)

answers = {"A repo,": ["octocat/webapp", ""], "  Command that prepares": ["npm ci"], "  Command that has": ["npm test"],
           "This server's address": ["127.0.0.1"]}


def answer(question=""):
    """What a person would type. Enter, so the default, for every question that isn't listed."""
    found = next((a for start, a in answers.items() if question.startswith(start)), None)
    text = found.pop(0) if found else ""
    print(f"{question}{text}")
    return text


builtins.input = answer
setup.first_files("octocat", "octocat/my-queue")
setup.local_settings()
setup.store()
print((home / "local.toml").read_text())
for script, *args in (["install.sh", "octocat/my-queue"], ["install-dashboard.sh"]):
    if server.script(script, *args):
        sys.exit(f"{script} failed")

cfg = admin.clis.routing.fill_old(server.config())
url = f"http://127.0.0.1:{cfg['dashboard']['port']}/"
for left in range(10, -1, -1):
    try:
        with urllib.request.urlopen(url, timeout=5) as page:
            if b"<html" not in page.read().lower():
                sys.exit(f"{url} isn't the dashboard")
            break
    except OSError as e:
        if not left:
            sys.exit(f"the dashboard doesn't answer: {e}")
        time.sleep(1)
print("ok    the dashboard answers")

# The agent's container: what is on the list works, what isn't is refused, and there is no way around the proxy.
PROBE = """
import json, socket, urllib.error, urllib.request
def get(url):
    try:
        return urllib.request.urlopen(url, timeout=20).status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError as e:
        return str(e)
def direct():
    try:
        socket.create_connection(("1.1.1.1", 443), 5).close()
        return True
    except OSError:
        return False
print(json.dumps({"listed": get("https://github.com/"), "other": get("https://example.com/"),
                  "private": get("http://192.168.5.2/"), "direct": direct()}))
"""
user = f"--userns=keep-id:uid={runner.AGENT_UID},gid={runner.AGENT_UID}"
image, env = cfg["claude"]["image"], runner.clean_env()
rules = egress.rules({"mode": "block"}, {}, ("api.anthropic.com",))
with egress.gate("install-test", image, rules, home / "work/install-test", user, "api.anthropic.com", env, block=True) as net:
    run = subprocess.run(["podman", "run", "--rm", "-i", user, *net, image, "python3", "-"], input=PROBE, env=env,
                         capture_output=True, text=True)
if run.returncode:
    sys.exit(f"the agent's container failed: {run.stderr[-800:]}")
got = json.loads(run.stdout)
if not (got["listed"] == 200 and "403" in str(got["other"]) and got["private"] == 403 and not got["direct"]):
    sys.exit(f"the network limits don't work: {got}")
print("ok    the network limits work")
PY
USER

echo "== An empty Debian 13"
limactl start --tty=false --name="$vm" --plain --cpus=4 --memory=6 --disk=40 template:debian-13 > "$tmp/vm.txt" 2>&1 \
  || { tail -20 "$tmp/vm.txt" >&2; exit 1; }
limactl copy "$tmp/root.sh" "$tmp/user.sh" "$vm:/tmp/"
echo "== The README's commands"
limactl shell --workdir / "$vm" bash /tmp/root.sh > "$tmp/root.txt" 2>&1 || { tail -30 "$tmp/root.txt" >&2; exit 1; }
echo "== As agent-runner: clone, settings, image, services, dashboard, network"
# machinectl passes on neither the exit code nor always all of the output, so both go through files.
limactl shell --workdir / "$vm" bash -c '
  chmod 644 /tmp/user.sh
  sudo machinectl -q shell agent-runner@ /bin/bash -c "bash /tmp/user.sh > ~/install.txt 2>&1; echo \$? > ~/install.code" </dev/null >/dev/null
  sudo cat /home/agent-runner/install.txt
  exit "$(sudo cat /home/agent-runner/install.code)"' > "$tmp/user.txt" 2>&1 || { tail -60 "$tmp/user.txt" >&2; exit 1; }
grep -E '^(ok|warn|FAIL) |^channel' "$tmp/user.txt"
