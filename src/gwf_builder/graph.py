"""Load any gwf workflow file and turn its targets into a Graphviz graph."""

import hashlib
import json
import math
import os
import re
import runpy
import statistics
import subprocess
import sys
from collections import Counter
from pathlib import Path

import graphviz


def load_targets(path):
    """Run the workflow file in a fresh interpreter so each reload sees edited helper modules."""
    path = Path(path).resolve()
    proc = subprocess.run([sys.executable, "-m", "gwf_builder.graph", str(path)],
                          cwd=path.parent, capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "workflow failed")
    return json.loads(proc.stdout)


def group_of(name):
    # gwf.map and gwf-builder name parallel jobs <name>_<index>
    return re.sub(r"_\d+$", "", name)


def build_graph(targets, collapse=True):
    """Return ({node: job count}, {(source, target)}) at job or block level."""
    key = group_of if collapse else (lambda n: n)
    producer = {}
    for t in targets:
        for out in t["outputs"]:
            producer[os.path.normpath(os.path.join(t["working_dir"], out))] = t["name"]
    nodes = Counter(key(t["name"]) for t in targets)
    edges = set()
    for t in targets:
        for inp in t["inputs"]:
            src = producer.get(os.path.normpath(os.path.join(t["working_dir"], inp)))
            if src and key(src) != key(t["name"]):
                edges.add((key(src), key(t["name"])))
    return nodes, edges


USAGE_TAG = "GWF-BUILDER-USAGE "


def read_usage(root, name):
    """Usage line written by a finished, successful gwf-builder job, or None."""
    digest = hashlib.sha256(name.encode()).hexdigest()
    logs = Path(root, ".gwf", "logs")
    path = logs / digest[0] / digest[1] / f"{name}.stderr"  # gwf 3 log layout
    if not path.exists():
        return None
    with open(path, "rb") as f:
        f.seek(max(0, path.stat().st_size - 4096))  # the tag is on the last line
        tail = f.read().decode(errors="replace")
    for line in reversed(tail.splitlines()):
        if line.startswith(USAGE_TAG):
            usage = json.loads(line[len(USAGE_TAG):])
            return usage if usage.get("exit") == 0 else None
    return None


def slurm_usage(root):
    """{target: usage} of completed Slurm jobs, from the job ids gwf tracks and Slurm's `sacct`.

    Needs nothing in the workflow file. Empty when gwf never submitted to Slurm or sacct is missing.
    """
    try:
        tracked = json.loads(Path(root, ".gwf", "slurm-backend-tracked.json").read_text())
        out = subprocess.run(["sacct", "--jobs", ",".join(tracked.values()), "--parsable2", "--noheader",
                              "--format=JobID,State,Elapsed,TotalCPU,MaxRSS"],
                             capture_output=True, text=True, timeout=60, check=True).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    jobs = {}
    for line in out.splitlines():
        job_id, state, elapsed, cpu, rss = (line.split("|") + [""] * 5)[:5]
        job = jobs.setdefault(job_id.split(".")[0], {"state": "", "elapsed": 0, "cpu": 0, "rss": 0.0})
        if "." not in job_id:  # the job itself; its steps (.batch, .extern) only add memory
            job.update(state=state, elapsed=seconds(elapsed) or 0, cpu=seconds(cpu) or 0)
        job["rss"] = max(job["rss"], memory_kb(rss or "0k") or 0)
    return {name: {"exit": 0, "elapsed": j["elapsed"], "cpu": j["cpu"], "maxrss_kb": j["rss"]}
            for name, job_id in tracked.items() if (j := jobs.get(job_id)) and j["state"] == "COMPLETED"}


def executor_text(e):
    """gwf executor as the editor writes environments (conda:ENV, singularity:IMAGE, ...); "" for plain bash."""
    kind = type(e).__name__.lower()
    if e is None or kind == "bash":
        return ""
    project = getattr(e, "project", None)
    return f"{kind}:{getattr(e, 'env', None) or getattr(e, 'image', '')}" + (f"@{project}" if project else "")


def memory_kb(text):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmgt]?)b?\s*", str(text), re.I)
    if not m:
        return None
    return float(m.group(1)) * 1024 ** "kmgt".index((m.group(2) or "m").lower())


def seconds(text):
    """Slurm-style walltime: [D-]HH:MM:SS, HH:MM or minutes."""
    text = str(text).strip()
    days, _, text = text.rpartition("-")
    parts = [float(x) for x in text.split(":")] if re.fullmatch(r"[\d.:]+", text) else None
    if not parts:
        return None
    if len(parts) == 1 and not days:
        parts = [0, parts[0], 0]  # plain number = minutes
    elif len(parts) == 2 and not days:
        parts = [0] + parts  # MM:SS
    while len(parts) < 3:  # D-HH or D-HH:MM
        parts = parts + [0]
    return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def format_memory(kb):
    mb = max(100, math.ceil(kb / 1024))
    return f"{math.ceil(mb / 1024)}g" if mb >= 1024 else f"{math.ceil(mb / 100) * 100}m"


def format_walltime(s):
    s = max(300, math.ceil(s / 300) * 300)  # round up to 5 minutes
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:00"


def human_time(s):
    return "<1s" if s < 1 else f"{s:.0f}s" if s < 90 else f"{s / 60:.0f}m" if s < 5400 else f"{s / 3600:.1f}h"


