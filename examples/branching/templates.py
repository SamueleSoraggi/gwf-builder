"""Reusable gwf templates. Tick this file under Template files in gwf-builder to use them as blocks."""
from gwf import AnonymousTarget


def bwa_map(ref, r1, r2, bam, threads=8):
    """Align paired-end reads with bwa mem and sort with samtools."""
    return AnonymousTarget(
        inputs=[f"{ref}.bwt", r1, r2],
        outputs=[bam],
        options={"cores": threads, "memory": "16g"},
        spec=f"mkdir -p $(dirname {bam})\nbwa mem -t {threads} {ref} {r1} {r2} | samtools sort -@ {threads} -o {bam}",
    )


def bcftools_call(ref, bam, vcf, region):
    """Call variants in one region of one BAM."""
    return AnonymousTarget(
        inputs=[f"{ref}.fai", bam],
        outputs=[vcf],
        options={"cores": 1, "memory": "4g"},
        spec=f"mkdir -p $(dirname {vcf})\nbcftools mpileup -r {region} -f {ref} {bam} | bcftools call -mv -Oz -o {vcf}",
    )
