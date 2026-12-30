"""A stand-in for systemd-creds, which only Linux has. It encodes and doesn't encrypt, but it does check the name."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = r"""#!/bin/sh
[ "$2 $4 $5" = "--user - -" ] || exit 2
name=${3#--name=}
case $1 in
encrypt) printf 'sealed:%s:' "$name"; base64 | tr -d '\n' ;;
decrypt)
  text=$(cat)
  case $text in
  "sealed:$name:"*) printf %s "${text#"sealed:$name:"}" | base64 -d ;;
  *) echo "Failed to decrypt" >&2; exit 1 ;;
  esac ;;
esac
"""


def install(test: unittest.TestCase) -> Path:
    """Put it on the PATH for this test, with a runtime folder of its own. Returns that folder."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    home = Path(tmp.name)
    for name in ("bin", "run"):
        (home / name).mkdir()
    tool = home / "bin/systemd-creds"
    tool.write_text(SCRIPT)
    tool.chmod(0o755)
    env = {"PATH": f"{home / 'bin'}:{os.environ['PATH']}", "XDG_RUNTIME_DIR": str(home / "run")}
    patch = mock.patch.dict(os.environ, env)
    patch.start()
    test.addCleanup(patch.stop)
    return home / "run"
