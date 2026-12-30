#!/bin/sh
# Spike S2: if Claude Code runs the status line in -p mode, keep its JSON (it carries rate_limits.seven_day
# .used_percentage/.resets_at) where the runner can read it. If it never runs, the runner falls back to config.
cat > /out/.statusline.tmp 2>/dev/null && mv /out/.statusline.tmp /out/statusline.json
echo ""
