"""Cross-check fixed public source data against the native score recomputation."""
from common import *
from evaluate_followup import table
import statistics


def near(a,b,tol=1e-10):
    return math.isclose(float(a),float(b),rel_tol=0,abs_tol=tol)


def check():
    public=next(P.repository_root.parent.glob('stability-label-curation-all-'+D.name.rsplit('_',1)[-1]))
    source=public/'manuscript/source_data'
    directory=D/'metrics/old'
    absolute={(r['cohort'],r['stage'],r['arm'],int(r['seed'])):r for r in table(directory/'MATCHED_METRICS_BY_SEED.csv') if r['population']=='full'}
    paired={(r['cohort'],r['stage'],r['contrast'],int(r['seed'])):r for r in table(directory/'MATCHED_CONTRASTS_BY_SEED.csv') if r['population']=='full'}
    cis={(r['cohort'],r['stage'],r['contrast'],r['metric']):r for r in table(directory/'PAIRED_BOOTSTRAP.csv') if r['population']=='full'}
    checks=[]
    for r in table(source/'ABSOLUTE_AP_SOURCE.csv'):
        key=(r['cohort'],r['stage'],r['arm'])
        for metric in ('AP','AUROC','PPV10','PPV20'):
            a=[float(absolute[*key,s][metric]) for s in SEEDS]
            for seed,actual in zip(SEEDS,a,strict=True):
                expected=r[f'{metric}_seed{seed}']
                checks.append((r['cohort'],r['stage'],r['arm'],metric,f'seed{seed}',expected,actual))
            checks.append((*key,metric,'mean',r[metric+'_mean'],statistics.mean(a)))
    for metric in ('AP','AUROC'):
        for r in table(source/f'ALL_FIVE_PAIRED_CONTRASTS_{metric}_SOURCE.csv'):
            key=(r['cohort'],r['stage'],r['contrast'])
            p=paired[*key,int(r['seed'])]
            c=cis[*key,metric]
            checks.append((*key,metric,'seed'+r['seed'],r['seed_delta'],p[metric]))
            for k in ('mean_delta','lower_95','upper_95','valid_draws','attempts'):
                checks.append((*key,metric,k,r[k],c[k]))
    # HLA-pair AUROC of Table S10: within-HLA fraction weighted by the
    # number of positive/negative pairs, then the between-HLA part by subtraction.
    from original_evaluation_kernel import frozen_cohort
    from evaluate_followup import check_scores
    from sklearn.metrics import roc_auc_score
    pred_map={(r['cohort'],r['stage'],r['arm'],int(r['seed'])):r for r in table(PARENT_RUN/'metrics/FINAL_PREDICTION_MANIFEST.csv')}
    hla_contrasts={'W_two-W_two_perm':('W_two','W_two_perm'),'L-L_perm':('L','L_perm')}
    for cohort in ('IMPROVE','Neo'):
        rr,y=frozen_cohort(cohort)
        idx=defaultdict(list)
        for i,r in enumerate(rr):idx[r['hla']].append(i)
        groups=[(v,[y[i] for i in v],sum(y[i] for i in v)*(len(v)-sum(y[i] for i in v))) for v in idx.values()]
        same=sum(n for _,_,n in groups)
        total=sum(y)*(len(y)-sum(y))
        for r in table(source/'HLA_PAIR_AUROC_CONTRASTS.csv'):
            if r['cohort']!=cohort:continue
            name=r['contrast'];stage=r['stage']
            left,right=name.split('-')
            per_seed=[]
            for seed in SEEDS:
                estimates=[]
                for arm in (left,right):
                    p=pred_map[cohort,stage,arm,seed]
                    scores=check_scores(PARENT_RUN/p['path_reference'],[x['source_id'] for x in rr],p['SHA256'])
                    pooled=float(roc_auc_score(y,scores))
                    n_same=math.fsum(n*roc_auc_score(t,[scores[i] for i in v]) for v,t,n in groups if n)
                    estimates.append((pooled,n_same/same,(total*pooled-n_same)/(total-same)))
                per_seed.append([a-b for a,b in zip(*estimates,strict=True)])
            for k,z in zip(('delta_pooled_AUROC','delta_same_HLA_AUROC','delta_different_HLA_AUROC'),zip(*per_seed,strict=True),strict=True):
                checks.append((cohort,stage,name,'AUROC S10',k,r[k],statistics.mean(z)))
            for k,actual in zip(('total_pairs','same_HLA_pairs','different_HLA_pairs'),(total,same,total-same),strict=True):
                checks.append((cohort,stage,name,'AUROC S10',k,r[k],actual))
    results=[dict(cohort=c,stage=s,arm_or_contrast=a,metric=m,field=f,expected=x,recomputed=y,
                  abs_difference=abs(float(x)-float(y)),status='PASS' if near(x,y) else 'DISCREPANT') for c,s,a,m,f,x,y in checks]
    csvout(directory/'PUBLICATION_NUMERIC_RECONCILIATION.csv',results)
    put(directory/'PUBLICATION_NUMERIC_RECONCILIATION.json',
        dict(rows=len(results),discrepancies=sum(r['status']!='PASS' for r in results),
             max_abs_difference=max(r['abs_difference'] for r in results),source_commit='89babb657b6a234c5de34bb63cd38c5863aa3264'))

if __name__=='__main__':
    check()