def _summary(used, options):
    elapsed = sorted(u["elapsed"] for u in used)
    cores = [u["cpu"] / u["elapsed"] for u in used if u["elapsed"] > 0] or [0.0]
    rss = [u["maxrss_kb"] for u in used]
    requested = {k: options.get(k) for k in ("cores", "memory", "walltime")}
    req = {"cores": float(requested["cores"] or 1), "memory": memory_kb(requested["memory"] or ""),
           "walltime": seconds(requested["walltime"] or "")}
    peak = {"cores": max(cores), "memory": max(rss), "walltime": max(elapsed)}
    return {
        "measured": len(used),
        "elapsed": {"min": elapsed[0], "median": statistics.median(elapsed), "max": elapsed[-1]},
        "cores": {"median": statistics.median(cores), "max": peak["cores"]},
        "memory_kb": {"median": statistics.median(rss), "max": peak["memory"]},
        "requested": requested,
        # fraction of the request the hungriest job actually used
        "peak_share": {k: peak[k] / req[k] if req[k] else None for k in peak},
        # headroom: cores rounded up, +25% memory, +50% time
        "suggested": {"cores": max(1, math.ceil(peak["cores"] - 0.1)), "memory": format_memory(peak["memory"] * 1.25),
                      "walltime": format_walltime(peak["walltime"] * 1.5)},
    }


def block_stats(targets):
    """Per block: jobs, estimated total run time ("work", seconds), heat 0..1 and measured usage.

    Without logs every job counts as 1, so work = number of jobs. With logs a block's work is
    jobs x its mean measured run time (blocks not yet measured use the median of all measured jobs).
    """
    blocks = {}
    for t in targets:
        blocks.setdefault(group_of(t["name"]), []).append(t)
    measured = [t["usage"]["elapsed"] for t in targets if t.get("usage")]
    typical = statistics.median(measured) if measured else 1.0
    stats = {}
    for name, ts in blocks.items():
        used = [t["usage"] for t in ts if t.get("usage")]
        per_job = statistics.mean(u["elapsed"] for u in used) if used else typical
        stats[name] = {"jobs": len(ts), "work": per_job * len(ts), "measured_run": bool(measured),
                       "executor": ts[0].get("executor", ""),
                       "usage": _summary(used, ts[0]["options"]) if used else None}
    logs = {n: math.log1p(s["work"]) for n, s in stats.items()}
    lo, hi = min(logs.values(), default=0), max(logs.values(), default=0)
    for n, s in stats.items():
        s["heat"] = (logs[n] - lo) / (hi - lo) if hi > lo else 0.0
    return stats


def heat_color(h):
    # White -> red (#e03131), capped at 85% so the label stays readable.
    return "#" + "".join(f"{round(255 + (c - 255) * h * 0.85):02x}" for c in (0xE0, 0x31, 0x31))


def legend(stats):
    if any(s["measured_run"] for s in stats.values()):
        return "fill: white -> red = more total run time (measured from gwf logs or Slurm)"
    return "fill: white -> red = more parallel jobs (nothing measured yet)"


def to_dot(targets, collapse=True, title=None):
    nodes, edges = build_graph(targets, collapse)
    stats = block_stats(targets)
    label = f"{title}\n{legend(stats)}" if title else legend(stats)
    dot = graphviz.Digraph(graph_attr={"rankdir": "LR", "label": label, "labelloc": "t", "fontname": "Helvetica"},
                           node_attr={"shape": "box", "style": "rounded,filled", "fontname": "Helvetica"})
    for name, count in nodes.items():
        s = stats[group_of(name)]
        text = f"{name}\n{count} jobs" if count > 1 else name
        if collapse and s["usage"]:
            t = human_time(s['usage']['elapsed']['median'])
            text += f"\n{t if t == '<1s' else '~' + t} per job"
        if collapse and s["executor"]:
            text += f"\n{s['executor']}"
        dot.node(name, text, fillcolor=heat_color(s["heat"]))
    for a, b in sorted(edges):
        dot.edge(a, b)
    return dot


def _dump(path):
    from gwf import Workflow
    sys.path.insert(0, str(Path(path).parent))
    ns = runpy.run_path(path, run_name="workflow")
    wf = ns.get("gwf")
    if not isinstance(wf, Workflow):
        wf = next((v for v in ns.values() if isinstance(v, Workflow)), None)
    if wf is None:
        sys.exit("no gwf Workflow object found in the file")
    slurm = slurm_usage(wf.working_dir)
    json.dump([{"name": t.name, "inputs": [str(p) for p in t.inputs], "outputs": [str(p) for p in t.outputs],
                "working_dir": str(t.working_dir), "options": t.options, "spec": t.spec,
                "executor": executor_text(t.executor),
                "usage": read_usage(wf.working_dir, t.name) or slurm.get(t.name)}
               for t in wf.targets.values()], sys.stdout, default=str)


def load_templates(folder, files):
    """{file: {"functions": [{name, params, doc}], "error": str|None}} for template files under folder."""
    proc = subprocess.run([sys.executable, "-m", "gwf_builder.graph", "--templates", *files],
                          cwd=folder, capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "inspection failed")
    return json.loads(proc.stdout)


def _templates(files):
    import importlib.util
    import inspect

    sys.path.insert(0, os.getcwd())
    result = {}
    for f in files:
        try:
            spec = importlib.util.spec_from_file_location(Path(f).stem, f)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            # Only public functions defined in this file, not ones it imports.
            funcs = [obj for name, obj in vars(module).items() if inspect.isfunction(obj)
                     and not name.startswith("_") and obj.__module__ == module.__name__]
            result[f] = {"error": None, "functions": [{
                "name": fn.__name__,
                "doc": inspect.getdoc(fn) or "",
                "params": [{"name": p.name, "default": None if p.default is p.empty else repr(p.default)}
                           for p in inspect.signature(fn).parameters.values()
                           if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)],
            } for fn in funcs]}
        except Exception as e:
            result[f] = {"error": f"{type(e).__name__}: {e}", "functions": []}
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    if sys.argv[1] == "--templates":
        _templates(sys.argv[2:])
    else:
        _dump(sys.argv[1])
