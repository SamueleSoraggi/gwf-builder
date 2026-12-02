import os

from gwf_builder.graph import build_graph, load_targets
from gwf_builder.server import pdf
from gwf_builder.spec import read_spec, write_spec

SPEC = {
    "measure": False,
    "globals": {"samples": "file:samples.txt", "ref": "genome.fa"},
    "blocks": [
        {"name": "align", "params": {"sample": "{samples}", "chrom": "range:1-2"},
         "inputs": ["{ref}", "reads/{sample}.fq"], "outputs": ["bam/{sample}.{chrom}.bam"],
         "options": {"cores": "8"}, "command": "bwa mem -t 8 {ref} {inputs} | awk '{print $1}' > {outputs}  # ${HOME}"},
        {"name": "merge", "params": {"chrom": "range:1-2"}, "inputs": ["bam/{samples}.{chrom}.bam"],
         "outputs": ["merged.{chrom}.bam"], "command": "samtools merge {outputs} {inputs}"},
    ],
}


def test_roundtrip_expand_and_render(tmp_path):
    (tmp_path / "samples.txt").write_text("A\nB\n# skipped\nC\n")
    wf = tmp_path / "workflow.py"
    write_spec(wf, SPEC)
    assert read_spec(wf)["blocks"][0]["params"] == SPEC["blocks"][0]["params"]

    targets = load_targets(wf)
    nodes, edges = build_graph(targets)
    assert nodes == {"align": 6, "merge": 2}
    assert edges == {("align", "merge")}
    assert len(build_graph(targets, collapse=False)[1]) == 6

    merge0 = next(t for t in targets if t["name"] == "merge_0")
    assert merge0["inputs"] == ["bam/A.1.bam", "bam/B.1.bam", "bam/C.1.bam"]

    # placeholders filled, shell/awk braces untouched, numeric options become ints
    align = next(t for t in targets if t["name"] == "align_0")
    assert align["spec"].strip("\n") == "bwa mem -t 8 genome.fa genome.fa reads/A.fq | awk '{print $1}' > bam/A.1.bam  # ${HOME}"
    assert align["options"]["cores"] == 8

    out = pdf(wf, tmp_path / "wf.pdf")
    assert out.read_bytes().startswith(b"%PDF")


def test_template_blocks(tmp_path):
    (tmp_path / "tpl.py").write_text(
        "from gwf import AnonymousTarget\n"
        "from gwf.executors import Singularity\n"
        "def merge(bams, out, threads=2, level='fast'):\n"
        "    return AnonymousTarget(inputs=bams, outputs=[out], options={'cores': threads}, spec=f'{level} {threads}',\n"
        "                           executor=Singularity('./samtools.sif'))\n")
    wf = tmp_path / "workflow.py"
    write_spec(wf, {"measure": False, "globals": {"samples": "A,B"}, "templates": ["tpl.py"], "blocks": [
        {"name": "m", "template": "tpl.py:merge", "options": {"memory": "2g"},
         "args": {"bams": "bam/{samples}.bam", "out": "all.bam", "threads": "4", "level": ""}}]})
    (t,) = load_targets(wf)
    assert t["inputs"] == ["bam/A.bam", "bam/B.bam"] and t["outputs"] == ["all.bam"]
    assert t["spec"] == "fast 4" and t["options"]["cores"] == 4 and t["options"]["memory"] == "2g"
    assert t["executor"] == "singularity:./samtools.sif"  # set by the template, not in workflow.py

    from gwf_builder.graph import load_templates
    (fn,) = load_templates(tmp_path, ["tpl.py"])["tpl.py"]["functions"]
    assert [p["name"] for p in fn["params"]] == ["bams", "out", "threads", "level"]


def test_template_file_must_be_selected(tmp_path):
    import pytest
    with pytest.raises(ValueError, match="not selected"):
        write_spec(tmp_path / "w.py", {"blocks": [{"name": "a", "template": "x.py:f"}]})


