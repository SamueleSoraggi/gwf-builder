"""gwf workflow made with gwf-builder.

Run it with gwf as usual. Edit it in the browser with `gwf-builder edit workflow.py`, or by hand:
the editor reads this file back as long as each target keeps the shape written here and
starts with its `# Target:` comment.
"""

from gwf import Workflow
from gwf_builder import measured, read_lines


# Globals: use them as {name} in any target. A list in an input or output line
# (one that is not a parameter of the target) gives one file per value.
samples = read_lines("samples.txt")

gwf = Workflow(defaults={"cores": 1, "memory": "1g", "walltime": "01:00:00"})


# Target: simulate (editor position 40, 60)
for index, sample in enumerate(samples):
    inputs = []
    outputs = [f"data/{sample}.txt"]
    gwf.target(f"simulate_{index}", inputs=inputs, outputs=outputs) << measured(rf"""
mkdir -p data
python -c 'import random; print(*random.choices("ACGT", k=10000), sep="")' > {' '.join(outputs)}
""")


# Target: gc_content (editor position 320, 60)
for index, sample in enumerate(samples):
    inputs = [f"data/{sample}.txt"]
    outputs = [f"gc/{sample}.txt"]
    gwf.target(f"gc_content_{index}", inputs=inputs, outputs=outputs) << measured(rf"""
mkdir -p gc
awk '{{n += gsub(/[GC]/, ""); t += length($0) + n}} END {{print n / t}}' {' '.join(inputs)} > {' '.join(outputs)}
""")


# Target: summarize (editor position 600, 60)
inputs = [f"gc/{sample}.txt" for sample in samples]
outputs = ["summary.txt"]
gwf.target("summarize", inputs=inputs, outputs=outputs, cores=4, memory="4g") << measured(rf"""
# deliberately slow and memory hungry, to show measured usage
python -c 'import time; x = bytearray(300 * 2**20); t = time.time()
while time.time() - t < 3: pass'
paste {' '.join(inputs)} > {' '.join(outputs)}
""")
