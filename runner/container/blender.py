#!/opt/blender/bin/python
"""blender: run a script with Blender's own Python package (bpy), as `blender -b --python script.py -- args` does.

The image has no Blender program, only bpy: the same Blender, without a window. Unlike the program, a script that
fails ends with an error status.
"""

import runpy
import sys

USAGE = "usage: blender -b [--factory-startup] --python SCRIPT [-- ARGS...]   (or --version; there is no window here)"


def script_of(argv: list[str]) -> str | None:
    """The script to run, or None for --version. Anything else that Blender could do is refused, not ignored."""
    own = argv[: argv.index("--")] if "--" in argv else list(argv)
    if own in (["--version"], ["-v"]):
        return None
    script = None
    while own:
        arg = own.pop(0)
        if arg in ("-P", "--python") and own and script is None:
            script = own.pop(0)
        elif arg not in ("-b", "--background", "--factory-startup"):
            sys.exit(f"blender: not supported here: {arg}\n{USAGE}")
    if script is None:
        sys.exit(USAGE)
    return script


def main() -> None:
    script = script_of(sys.argv[1:])
    # Before the script: bmesh and mathutils can only be imported after bpy.
    import bpy  # type: ignore[import-not-found]

    if script is None:
        print("Blender", bpy.app.version_string)
        return
    bpy.ops.wm.read_factory_settings()
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
