"""Render public aggregate-only follow-up figures and their exact source tables."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def draw(output):
    with (output/"FOREST_AP_SOURCE.csv").open(newline="") as f:
        rows=list(csv.DictReader(f))
    for cohort in ("IMPROVE","Neo"):
        selected=[r for r in rows if r["cohort"]==cohort and r["lower_95"] and r["upper_95"]]
        if not selected:
            continue
        fig,ax=plt.subplots(figsize=(8,max(4,1.8+.28*len(selected))))
        ax.axvline(0,color=".6",linestyle="--",lw=.8)
        for i,r in enumerate(selected):
            color="#326B91" if r["stage"]=="EL20" else "#A85832"
            ax.plot([float(r["lower_95"]),float(r["upper_95"])],[i,i],color=color,lw=1.2)
            ax.plot(float(r["delta"]),i,"o",color=color,markersize=3)
        ax.set_yticks(range(len(selected)),[f"{r['stage']} {r['contrast']} ({r['population']})" for r in selected])
        ax.invert_yaxis()
        ax.set_title(cohort)
        ax.set_xlabel("Mean paired AP difference (95% conditional interval)")
        fig.savefig(output/f"FOREST_AP_{cohort}.pdf",bbox_inches="tight")
        plt.close(fig)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    draw(parser.parse_args().output)
