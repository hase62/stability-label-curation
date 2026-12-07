"""Frozen EL pairings and Tm seed mapping for the follow-up study."""
from fractions import Fraction
from types import SimpleNamespace

from common import (
    AUX_ARMS, D, PARENT_RUN, UP_ARMS, binding, defaultdict, native,
)
from stability_label_curation import bigmhc_stability_auxiliary as auxiliary

TM_SEED = {42: 123, 123: 456, 456: 789}


def high_weight(rank):
    return 1 + max(Fraction(0), rank - Fraction(1, 2)) / 2


def read_ledger(seed):
    return native.load_rows(D / 'controls_private' / f'positive_control_weights_seed{seed}.csv.gz')


def assigned_values(arm, seed, ledger=None):
    if ledger is None:
        ledger = read_ledger(seed)
    grouped = defaultdict(list)
    for row in ledger:
        grouped[row['hla']].append(row)
    result = {}
    for hla, group in grouped.items():
        ids = [r['source_row_id'] for r in group]
        ranks = [Fraction(r['original_rank_exact']) for r in group]
        if arm == 'UP_perm':
            ranks = [Fraction(r['permuted_rank_exact']) for r in group]
        elif arm == 'AUX_perm':
            ranks = auxiliary.permute(ids, ranks, hla)
        weights = [high_weight(r) for r in ranks] if arm in UP_ARMS else ranks
        result.update((sid, binding.f32(w)) for sid, w in zip(ids, weights, strict=True))
    if len(result) != len(ledger):
        raise ValueError('Duplicate positive ledger ID')
    return result


def adapter_for(arm, seed):
    values = assigned_values(arm, seed)
    if arm in UP_ARMS:
        return SimpleNamespace(mode=arm, weights=values)
    if arm in AUX_ARMS:
        targets = auxiliary.Targets.__new__(auxiliary.Targets)
        targets.values = values
        targets.sidecar = SimpleNamespace()
        return targets
    raise ValueError(arm)
