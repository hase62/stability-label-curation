"""Verify Table S13 from precomputed IM30 scores on CPU."""
import argparse
import csv
import gzip
import json
import math
from pathlib import Path
import random
from statistics import mean

import numpy as np

from stability_label_curation.replicate_stability_association import quantile
from stability_label_curation.third_party_evaluation import WeightedRanking
from stability_label_curation.third_party_hard_split import components

SEEDS = (42, 123, 456)
ARMS = ("A", "W_two", "W_two_perm")
KEYS = tuple(f"{arm}_{seed}" for arm in ARMS for seed in SEEDS)
AP_DELTA = ("ranked_minus_shuffle", "AP")
METRICS = (AP_DELTA, ("unweighted", "AP"), ("unweighted", "AUROC"))
THRESHOLDS = {3: "hard_ge3", 2: "soft_ge2", 1: "soft_ge1"}
CENSUS = {3: (7788, 227, 38), 2: (9303, 266, 28), 1: (10467, 304, 26)}
DRAWS = 10000
RNG_SEED = 262742
TOL = 1e-10


def component_codes(assignments):
    lookup = {name: idx for idx, name in enumerate(sorted(set(assignments)))}
    return np.array([lookup[name] for name in assignments], dtype=np.int64)


def read_input(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def prepare_rows(rows):
    if not rows:
        raise ValueError("The input contains no observations")
    distance = np.array([r["minimum_fitting_selection_distance"] for r in rows])
    if distance.dtype.kind not in ("i", "u") or np.any(distance < 1):
        raise ValueError("Use the fixed distance ≥1 evaluation population")
    indices = {t: np.flatnonzero(distance >= t) for t in THRESHOLDS}
    indices.update({f"d{t}": np.flatnonzero(distance == t) for t in (1, 2)})

    if "component_ge1" in rows[0]:
        membership = {t: component_codes([rows[i][f"component_ge{t}"] for i in indices[t]]) for t in THRESHOLDS}
    else:
        identifiers = [r["source_id"] for r in rows]
        if not all(identifiers) or len(set(identifiers)) != len(identifiers):
            raise ValueError("Duplicate or missing source row identifiers")
        membership = {3: component_codes([rows[i]["patient_peptide_component"] for i in indices[3]])}
        for t in (1, 2):
            membership[t] = component_codes(components([rows[i] for i in indices[t]], "patient"))

    rankings = {}
    for t, positions in indices.items():
        selected = []
        for i in positions:
            row = rows[i]
            label, scores = row["label"], row["scores"]
            if type(label) is not int or label not in (0, 1):
                raise ValueError(f"Non-binary label on row {i}")
            if set(scores) != set(KEYS) or any(
                type(s) not in (int, float) or not math.isfinite(s) or not 0 <= s <= 1 for s in scores.values()
            ):
                raise ValueError(f"Missing or invalid IM30 scores on row {i}")
            # The placeholders serve only as tie-order keys. AP and AUROC use exact score groups.
            selected.append(dict(label=label, scores=scores, source_id=str(i), peptide="",
                                 hla="", study_DOI="", patient=""))
        rankings[t] = {key: WeightedRanking(selected, key) for key in KEYS}
    return indices, membership, rankings


def estimates(rankings, weights):
    raw = {key: rank.metrics(weights, top_k=False) for key, rank in rankings.items()}
    if raw[KEYS[0]]["AP"] is None:
        return None
    result = {}
    left = [raw[f"W_two_{seed}"]["AP"] for seed in SEEDS]
    right = [raw[f"W_two_perm_{seed}"]["AP"] for seed in SEEDS]
    result[AP_DELTA] = dict(rank_weighted_mean_AP=mean(left), shuffled_mean_AP=mean(right))
    for metric in METRICS:
        if metric == AP_DELTA:
            values = [a - b for a, b in zip(left, right, strict=True)]
        else:
            values = [raw[f"A_{seed}"][metric[1]] for seed in SEEDS]
            result[metric] = {}
        result[metric].update(estimate=mean(values), **{f"seed{s}": v for s, v in zip(SEEDS, values, strict=True)})
    return result


def percentiles(samples):
    return dict(lower_95=quantile(samples, 0.025), upper_95=quantile(samples, 0.975),
                bootstrap_attempts=DRAWS, bootstrap_valid=len(samples), bootstrap_seed=RNG_SEED)


def bootstrap_memberships(membership, indices, rankings, put):
    for t, all_groups in membership.items():
        whole_n = len(all_groups)
        group_n = len(set(all_groups))
        comparisons = [other for other in THRESHOLDS if other > t]
        nested = [other for other in (*comparisons, "d2") if other != "d2" or t == 2]
        positions = {other: np.flatnonzero(np.isin(indices[t], indices[other])) for other in nested}
        band = all_groups[positions["d2"]] if t == 2 else None
        if band is not None:
            band = component_codes(band)
        samples = {(t, m): [] for m in METRICS}
        samples.update({((t, other), m): [] for other in comparisons for m in METRICS})
        if band is not None:
            samples["d2", AP_DELTA] = []
        rng = random.Random(RNG_SEED)
        band_rng = random.Random(RNG_SEED)
        band_n = len(set(band)) if band is not None else 0
        for _ in range(DRAWS):
            draws = [rng.randrange(group_n) for _ in range(group_n)]
            weights = np.bincount(draws, minlength=group_n)[all_groups]
            assert len(weights) == whole_n
            larger = estimates(rankings[t], weights)
            if larger is not None:
                for metric in METRICS:
                    samples[t, metric].append(larger[metric]["estimate"])
                for other in comparisons:
                    smaller = estimates(rankings[other], weights[positions[other]])
                    if smaller is not None:
                        for metric in METRICS:
                            samples[(t, other), metric].append(larger[metric]["estimate"] - smaller[metric]["estimate"])
            if band is not None:
                draws = [band_rng.randrange(band_n) for _ in range(band_n)]
                exact = estimates(rankings["d2"], np.bincount(draws, minlength=band_n)[band])
                if exact is not None:
                    samples["d2", AP_DELTA].append(exact[AP_DELTA]["estimate"])
        for (population, metric), values in samples.items():
            put(population, metric).update(percentiles(values))


def calculate(rows):
    indices, membership, rankings = prepare_rows(rows)
    result = {}
    points = {}
    for group, positions in indices.items():
        n = len(positions)
        positive = sum(rows[i]["label"] for i in positions)
        if isinstance(group, int):
            codes = membership[group]
        else:
            threshold = int(group[1])
            codes = membership[threshold][np.isin(indices[threshold], positions)]
        sizes = np.unique(codes, return_counts=True)[1]
        census = (n, positive, len(sizes))
        if group in CENSUS and census != CENSUS[group]:
            raise ValueError(f"Unexpected census at distance ≥{group}: {census}")
        points[group] = estimates(rankings[group], np.ones(n, dtype=np.int64))
        for metric, value in points[group].items():
            result[group, metric] = dict(value, n=n, positives=positive, components=len(sizes),
                                         prevalence=positive/n, largest_component_n=int(sizes.max()),
                                         largest_component_fraction=float(sizes.max()/n))
    for t in THRESHOLDS:
        for other in THRESHOLDS:
            if other > t:
                for metric in METRICS:
                    result[(t, other), metric] = dict(
                        estimate=points[t][metric]["estimate"]-points[other][metric]["estimate"],
                        components=len(set(membership[t])),
                    )
    bootstrap_memberships(membership, indices, rankings, lambda group, metric: result[group, metric])
    return result, indices, membership


def check(result, reference):
    lookup = {v: k for k, v in THRESHOLDS.items()}
    lookup.update(added_d1="d1", added_d2="d2", soft_ge2_minus_hard_ge3=(2, 3),
                  ge1_minus_ge2=(1, 2), ge1_minus_ge3=(1, 3))
    count = 0
    maximum = 0.0
    used = set()
    for row in reference:
        key = (lookup[row["population"]], (row["analysis"], row["metric"]))
        if key in used:
            raise ValueError(f"Duplicate reference key: {key}")
        used.add(key)
        actual = result[key]
        for field, value in row.items():
            if field in {"analysis", "population", "metric", "bootstrap_population"} or not value:
                continue
            delta = abs(float(value)-actual[field])
            if not math.isfinite(delta) or delta > TOL:
                raise ValueError(f"{key}: {field} expected {value}, got {actual[field]}")
            maximum = max(maximum, delta)
            count += 1
    if used != set(result):
        raise ValueError("Incomplete reference CSV")
    return count, maximum


def export_check_input(path, rows, indices, membership):
    # Local file for an authorized review. No original row, sequence, allele or patient identifiers.
    output = [{key: r[key] for key in ("label", "minimum_fitting_selection_distance", "scores")} for r in rows]
    for threshold in THRESHOLDS:
        for i, group in zip(indices[threshold], membership[threshold], strict=True):
            output[i][f"component_ge{threshold}"] = int(group)
    with gzip.open(path, "xt", encoding="utf-8") as stream:
        for r in output:
            stream.write(json.dumps(r, separators=(",", ":"), allow_nan=False) + "\n")


def main():
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("joined_scores", type=Path)
    parser.add_argument("--reference", type=Path,
                        default=root / "manuscript/source_data/IMPROVE_DISTANCE_THRESHOLD_S13.csv")
    parser.add_argument("--export-private-check-input", type=Path, help="Optional local gzip JSONL")
    args = parser.parse_args()
    rows = read_input(args.joined_scores)
    result, indices, membership = calculate(rows)
    with args.reference.open(newline="", encoding="utf-8") as stream:
        fields, maximum = check(result, csv.DictReader(stream))
    print(f"PASS: {fields} numerical fields, maximum absolute difference {maximum:.3g}")
    if args.export_private_check_input is not None:
        export_check_input(args.export_private_check_input, rows, indices, membership)


if __name__ == "__main__":
    main()
