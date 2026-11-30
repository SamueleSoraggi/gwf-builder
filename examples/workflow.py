"""gwf workflow made with gwf-builder.

Run it with gwf as usual. Edit it in the browser with `gwf-builder edit workflow.py`, or by hand:
the editor reads this file back as long as each target keeps the shape written here and
starts with its `# Target:` comment.
"""
import itertools

from gwf import Workflow
from gwf_builder import measured, read_lines


# Globals: use them as {name} in any target. A list in an input or output line
# (one that is not a parameter of the target) gives one file per value.
samples = read_lines("samples.txt")
ref = "ref/genome.fa"
chroms = [str(n) for n in range(1, 23)]

gwf = Workflow(defaults={"cores": 1, "memory": "4g", "walltime": "01:00:00"})


# Target: trim (editor position 50, 70)
for index, sample in enumerate(samples):
    inputs = [f"reads/{sample}_R1.fq.gz", f"reads/{sample}_R2.fq.gz"]
    outputs = [f"trimmed/{sample}_R1.fq.gz", f"trimmed/{sample}_R2.fq.gz"]
    gwf.target(f"trim_{index}", inputs=inputs, outputs=outputs, cores=4) << measured(rf"""
mkdir -p trimmed
fastp -w 4 -i {sample}_R1 ... -o trimmed/{sample}_R1.fq.gz -O trimmed/{sample}_R2.fq.gz
""")


# Target: align (editor position 300, 60)
for index, sample in enumerate(samples):
    inputs = [ref, f"trimmed/{sample}_R1.fq.gz", f"trimmed/{sample}_R2.fq.gz"]
    outputs = [f"bam/{sample}.bam"]
    gwf.target(f"align_{index}", inputs=inputs, outputs=outputs, cores=8, memory="16g") << measured(rf"""
mkdir -p bam
bwa mem -t 8 {' '.join(inputs)} | samtools sort -@ 8 -o {' '.join(outputs)}
""")


# Target: call (editor position 560, 60)
for index, (sample, chrom) in enumerate(itertools.product(samples, chroms)):
    inputs = [ref, f"bam/{sample}.bam"]
    outputs = [f"vcf/{sample}.chr{chrom}.vcf.gz"]
    gwf.target(f"call_{index}", inputs=inputs, outputs=outputs) << measured(rf"""
mkdir -p vcf
bcftools mpileup -r chr{chrom} -f {ref} bam/{sample}.bam | bcftools call -mv -Oz -o {' '.join(outputs)}
""")


# Target: merge (editor position 820, 60)
for index, chrom in enumerate(chroms):
    inputs = [f"vcf/{sample}.chr{chrom}.vcf.gz" for sample in samples]
    outputs = [f"merged/chr{chrom}.vcf.gz"]
    gwf.target(f"merge_{index}", inputs=inputs, outputs=outputs) << measured(rf"""
mkdir -p merged
bcftools merge -Oz -o {' '.join(outputs)} {' '.join(inputs)}
""")