def test_usage_from_logs_drives_heat_and_suggestions(tmp_path):
    import hashlib
    import json
    from gwf_builder.graph import block_stats, seconds

    wf = tmp_path / "workflow.py"
    write_spec(wf, {"blocks": [
        {"name": "fast", "params": {"i": "range:1-6"}, "outputs": ["f{i}"], "command": "touch {outputs}"},
        {"name": "slow", "outputs": ["s"], "options": {"cores": "4", "memory": "8g", "walltime": "10:00:00"},
         "command": "touch s"}]})
    assert "GWF-BUILDER-USAGE" in load_targets(wf)[0]["spec"]

    def log(name, **usage):
        d = hashlib.sha256(name.encode()).hexdigest()
        path = tmp_path / ".gwf" / "logs" / d[0] / d[1] / f"{name}.stderr"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("tool output\nGWF-BUILDER-USAGE " + json.dumps({"exit": 0, **usage}) + "\n")

    stats = block_stats(load_targets(wf))
    assert stats["fast"]["heat"] == 1 and stats["slow"]["heat"] == 0  # no logs: more jobs = redder

    for i in range(6):
        log(f"fast_{i}", elapsed=2, cpu=1, maxrss_kb=1000)
    log("slow", elapsed=3600, cpu=3600, maxrss_kb=2 * 1024 ** 2)
    stats = block_stats(load_targets(wf))
    assert stats["slow"]["heat"] == 1 and stats["fast"]["heat"] == 0  # one slow job beats six fast ones
    u = stats["slow"]["usage"]
    assert u["suggested"] == {"cores": 1, "memory": "3g", "walltime": "01:30:00"}
    assert u["peak_share"]["memory"] == 0.25

    log("slow", elapsed=5, cpu=5, maxrss_kb=1, exit=1)  # failed jobs are ignored
    assert block_stats(load_targets(wf))["slow"]["usage"] is None

    assert [seconds(x) for x in ("90", "05:30", "02:00:00", "1-02", "1-00:30")] == [5400, 330, 7200, 93600, 88200]


def test_usage_from_slurm_accounting(tmp_path, monkeypatch):
    import json
    from gwf_builder.graph import block_stats

    wf = tmp_path / "workflow.py"
    write_spec(wf, {"measure": False, "blocks": [
        {"name": "job", "params": {"i": "range:1-3"}, "outputs": ["f{i}"], "options": {"memory": "4g"},
         "command": "touch {outputs}"}]})
    assert "measured" not in wf.read_text()  # nothing added to the workflow file

    (tmp_path / ".gwf").mkdir()
    (tmp_path / ".gwf" / "slurm-backend-tracked.json").write_text(
        json.dumps({"job_0": "101", "job_1": "102", "job_2": "103"}))
    sacct = tmp_path / "bin" / "sacct"
    sacct.parent.mkdir()
    sacct.write_text("#!/bin/sh\ncat <<'EOF'\n"
                     "101|COMPLETED|00:10:00|00:09:30.500|\n101.batch|COMPLETED|00:10:00|00:09:30.500|2097152K\n"
                     "101.extern|COMPLETED|00:10:00|00:00:00|1000K\n"
                     "102|COMPLETED|00:05:00|01:00.000|\n102.batch|COMPLETED|00:05:00|01:00.000|1G\n"
                     "103|FAILED|00:00:02|00:00.100|\n103.batch|FAILED|00:00:02|00:00.100|500K\nEOF\n")
    sacct.chmod(0o755)
    monkeypatch.setenv("PATH", f"{sacct.parent}:{os.environ['PATH']}")

    targets = {t["name"]: t["usage"] for t in load_targets(wf)}
    assert targets["job_0"] == {"exit": 0, "elapsed": 600, "cpu": 570.5, "maxrss_kb": 2097152}
    assert targets["job_1"]["maxrss_kb"] == 1024 ** 2
    assert targets["job_2"] is None  # failed jobs are ignored
    u = block_stats(list(load_targets(wf)))["job"]["usage"]
    assert u["measured"] == 2 and u["suggested"]["memory"] == "3g"


