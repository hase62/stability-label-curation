"""Render the descriptive figure using only published aggregate metrics."""
from __future__ import annotations

import csv
from pathlib import Path
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def main(directory: Path) -> None:
    with (directory/"HLA_PAIR_AUROC_DECOMPOSITION.csv").open(newline="") as f:
        data=[r for r in csv.DictReader(f) if r["seed"]!="mean_3"]
    fig, axes=plt.subplots(1,2, figsize=(11,7),sharey=True,layout="constrained")
    for ax, cohort in zip(axes,("Neo","IMPROVE"),strict=True):
        cohort_rows=[r for r in data if r["cohort"]==cohort]
        for i,r in enumerate(cohort_rows):
            for field,offset,c,marker,label in (
                ("pooled_AUROC",-.15,"#333333","o","Pooled"),
                ("within_HLA_AUROC",0,"#0072B2","^","Within HLA"),
                ("between_HLA_AUROC",.15,"#D55E00","s","Between HLA"),
            ):
                if r[field]:
                    ax.scatter(float(r[field]),i+offset,c=c,marker=marker,s=25,label=label if i==0 else None)
        labels=[f"{r['arm']}{' / '+r['seed'] if r['seed'] else ''}  {r['stage']}" for r in cohort_rows]
        ax.set(yticks=range(len(labels)),yticklabels=labels,title=cohort,xlim=(0.35,0.65),xlabel="AUROC")
        ax.axvline(.5,color="0.6",ls="--",lw=0.8)
        ax.grid(axis="y",alpha=.15)
    axes[0].invert_yaxis()
    axes[0].legend(loc="lower left",bbox_to_anchor=(0,1.03),ncol=3,frameon=False)
    fig.savefig(directory/"AUDIT_AUROC.pdf")


if __name__=="__main__":
    main(Path(sys.argv[1]))
