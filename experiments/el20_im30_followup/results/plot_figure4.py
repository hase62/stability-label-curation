"""Render the deletion contrasts in manuscript Figure 4 from the published CSV."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

HERE = Path(__file__).resolve().parent
CONTRASTS = [
    ("H-A", "Targeted deletion vs unit weights"),
    ("H-R_mean", "Targeted vs random deletion"),
    ("R_mean-A", "Random deletion vs unit weights"),
]
STAGES = [("EL20", "Before adaptation", "o", "#375B83"),
          ("IM30", "After adaptation", "s", "#007F73")]


def render(output):
    with (HERE / "PAIRED_BOOTSTRAP.csv").open(newline="") as handle:
        rows = {(r["population"], r["contrast"]): r for r in csv.DictReader(handle)
                if r["metric"] == "AP"}
    plt.rcParams.update({"pdf.fonttype": 42, "font.size": 9})
    fig = plt.figure(figsize=(7.7, 5.75))
    grid = fig.add_gridspec(2, 2, left=.30, right=.985, top=.90, bottom=.145,
                            hspace=.62, wspace=.10, width_ratios=[1.75, 1.12])
    for index, cohort in enumerate(("IMPROVE", "Neo")):
        axis = fig.add_subplot(grid[index, 0])
        numbers = fig.add_subplot(grid[index, 1], sharey=axis)
        numbers.set_xlim(0, 1)
        numbers.axis("off")
        axis.axvline(0, color="#707780", ls="--", lw=.8)
        axis.set_title(f"{'AB'[index]}   {cohort}", loc="left", weight="bold")
        axis.set_ylim(-.55, 2.55)
        axis.set_yticks([2, 1, 0], [label for _, label in CONTRASTS], fontsize=8.7)
        axis.tick_params(axis="y", length=0)
        axis.spines[["top", "left", "right"]].set_visible(False)
        axis.xaxis.set_major_locator(MaxNLocator(4))
        axis.set_xlabel("Difference in average precision")
        for stage_index, (stage, title, marker, color) in enumerate(STAGES):
            col = .23 + stage_index * .51
            numbers.text(col, 1.06, title.replace(" adaptation", "\nadaptation"),
                         ha="center", va="bottom", transform=numbers.transAxes,
                         color=color, fontsize=8.5)
            for row_index, (contrast, _) in enumerate(CONTRASTS):
                r = rows[f"{cohort}__full__{stage}", contrast]
                lo, mid, hi = [float(r[k]) for k in ("lower_95", "delta", "upper_95")]
                y = 2 - row_index + (.14 if stage_index == 0 else -.14)
                axis.hlines(y, lo, hi, color=color, linewidth=1.6)
                axis.scatter(mid, y, color=color, marker=marker, s=23, zorder=3)
                numbers.text(col, 2-row_index, f"{mid:+.5f}".replace("-", "−"),
                             ha="center", va="center", color=color)
    handles = [plt.Line2D([0], [0], marker=m, color=c, label=t)
               for _, t, m, c in STAGES]
    fig.legend(handles=handles, loc="lower center", ncol=2, frameon=False,
               bbox_to_anchor=(.53, .008))
    fig.savefig(output)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    render(parser.parse_args().output)
