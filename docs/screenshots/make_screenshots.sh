#!/usr/bin/env bash
# Regenerate the documentation images in docs/images.
# Needs: gwf-builder installed (the `gwf builder` subcommand), Node >= 22 and Chrome (CHROME=/path/to/chrome if not on macOS).
# Runs examples/local-run with gwf's local backend so the "measured usage" images show real data.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
out="$root/docs/images"
mkdir -p "$out"
pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT

# 1. Run the local example so its gwf logs contain measured usage.
cd "$root/examples/local-run"
gwf -b local workers -n 4 >/dev/null 2>&1 & pids+=($!)
until gwf -b local status >/dev/null 2>&1; do sleep 0.3; done
gwf -b local run >/dev/null
while gwf -b local status 2>&1 | grep -qiE "submitted|running"; do sleep 0.5; done

# 2. Start editors and viewers on fixed ports.
start() { (cd "$1" && shift && exec gwf builder "$@" --no-browser) >/dev/null 2>&1 & pids+=($!); }
start "$root/examples/branching" edit workflow.py --port 18801
start "$root/examples/local-run" edit workflow.py --port 18802
start "$root/examples/branching" view workflow.py --port 18803
start "$root/examples/local-run" view workflow.py --port 18804
start "$root/examples/local-run" view workflow.py --port 18805 --expand
sleep 2

# 3. Screenshots of the web pages.
ROOT="$root" node "$root/docs/screenshots/shoot.mjs" "$out" \
  http://127.0.0.1:18801/ http://127.0.0.1:18802/ http://127.0.0.1:18803/ http://127.0.0.1:18804/ http://127.0.0.1:18805/

# 4. The PDF command, rendered to PNG for the web page (same graph as the PDF).
cd "$root/examples/branching"
gwf builder pdf -o "$out/branching.pdf"
python -c "from gwf_builder.graph import load_targets, to_dot; to_dot(load_targets('workflow.py'), title='workflow.py').render(outfile='$out/pdf-branching.png', format='png', cleanup=True)"
