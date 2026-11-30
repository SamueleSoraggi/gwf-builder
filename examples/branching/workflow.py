"""gwf workflow made with gwf-builder.

Run it with gwf as usual. Edit it in the browser with `gwf-builder edit workflow.py`, or by hand:
the editor reads this file back as long as each target keeps the shape written here and
starts with its `# Target:` comment.
"""
import itertools

from gwf import Workflow
from gwf.executors import Apptainer, Conda
from gwf_builder import measured, read_lines

from templates import bwa_map, bcftools_call


# Globals: use them as {name} in any target. A list in an input or output line
# (one that is not a parameter of the target) gives one file per value.
samples = read_lines("samples.txt")
chroms = [str(n) for n in range(1, 23)]
ref = "ref/genome.fa"

gwf = Workflow(defaults={"cores": 1, "memory": "4g", "walltime": "02:00:00"})


# Target: index_ref (editor position 40, 40)
inputs = [ref]
outputs = [f"{ref}.bwt", f"{ref}.fai"]
gwf.target("index_ref", inputs=inputs, outputs=outputs, memory="8g") << measured(rf"""
bwa index {ref} && samtools faidx {ref}
""")


# Target: fastqc (editor position 40, 220)
for index, sample in enumerate(samples):
    inputs = [f"reads/{sample}_R1.fq.gz", f"reads/{sample}_R2.fq.gz"]
    outputs = [f"qc/{sample}_R1_fastqc.zip", f"qc/{sample}_R2_fastqc.zip"]
    gwf.target(f"fastqc_{index}", inputs=inputs, outputs=outputs, executor=Conda("qc-tools")) << measured(rf"""
mkdir -p qc
fastqc -o qc {' '.join(inputs)}
""")


# Target: trim (editor position 40, 360)
for index, sample in enumerate(samples):
    inputs = [f"reads/{sample}_R1.fq.gz", f"reads/{sample}_R2.fq.gz"]
    outputs = [f"trimmed/{sample}_R1.fq.gz", f"trimmed/{sample}_R2.fq.gz"]
    gwf.target(f"trim_{index}", inputs=inputs, outputs=outputs, cores=4) << measured(rf"""
mkdir -p trimmed
fastp -w 4 -i reads/{sample}_R1.fq.gz -I reads/{sample}_R2.fq.gz -o trimmed/{sample}_R1.fq.gz -O trimmed/{sample}_R2.fq.gz
""")


# Target: align (editor position 300, 300)
for index, sample in enumerate(samples):
    template = bwa_map(ref=ref, r1=f"trimmed/{sample}_R1.fq.gz", r2=f"trimmed/{sample}_R2.fq.gz", bam=f"bam/{sample}.bam", threads=8)
    template.spec = measured(template.spec)
    gwf.target_from_template(f"align_{index}", template)


# Target: markdup (editor position 560, 300)
for index, sample in enumerate(samples):
    inputs = [f"bam/{sample}.bam"]
    outputs = [f"bam/{sample}.dedup.bam", f"bam/{sample}.dedup.bam.bai"]
    gwf.target(f"markdup_{index}", inputs=inputs, outputs=outputs) << measured(rf"""
samtools markdup bam/{sample}.bam bam/{sample}.dedup.bam && samtools index bam/{sample}.dedup.bam
""")


# Target: coverage (editor position 820, 160)
for index, sample in enumerate(samples):
    inputs = [f"bam/{sample}.dedup.bam"]
    outputs = [f"qc/{sample}.mosdepth.summary.txt"]
    gwf.target(f"coverage_{index}", inputs=inputs, outputs=outputs, cores=4) << measured(rf"""
mosdepth -t 4 qc/{sample} bam/{sample}.dedup.bam
""")


# Target: multiqc (editor position 1080, 160)
inputs = [f"qc/{sample}_R1_fastqc.zip" for sample in samples] + [f"qc/{sample}.mosdepth.summary.txt" for sample in samples]
outputs = ["qc/multiqc_report.html"]
gwf.target("multiqc", inputs=inputs, outputs=outputs) << measured(r"""
multiqc -o qc qc
""")


# Target: call (editor position 820, 400)
for index, (sample, chrom) in enumerate(itertools.product(samples, chroms)):
    template = bcftools_call(ref=ref, bam=f"bam/{sample}.dedup.bam", vcf=f"vcf/{sample}.chr{chrom}.vcf.gz", region=f"chr{chrom}")
    template.spec = measured(template.spec)
    gwf.target_from_template(f"call_{index}", template)


# Target: merge (editor position 1080, 400)
for index, chrom in enumerate(chroms):
    inputs = [f"vcf/{sample}.chr{chrom}.vcf.gz" for sample in samples]
    outputs = [f"merged/chr{chrom}.vcf.gz"]
    gwf.target(f"merge_{index}", inputs=inputs, outputs=outputs) << measured(rf"""
mkdir -p merged
bcftools merge -Oz -o {' '.join(outputs)} {' '.join(inputs)}
""")


# Target: concat (editor position 1340, 400)
inputs = [f"merged/chr{chrom}.vcf.gz" for chrom in chroms]
outputs = ["cohort.vcf.gz"]
gwf.target("concat", inputs=inputs, outputs=outputs) << measured(rf"""
bcftools concat -Oz -o {' '.join(outputs)} {' '.join(inputs)}
""")


# Target: annotate (editor position 1600, 400)
inputs = ["cohort.vcf.gz"]
outputs = ["cohort.annotated.vcf.gz"]
gwf.target("annotate", inputs=inputs, outputs=outputs, executor=Apptainer("images/vep.sif", flags=["--bind", "/data"]), cores=4, memory="16g") << measured(rf"""
vep -i cohort.vcf.gz -o {' '.join(outputs)} --vcf --compress_output bgzip
""", container=True)


# Target: report (editor position 1860, 260)
inputs = ["qc/multiqc_report.html", "cohort.annotated.vcf.gz"]
outputs = ["report.html"]
gwf.target("report", inputs=inputs, outputs=outputs) << measured(rf"""
python make_report.py {' '.join(inputs)} > {' '.join(outputs)}
""")
