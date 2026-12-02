# gwf-builder

Build [gwf](https://gwf.app) workflows from movable targets in your browser, parallelize targets over
many values (samples, chromosomes, ...), and render any gwf workflow as a PDF or a live web view.

```bash
conda install -c samuele.soraggi -c gwforg -c conda-forge gwf-builder
# or
pixi global install -c samuele.soraggi -c gwforg -c conda-forge gwf-builder
```

gwf ≥ 3 is not on PyPI, so for pip see the [installation docs](https://YOUR-GITHUB-USER.github.io/gwf-builder/install.html).
**Documentation with tutorial and screenshots:** <https://YOUR-GITHUB-USER.github.io/gwf-builder/>
(source in [docs/](docs/); regenerate the images with `docs/screenshots/make_screenshots.sh`).

## Commands

| Command | What it does |
| --- | --- |
| `gwf builder edit` | Target editor in the browser. Saving writes a normal gwf `workflow.py`. |
| `gwf builder view [--expand]` | Live graph of **any** gwf workflow file. It reloads when the file changes. |
| `gwf builder pdf [-o out.pdf] [--expand]` | Write the workflow graph as a PDF. |

Parallel jobs named `<name>_<index>` (as made by gwf-builder and `gwf.map`) are drawn as one node with a job
count. Use `--expand` to draw one node per job.

`builder` is a gwf subcommand, like `gwf run` and `gwf status` (it needs gwf ≥ 3). It works on the workflow
file gwf uses: `workflow.py`, or another one with `gwf -f other.py builder edit`. In a folder without a
workflow, gwf first offers to create one.

Targets are coloured from white to red by how much **work** they are, on a log scale:

- With no logs yet, the colour shows the number of parallel jobs.
- Once jobs have finished, it shows the target's total measured run time (jobs × mean run time).
  So a fast 66-job target can be paler than one slow single job that needs optimizing.

## Measured resource usage

gwf-builder shows each job's wall time, CPU time and peak memory, with nothing added to `workflow.py`
when gwf runs on Slurm: it reads the job ids gwf tracks in `.gwf/slurm-backend-tracked.json` and asks
Slurm's `sacct`. On other backends (e.g. `local`), tick **Workflow settings → Resource usage**: a small
wrapper then appends one `GWF-BUILDER-USAGE {...}` line to the job's gwf log in `.gwf/logs/`.

When a target has finished jobs, its panel shows **Measured usage**: requested vs. used cores, memory and
walltime, with suggestions (cores rounded up, memory +25%, time +50%). **Apply** copies the suggestions into the
target's job options. The editor re-reads the logs whenever its browser tab regains focus. Memory is the peak of the
largest single process, so leave extra room for pipelines that run several processes at once.

The servers only listen on `127.0.0.1`. On a cluster, run with `--no-browser` and forward the port:
`ssh -L 8765:localhost:8765 cluster`, then open <http://localhost:8765>.

## The workflow file

The editor writes a plain, readable gwf `workflow.py`: globals become variables and each target becomes a
`gwf.target(...)` call, inside a `for` loop when it runs in parallel. It runs with `gwf` as usual, with gwf-builder installed in the
same environment (it imports two small helpers, `measured` and `read_lines`, from `gwf_builder`). The editor reads the file back by parsing the code (without running it), so you can
also edit it by hand, as long as each target keeps the shape the editor writes and starts with its `# Target:`
comment. The editor rewrites the whole file on save, so other code and comments are lost.

Dependencies between targets come from file names, just like in gwf. A target depends on another target
when one of its inputs is one of that target's outputs.

## Parameterizing targets

**Globals** (Workflow settings) are `name = value` pairs usable as `{name}` in every target.

**Parallelize over** on a target lists `name = values`. There is one job per combination
(cartesian product). Value forms:

- `A,B,C` is a literal list.
- `file:samples.txt` reads one value per line. Blank lines and `#` comments are skipped. The path is relative to the workflow file's folder.
- `range:1-22` gives the integers 1 to 22.
- `{samples}` uses the values of a global list.

**Inputs, outputs and command** can use these placeholders:

- `{param}` and `{global}` are replaced by their values.
- `{inputs}` and `{outputs}` are replaced by the job's files, separated by spaces.
- A global list used in an input or output line (and not set by the target) **gathers** over all of
  its values. For example, `vcf/{samples}.chr{chrom}.vcf.gz` becomes one input per sample, which is the merge step.
- Only `{name}` with a known name is replaced, so shell `${HOME}` and `awk '{print $1}'` are left untouched.

**Job options** are `name = value` gwf options such as `cores`, `memory`, `walltime` and `account`. Numbers
become integers.

A target's **Environment** field (`conda:ENV`, `pixi:ENV[@DIR]`, `apptainer:IMAGE [flags]` or `singularity:IMAGE [flags]`) runs its jobs
through the matching gwf executor.

Every field in the editor has a **?** button that explains it with examples.

## Reusing gwf templates

Put gwf templates (functions returning `gwf.AnonymousTarget`) in one or more `.py` files inside the
workflow folder. Tick them under **Workflow settings → Template files**. Then set a target's **Target type**
to one of their functions and fill in its arguments as `name = value`. Placeholders are filled first.
After that, `8` becomes an int, `["a", "b"]` a list, `bam/{samples}.bam` a list gathered over all samples,
and anything else a string. Empty arguments are left out, so the function's defaults apply. Target job options
override the template's options. See [examples/branching/templates.py](examples/branching/templates.py).

See [examples/workflow.py](examples/workflow.py): a trim → align → call (sample × chromosome) →
merge pipeline with 94 jobs.

## Building and uploading the conda package

```bash
conda install conda-build anaconda-client
conda-build conda-recipe -c gwforg -c conda-forge
anaconda login
anaconda upload --user samuele.soraggi $(conda-build conda-recipe -c gwforg -c conda-forge --output)
```

Users also need the `gwforg` channel, because gwf is published there.