def test_blocks_without_position_do_not_overlap(tmp_path):
    spec = write_spec(tmp_path / "w.py", {"blocks": [{"name": "a"}, {"name": "b"}, {"name": "c", "pos": [5, 5]}]})
    assert [b["pos"] for b in spec["blocks"]] == [[40, 40], [300, 40], [5, 5]]


def test_environments_set_gwf_executors(tmp_path):
    import runpy

    import pytest

    wf = tmp_path / "workflow.py"
    write_spec(wf, {"blocks": [
        {"name": "c", "environment": "conda:bio", "command": "x"},
        {"name": "p", "environment": "pixi:gpu@tools", "command": "x"},
        {"name": "a", "environment": "apptainer:img.sif --bind /data", "command": "echo '(a) {b}'"},
        {"name": "s", "environment": "singularity:img.sif", "command": "x"},
        {"name": "n", "command": "x"}]})
    t = runpy.run_path(str(wf))["gwf"].targets
    assert type(t["c"].executor).__name__ == "Conda" and t["c"].executor.env == "bio"
    assert t["p"].executor.env == "gpu" and t["p"].executor.project == str((tmp_path / "tools").resolve())
    assert t["a"].executor.image == "img.sif" and list(t["a"].executor.flags) == ["--bind", "/data"]
    assert type(t["s"].executor).__name__ == "Singularity" and "command -v python3" in t["s"].spec
    assert type(t["n"].executor).__name__ == "Bash"
    assert "command -v python3" in t["a"].spec and "command -v python3" not in t["n"].spec

    with pytest.raises(ValueError, match="environment"):
        write_spec(wf, {"blocks": [{"name": "x", "environment": "docker:ubuntu"}]})


def test_file_is_plain_gwf_code_that_reads_back_after_hand_edits(tmp_path):
    wf = tmp_path / "workflow.py"
    (tmp_path / "samples.txt").write_text("A\nB\nC\n")
    write_spec(wf, SPEC)
    text = wf.read_text()
    assert "SPEC" not in text and 'for index, (sample, chrom) in enumerate(itertools.product(' in text
    assert 'inputs = [f"bam/{sample}.{chrom}.bam" for sample in samples]' in text

    # edit by hand: new command, extra option, a new block written in the same shape
    text = text.replace("samtools merge", "samtools merge -@ 4").replace(
        'gwf.target(f"merge_{index}", inputs=inputs, outputs=outputs', 'gwf.target(f"merge_{index}", inputs=inputs, outputs=outputs, cores=4')
    text += ('\n# Target: index\ninputs = [f"{x}.bam" for x in samples]\n'
             'gwf.target("index", inputs=inputs, outputs=["done"]) << "touch done"\n')
    wf.write_text(text)
    spec = read_spec(wf)
    merge = spec["blocks"][1]
    assert merge["command"] == "samtools merge -@ 4 {outputs} {inputs}" and merge["options"] == {"cores": "4"}
    assert merge["params"] == {"chrom": "range:1-2"} and merge["inputs"] == ["bam/{samples}.{chrom}.bam"]
    assert spec["blocks"][2]["name"] == "index" and spec["blocks"][2]["outputs"] == ["done"]

    import pytest
    wf.write_text("from gwf import Workflow\ngwf = Workflow()\nprint('hi')\n")
    with pytest.raises(ValueError, match="line 3"):
        read_spec(wf)


def test_gwf_builder_runs_as_a_gwf_subcommand(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from gwf.cli import WORKFLOW_TEMPLATE, main

    # the file `gwf init` writes opens in the editor too: its target has no # Target: comment
    (tmp_path / "templates.py").write_text("")
    (tmp_path / "workflow.py").write_text(WORKFLOW_TEMPLATE)
    (t,) = read_spec(tmp_path / "workflow.py")["blocks"]
    assert t["name"] == "ExampleTarget" and t["command"] == "echo hello world with gwf"

    write_spec(tmp_path / "other.py", SPEC)
    (tmp_path / "samples.txt").write_text("A\n")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(main, ["-f", "other.py", "builder", "pdf"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "other.pdf").read_bytes().startswith(b"%PDF")
