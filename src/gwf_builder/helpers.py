"""Helpers that workflow files written by gwf-builder import: `from gwf_builder import measured, read_lines`."""

import shlex
import sys
from pathlib import Path


def read_lines(path):
    """The non-empty lines of a text file, without # comments."""
    lines = Path(path).read_text().splitlines()
    return [x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#")]


# measured() wraps a job's command so that, when the job ends, its wall time, CPU time and peak
# memory are appended to the job's gwf log. gwf-builder reads them back to colour the targets
# and suggest resources. Remove the measured(...) calls to run the commands unwrapped.
_MEASURE = """import json, resource, subprocess, sys, time
start = time.time()
code = subprocess.run(["bash", "-ec", sys.argv[1]]).returncode
use = resource.getrusage(resource.RUSAGE_CHILDREN)
rss_kb = use.ru_maxrss // (1024 if sys.platform == "darwin" else 1)
print("GWF-BUILDER-USAGE " + json.dumps({"exit": code, "elapsed": round(time.time() - start, 3),
      "cpu": round(use.ru_utime + use.ru_stime, 3), "maxrss_kb": rss_kb}), file=sys.stderr)
sys.exit(code)"""


def measured(command, container=False):
    # Outside containers use the Python gwf runs jobs with; inside an image the host's
    # Python may not run, so use the image's python3, or run unmeasured if it has none.
    python = "python3" if container else shlex.quote(sys.executable)
    run = python + " -c " + shlex.quote(_MEASURE) + ' "$_gwfb_cmd"'
    if container:
        run = "if command -v python3 >/dev/null 2>&1; then " + run + '; else bash -ec "$_gwfb_cmd"; fi'
    # read -d '' returns 1 at end of input, hence "|| true" under gwf's "set -e"
    return "IFS= read -r -d '' _gwfb_cmd <<'GWF_BUILDER_EOF' || true\n" + command + "\nGWF_BUILDER_EOF\n" + run + "\n"
