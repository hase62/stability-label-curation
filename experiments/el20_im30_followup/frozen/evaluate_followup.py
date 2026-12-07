"""Frozen-score evaluation. CPU only, matched by the original source-ID order."""
# The historical GPU environment does not contain scipy or scikit-learn.
import importlib.util
import os
from pathlib import Path
import sys
if importlib.util.find_spec("sklearn") is None:
    cpu = Path(__file__).resolve().parents[2] / "hla_v12_teacher_zero_sensitivity_20261108T142227Z/venv/bin/python"
    if not cpu.is_file():
        raise RuntimeError("Authenticated CPU analysis environment unavailable")
    os.environ.update(CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    os.execv(str(cpu), [str(cpu), "-B", "-u", *sys.argv])
import argparse
import statistics
from itertools import product
import numpy as np
from scipy.stats import rankdata
from common import *
from original_evaluation_kernel import frozen_cohort,point,WeightedRanking,quantile


def table(path):
    with path.open(newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def check_scores(path, wanted, frozen_hash):
    assert sha(path)==frozen_hash, path
    pp=records(path)
    native.assert_alignment(wanted,[r['source_id'] for r in pp])
    values=[float(r['positive_probability']) for r in pp]
    assert all(math.isfinite(x) and 0<=x<=1 for x in values)
    return values


def within_hla(rr, scores):
    out=np.empty(len(rr),dtype=np.float64)
    groups=defaultdict(list)
    for index,r in enumerate(rr):
        groups[r['hla']].append(index)
    xs=np.asarray(scores)
    for indices in groups.values():
        out[indices]=(rankdata(xs[indices],method='average')-.5)/len(indices)
    return out.tolist()


def cohort_fusion(rr,cohort,vectors):
    if cohort!='IMPROVE':
        return {'verified_rows':0,'reason':'No certified Task 2.40 SPEARMINT Neo predictions'}
    run=D.parent/'task-2_40-frozen-el-stability-im-evaluation'
    freeze=read(run/'prediction_freeze.json')
    keys=['spearmint_native.jsonl','rank_scores.jsonl','mix_native.jsonl','fusion_scores.jsonl']
    for key in keys:
        assert sha(run/key)==freeze['artifact_sha256'][key]
    native_map={r['source_id']:r for r in records(run/keys[0])}
    rows=[native_map[r['source_id']] for r in rr]
    assert len(native_map)==len(rows)==7788
    assert all((r['hla'],r['peptide'])==(p['hla'],p['peptide']) for r,p in zip(rr,rows,strict=True))
    stab=within_hla(rr,[p['spearmint_spa37_log1p_half_life'] for p in rows])
    rankmap={r['source_id']:r for r in records(run/keys[1])}
    mix_map={r['source_id']:r for r in records(run/keys[2])}
    mix=within_hla(rr,[mix_map[r['source_id']]['mix_el_native'] for r in rr])
    fusion=[.5*(a+b) for a,b in zip(mix,stab,strict=True)]
    fused_map={r['source_id']:r for r in records(run/keys[3])}
    assert max(abs(v-rankmap[r['source_id']]['stability_rank']) for v,r in zip(stab,rr,strict=True))<1e-14
    assert max(abs(v-rankmap[r['source_id']]['mix_el_rank']) for v,r in zip(mix,rr,strict=True))<1e-14
    assert max(abs(v-fused_map[r['source_id']]['fusion_rank_50_50']) for v,r in zip(fusion,rr,strict=True))<1e-14
    for seed,stage in product(SEEDS,('EL20','IM30')):
        base=within_hla(rr,vectors['A',seed,stage])
        vectors['A_rank',seed,stage]=base
        vectors['A_SPEARMINT',seed,stage]=[.5*(a+b) for a,b in zip(base,stab,strict=True)]
    return {'verified_rows':len(rr),'missing':0,'Task2.40_fixed_rank_roundtrip':True,
            'native_source_hash':freeze['artifact_sha256'][keys[0]]}


def draws_for(rows,cohort,draws,seed):
    field='patient_peptide_component' if cohort=='IMPROVE' else 'cluster_id'
    groups=sorted({r[field] for r in rows})
    sizes=Counter(r[field] for r in rows)
    indices={value:i for i,value in enumerate(groups)}
    inverse=np.array([indices[r[field]] for r in rows],dtype=np.int64)
    rng=random.Random(seed)
    counts=[np.bincount([rng.randrange(len(groups)) for _ in groups],minlength=len(groups)) for _ in range(draws)]
    return counts,inverse,field,groups,max(sizes.values())


def contrast_value(metrics,left,right,seed,stage,metric):
    arm=lambda n: metrics[n,seed,stage][metric]
    def value(arg):
        values=[arm(n) for n in arg] if isinstance(arg,list) else [arm(arg)]
        return None if None in values else statistics.mean(values)
    a,b=value(left),value(right)
    return None if a is None or b is None else a-b


def compare_group(rows, y, vectors, contrasts, cohort, population, n_draws):
    pts={key:point(y,p) for key,p in vectors.items()}
    metadata=dict(cohort=cohort,population=population,n=len(y),positive=sum(y))
    counts,inverse,field,groups,max_size=draws_for(rows,cohort,n_draws,262742)
    metadata.update(components=len(groups),largest_component_n=max_size,bootstrap_field=field)
    conditions=[]
    for name,(left,right) in contrasts.items():
        arms=([left] if isinstance(left,str) else left)+([right] if isinstance(right,str) else right)
        for stage in ('EL20','IM30'):
            if all((arm,seed,stage) in pts for arm,seed in product(arms,SEEDS)):
                conditions.append((name,left,right,stage))
    ref=[dict(r,label=int(label)) for r,label in zip(rows,y,strict=True)]
    rankings={key:WeightedRanking([dict(r,scores={'fixed':p}) for r,p in zip(ref,values,strict=True)],'fixed')
              for key,values in vectors.items()}
    samples=defaultdict(list)
    any_invalid=0
    for i,c in enumerate(counts,1):
        weights=c[inverse]
        results={key:rank.metrics(weights,top_k=False) for key,rank in rankings.items()}
        any_invalid+=int(any(r['AP'] is None for r in results.values()))
        for name,left,right,stage in conditions:
            for metric in ('AP','AUROC'):
                effects=[contrast_value(results,left,right,seed,stage,metric) for seed in SEEDS]
                if None not in effects:
                    samples[name,stage,metric].append(statistics.mean(effects))
        if i%1000==0:
            print('BOOTSTRAP',cohort,population,i,flush=True)
    absolute=[dict(metadata,arm=arm,seed=seed,stage=stage,phase='post_Tm_EL20_parent' if stage=='EL20' and arm in TM_ARMS else stage,**result)
              for (arm,seed,stage),result in pts.items()]
    per_seed=[]
    aggregate=[]
    for name,left,right,stage in conditions:
        effects={metric:[contrast_value(pts,left,right,seed,stage,metric) for seed in SEEDS]
                 for metric in ('AP','AUROC','PPV10','PPV20')}
        per_seed.extend(dict(metadata,stage=stage,contrast=name,phase='post_Tm_EL20_parent' if stage=='EL20' and left in TM_ARMS else stage,seed=seed,**{k:vs[i] for k,vs in effects.items()})
                        for i,seed in enumerate(SEEDS))
        for metric in ('AP','AUROC'):
            d=samples[name,stage,metric]
            p=effects[metric]
            aggregate.append(dict(metadata,stage=stage,contrast=name,phase='post_Tm_EL20_parent' if stage=='EL20' and left in TM_ARMS else stage,metric=metric,
                mean_delta=None if None in p else statistics.mean(p),
                lower_95=quantile(d,.025) if d else None,upper_95=quantile(d,.975) if d else None,
                valid_draws=len(d),attempts=n_draws,invalid_draws=n_draws-len(d),
                bootstrap_seed=262742,bootstrap_method='native percentile paired component; fixed model; all arms share each draw'))
    metadata.update(attempts=n_draws,invalid_single_class=any_invalid,
                    draw_count_digest=digest([r.tolist() for r in counts]))
    return absolute,per_seed,aggregate,metadata


def run(mode):
    validate_seal()
    root=D/'metrics'/mode
    root.mkdir(exist_ok=True)
    config=read(D/'config/02_EXPERIMENT_CONTRACT.json')
    old=table(PARENT_RUN/'metrics/FINAL_PREDICTION_MANIFEST.csv')
    new=[(a,s) for a,s in config['queue'] if (D/'receipts'/f'{a}_{s}_predictions_frozen.json').is_file()] if mode=='new' else []
    assert len(old)==72
    if mode=='new':
        put(root/'score_freeze_index.json',{f'{a}_{s}':sha(D/'receipts'/f'{a}_{s}_predictions_frozen.json')
                                            for a,s in new})
    use_contrasts=config['contrasts'] if mode=='new' else {
        'W_two-A':['W_two','A'],'L-A':['L','A'],'W_two-W_two_perm':['W_two','W_two_perm'],
        'L-L_perm':['L','L_perm'],'L-L_const':['L','L_const']}
    use_contrasts=dict(use_contrasts,A_SPEARMINT_minus_A_rank=['A_SPEARMINT','A_rank'])
    all_metric=[];all_seed=[];all_boot=[];all_meta=[];all_hla=[];fusion_receipts={}
    for cohort in ('IMPROVE','Neo'):
        identities=records(D/'cohorts'/f'{cohort}_identities.jsonl')
        ids=[r['source_id'] for r in identities]
        vectors={}
        for r in old:
            if r['cohort']==cohort:
                vectors[r['arm'],int(r['seed']),r['stage']]=check_scores(PARENT_RUN/r['path_reference'],ids,r['SHA256'])
        for arm,seed in new:
            rec=read(D/'receipts'/f'{arm}_{seed}_predictions_frozen.json')
            assert len(rec)==4
            for stage in ('EL20','IM30'):
                filename=f'{arm}_{seed}_{stage}_{cohort}.jsonl'
                claim=rec[filename]
                assert claim['ordered_source_ID_hash']==digest(ids) and len(ids)==claim['n']
                vectors[arm,seed,stage]=check_scores(D/'private/predictions'/filename,ids,claim['sha256'])
        fusion_receipts[cohort]=cohort_fusion(identities,cohort,vectors)
        rr,y=frozen_cohort(cohort)
        assert len(rr)==context()['cohorts'][cohort]['n'] and sum(y)==context()['cohorts'][cohort]['positives']
        partitions={'full':list(range(len(rr)))}
        if cohort=='IMPROVE':
            sizes=Counter(r['patient_peptide_component'] for r in rr)
            largest=sorted(sizes,key=lambda k:(-sizes[k],k))[0]
            assert sizes[largest]==2475 and len(sizes)==38
            partitions.update(largest_component_excluded=[i for i,r in enumerate(rr) if r['patient_peptide_component']!=largest],
                              A0201=[i for i,r in enumerate(rr) if r['hla']=='HLA-A*02:01'])
            assert len(partitions['A0201'])==616
        for population,idx in partitions.items():
            subset=[rr[i] for i in idx]
            labels=[y[i] for i in idx]
            sub={key:[p[i] for i in idx] for key,p in vectors.items()}
            output=compare_group(subset,labels,sub,use_contrasts,cohort,population,10000)
            a,b,c,d=output
            all_metric+=a
            all_seed+=b
            all_boot+=c
            all_meta.append(d)
        for hla in sorted({r['hla'] for r in rr}):
            indices=[i for i,r in enumerate(rr) if r['hla']==hla]
            labels=[y[i] for i in indices]
            for (arm,seed,stage),values in vectors.items():
                all_hla.append(dict(cohort=cohort,hla=hla,arm=arm,seed=seed,stage=stage,n=len(indices),
                                    positive=sum(labels),**point(labels,[values[i] for i in indices])))
    csvout(root/'MATCHED_METRICS_BY_SEED.csv',all_metric)
    csvout(root/'MATCHED_CONTRASTS_BY_SEED.csv',all_seed)
    csvout(root/'PAIRED_BOOTSTRAP.csv',all_boot)
    csvout(root/'HLA_DESCRIPTIVE_METRICS.csv',all_hla)
    put(root/'EVALUATION_RECEIPT.json',dict(UTC=utc(),new_fits_evaluated=len(new),bootstrap=all_meta,fusion=fusion_receipts))
    print('DONE',mode,len(new),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--mode',choices=('old','new'),default='new')
    run(p.parse_args().mode)
