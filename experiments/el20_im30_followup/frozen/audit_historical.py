"""Verify the saved ledger against its source pointers and original score kernels."""
from functools import lru_cache
from copy import deepcopy
from common import *
from evaluate_followup import table,WeightedRanking
from stability_label_curation import (
    third_party_evaluation as third, bigmhc_independent_evaluation as neo,
    hard_filter_evaluation as deletion, measured_tm_direct_transfer_evaluation as tm,
    modern_frozen_evaluation as fusion, el_only_zero_shot_im as zero,
)
import numpy as np

ROOT=D.parent
BUNDLE=ROOT/'manuscript-evidence-phase2-wsl-20261028/final_release/bundle'
PUBLIC=next(P.repository_root.parent.glob('stability-label-curation-all-'+D.name.rsplit('_',1)[-1]))
OUT=D/'metrics/historical'
OUT.mkdir(exist_ok=True)

@lru_cache(maxsize=128)
def document(path):
    return read(path),sha(path)

def pointer(obj, p):
    for token in p.split('/')[1:]:
        token=token.replace('~1','/').replace('~0','~')
        obj=obj[int(token)] if isinstance(obj,list) else obj[token]
    return obj

def equivalent(x,y):
    if isinstance(x,bool) or isinstance(y,bool):
        return type(x) is type(y) and x==y
    if isinstance(x,(int,float)) and isinstance(y,(int,float)):
        return math.isclose(x,y,abs_tol=2e-15,rel_tol=2e-15)
    if isinstance(x,dict) and isinstance(y,dict):
        return set(x)==set(y) and all(equivalent(x[k],y[k]) for k in x)
    if isinstance(x,list) and isinstance(y,list):
        return len(x)==len(y) and all(equivalent(a,b) for a,b in zip(x,y,strict=True))
    return x==y

VERIFIED=set()
checks=[]
def emit(task, endpoint, path, actual, expected, method):
    passed=equivalent(actual,expected)
    checks.append(dict(task=task,endpoint=endpoint,source=str(path),source_SHA256=sha(path),test=method,
                       status='verified_from_scores' if passed else 'DISCREPANT'))
    if passed:VERIFIED.add(str(path))
    print(task,endpoint,passed,flush=True)

def wrapper(task,test):
    try:
        test()
    except Exception as error:
        checks.append(dict(task=task,status='unresolved',failure=repr(error)))
        print(task,repr(error),flush=True)

def ledger():
    ledger_rows=table(BUNDLE/'publication_results.csv')
    assert len(ledger_rows)==245
    registered=table(BUNDLE/'experiment_registry.csv')
    csvout(OUT/'EXPERIMENT_INVENTORY.csv',registered)
    values=table(BUNDLE/'value_provenance.csv')
    verify={}
    probe=[]
    for row in values:
        key=(row['source_result_path'],row['source_json_pointer'])
        try:
            obj,h=document(Path(key[0]))
            actual=pointer(obj,key[1])
            if row['value_type']=='number': expected=float(row['value'])
            elif row['value_type'] in ('null','NoneType'): expected=None
            elif row['value_type'] in ('boolean','bool'): expected=row['value'].lower()=='true'
            elif row['value_type'] in ('list','dict'): expected=json.loads(row['value'])
            else: expected=row['value']
            status='PASS' if equivalent(actual,expected) and h==row['source_sha256'] else 'DISCREPANT'
        except (OSError,ValueError,KeyError,IndexError,TypeError) as e:
            h=None
            status=f'UNRESOLVED {type(e).__name__}'
        verify[key]=status
        probe.append(dict(row,actual_file_SHA256=h,verification=status))
    comparisons=[]
    for row in ledger_rows:
        source=json.loads(row['source_json_key']) if row['source_json_key'] else {}
        pointers={name:verify.get((rec['absolute_path'],rec['json_pointer']),'UNRESOLVED pointer not indexed')
                  for name,rec in source.items() if isinstance(rec,dict) and 'absolute_path' in rec and 'json_pointer' in rec}
        paths={rec['absolute_path'] for rec in source.values() if isinstance(rec,dict) and 'absolute_path' in rec}
        if not pointers or any(v!='PASS' for v in pointers.values()):
            state='unresolved'
        elif paths and paths<=VERIFIED:
            state='verified_from_scores'
        else:
            state='verified_from_saved_aggregates'
        delta=[]
        for endpoint in ('ap','auroc'):
            fields=[row[f'{endpoint}_baseline'],row[f'{endpoint}_intervention'],row[f'delta_{endpoint}']]
            try:
                a,b,d=map(float,fields)
            except ValueError:
                continue
            delta.append((endpoint,abs((b-a)-d)))
        comparisons.append(dict(row,source_verification=state,pointer_checks=json.dumps(pointers,sort_keys=True),
                                delta_absolute_error=json.dumps(dict(delta))))
    csvout(OUT/'LEDGER_POINTER_VERIFICATION.csv',probe)
    csvout(OUT/'HISTORICAL_COMPARISONS.csv',comparisons)
    return dict(rows=len(comparisons),registry=len(registered),pointer_status=dict(Counter(verify.values())),
                statuses=dict(Counter(r['source_verification'] for r in comparisons)),ledger_SHA256=sha(BUNDLE/'publication_results.csv'))

def tm_audit():
    run=ROOT/'task-2_37-a02-measured-tm-direct-transfer'
    directory=run/'evaluation'
    saved=directory/'point_metrics.json'
    actual={}
    for name in ('IMPROVE','neoepitope'):
        rows=records(directory/f'{name}_joined.jsonl')
        actual['IMPROVE_full' if name=='IMPROVE' else name]=rows
    subsets=read(run/'inputs/evaluation_subsets.json')
    for key,ids in subsets.items():
        subset=set(ids)
        actual[key]=[r for r in actual['neoepitope' if key.startswith('neoepitope') else 'IMPROVE_full'] if r['source_id'] in subset]
    emit('2.37','points/S9',saved,{k:tm.point(v) for k,v in actual.items()},read(saved),'native point and paired seed summaries')
    for name in ('IMPROVE_A02','IMPROVE_full','neoepitope'):
        ci=directory/f'{name}_paired_uncertainty.json'
        stored=read(ci)
        rows=actual[name]
        ranks={k:WeightedRanking(rows,k) for k in tm.study.CONDITIONS}
        fresh=tm.bootstrap(rows,ranks,stored['field'],stored['seed'],stored['draws_executed'])
        emit('2.37',name+' CI',ci,fresh,stored,'native fixed-distribution seeded component bootstrap')

def delete_audit():
    run=ROOT/'task-2_41b-low-stability-hard-filtering'
    scores=read(run/'reports/predictions_frozen.json')['predictions']
    pred={}
    for a,r in scores.items():
        p=run/r['path']
        assert sha(p)==r['sha256']
        pred[a]=read(p)
    saved=run/'evaluation/aggregate.json'
    rows=deletion.join(read(run/'inputs/IM_identities.json'),pred,records(D/'cohorts/IMPROVE_outcomes.jsonl'))
    emit('2.41B','IMPROVE/S10',saved,deletion.points(rows),read(saved)['IMPROVE'],'native endpoint, verified original prediction files')
    c=run/'evaluation/paired_intervals.json'
    orig=read(c)
    emit('2.41B','IMPROVE CI',c,deletion.paired_bootstrap(rows,seed=orig['seed'],draws=orig['attempts']),orig,'native seeded component bootstrap')

def fusion_audit():
    run=ROOT/'task-2_40-frozen-el-stability-im-evaluation'
    receipt=read(run/'final_execution_receipt.json')
    p=run/'joined_scores_outcomes.jsonl'
    assert sha(p)==receipt['artifact_sha256'][p.name]
    rows=records(p)
    pa=run/'aggregate_metrics.json'
    pc=run/'paired_uncertainty.json'
    assert all(sha(path)==receipt['artifact_sha256'][path.name] for path in (pa,pc))
    points=read(pa)['populations'];ci=read(pc)
    no=set(read(run/'sensitivity_excluded_row_keys.json'))
    groups={'full_IMPROVE':rows,'A0201':[r for r in rows if r['hla']=='HLA-A*02:01'],
                 'training_neighbor_excluded':[r for r in rows if r['source_id'] not in no]}
    for key,sub in groups.items():
        emit('2.40',key+' point',pa,fusion.metrics(sub),points[key],'native fixed rank scores')
        ref=ci[key]
        fresh=fusion.bootstrap(sub,ref['units'],draws=ref['attempted'],seed=ref['seed'])
        emit('2.40',key+' CI',pc,fresh,ref,'native original Random.choices component bootstrap')

def zero_audit(task,run):
    arms=('A','W','P') if task=='2.32' else ('A','S','P')
    zero.ARMS=arms
    zero.PAIRINGS=((f'{arms[1]}-A',arms[1],'A'),('P-A','P','A'),(f'{arms[1]}-P',arms[1],'P'))
    directory=run/'evaluation'
    output=directory/'point_metrics.json'
    saved=read(output)
    for cohort in ('IMPROVE','neoepitope'):
        rows=records(directory/f'{cohort}_joined.jsonl')
        ranks={a:WeightedRanking(rows,a) for a in arms}
        actual={a:r.metrics(np.ones(len(rows),dtype=np.int64),top_k=True) for a,r in ranks.items()}
        if 'arms' in saved[cohort]:
            emit(task,cohort+' points',output,actual,saved[cohort]['arms'],'native tied-score AP/AUROC/PPV')
        c=directory/f'{cohort}_paired_uncertainty.json'
        for label,previous in read(c).items():
            fresh=zero.bootstrap(rows,ranks,previous.get('field','study_peptide_component'),previous['seed'],previous.get('requested_draws',previous['draws_executed']))
            emit(task,f'{cohort} {label} CI',c,fresh,previous,'native seeded component bootstrap')

def audit_25():
    root=ROOT/'task-2_25-independent-neoepitope-evaluation/resumed'
    rows=records(root/'predictions/associated_outcomes.jsonl')
    cohorts={n:[r for r in rows if r[n]] for n in neo.COHORTS}
    p=root/'reports/metrics.json'
    expected=read(p)
    for n, rr in cohorts.items():
        emit('2.25',n+' point',p,neo.endpoints(rr,n),
             {k:expected[n][k] for k in ('arms','contrasts')},'original Neo primary and sensitivity endpoint')
    b=root/'reports/bootstrap.json'
    ref=read(b)
    emit('2.25','cluster CI',b,neo.paired_bootstrap(cohorts,draws=ref['draws'],seed=ref['seed']),ref,
         'native frozen peptide-cluster bootstrap')

def audit_27():
    root=ROOT/'task-2_27-third-party-hard-split-evaluation/evaluation'
    cohorts={t:records(root/f'hamming_ge_{t}_joined.jsonl') for t in third.ORDER}
    ranks={t:{arm:WeightedRanking(rows,arm) for arm in third.ARMS} for t,rows in cohorts.items()}
    p=root/'point_metrics.json'
    expected=read(p)
    for t,rr in cohorts.items():
        emit('2.27',f'Hamming{t} point',p,third.values(ranks[t],np.ones(len(rr),dtype=np.int64),t),
             {k:expected[str(t)][k] for k in ('arms','contrasts')},'original IMPROVE endpoint')
    for name in ('patient_peptide','study_peptide'):
        b=root/f'{name}_uncertainty.json'
        ref=read(b)
        a=third.paired_bootstrap(cohorts,ranks,ref['field'],ref['seed'],draws=ref['draws'])
        a['cohorts']={str(k):val for k,val in a['cohorts'].items()}
        a['cohort_order']=list(a['cohort_order'])
        emit('2.27',name+' CI',b,a,ref,'original draw-major/cohort-minor order')

def pilot(task, folder, result_file):
    run=ROOT/folder
    mfile=run/'reports'/result_file
    saved=read(mfile)
    rows_out=[]
    paths=list(run.glob('*/predictions/*development.csv'))
    if saved.get('A_reused_from'):
        paths+=list((ROOT/saved['A_reused_from']/'predictions').glob('*development.csv'))
    for path in sorted(paths):
        stage=path.stem.split('_')[0]
        arm=path.parents[1].name
        v=table(path)
        if 'original_label' not in v[0] or 'probability' not in v[0]:
            raise ValueError(f'Pilot schema requires review: {list(v[0])}')
        calc=runner.development_metrics([int(r['original_label']) for r in v],[float(r['probability']) for r in v])
        stash=saved['metrics'][arm]['EL_proxy' if stage=='el' else 'IM']
        if 'metrics' in stash:
            stash=stash['metrics']
        keys=set(calc)&set(stash)
        assert {'AUPRC','AUROC'}<=keys
        emit(task,arm+' '+stage,mfile,{k:calc[k] for k in keys},{k:stash[k] for k in keys},'native development_metrics, saved ordered observation scores')
        rows_out.append(dict(arm=arm,stage=stage,source=str(path),source_SHA256=sha(path),**calc))
    if rows_out:csvout(OUT/f'PILOT_{task}_POINTS.csv',rows_out)

def replicate_audits():
    from stability_label_curation import replicate_stability_association as rep
    root=ROOT/'task-2_29c-stability-replicate-association'
    rows=records(root/'observations/predictions_and_repeat_detections.jsonl')
    sens=set(read(root/'frozen/sensitivity_source_identities.json'))
    cfg=read(root/'frozen/config.json')
    report=root/'statistics/association_results.json'
    for name, rr in [('primary',rows),('fitting_exposure_excluded_sensitivity',[r for r in rows if r['source_identity'] in sens])]:
        x=[r['predicted_log1p_hours'] for r in rr]
        y=[r['repeat_detection_frequency'] for r in rr]
        ctl,_=rep.permutation_control(x,y,cfg['permutation_draws'],cfg['permutation_seed'])
        metric=dict(n=len(rr),spearman_rho=rep.spearman(x,y),negative_control=ctl,
                    bootstrap=rep.bootstrap_availability(rep.dependence_components(rr),cfg))
        b=read(report)[name]
        emit('2.29C',name,report,metric,{k:b[k] for k in metric},'original detection rank/permutation and dependence support')
    root=ROOT/'task-2_30b-external-replicate-association'
    rows=records(root/'observations/predictions_and_detection.jsonl')
    report=root/'reports/association_results.json'
    cfg=read(root/'manifests/pre_prediction_freeze.json')
    if 'configuration' in cfg:
        cfg=cfg['configuration']
    for name, ids in read(root/'manifests/populations.json').items():
        if name not in ('primary','sensitivity'):continue
        rr=[r for r in rows if r['source_identity'] in set(ids)]
        x=[r['predicted_log1p_hours'] for r in rr]
        y=[r['biological_followup_direct_detection'] for r in rr]
        b=read(report)['cohorts'][name]
        emit('2.30B',name+' rank estimate',report,(len(rr),rep.spearman(x,y)),(b['n'],b['spearman_rho']),
             'original detection rank point estimate; single biological group')

def teacher_audit():
    root=ROOT/'hla_v12_teacher_zero_sensitivity_20261108T142227Z'
    p=root/'metrics/HLA_V12_TEACHER_COMMON_NONZERO_PERFORMANCE.csv'
    r=table(p)
    values=[]
    for k in ('T_zero_retained_refit_rho','T_zero_excluded_rho'):
        x=[float(v[k]) for v in r if v[k] and v[k] not in ('UNDEFINED','NaN')]
        values.append(dict(Teacher=k,defined_HLA=len(x),unweighted_mean_rho=sum(x)/len(x),source=str(p),source_SHA256=sha(p)))
    csvout(OUT/'TEACHER_ZERO_SENSITIVITY_AGGREGATE_RECHECK.csv',values)

def main():
    wrapper('2.17',lambda:pilot('2.17','task-2_17-abp-comparison','abp_results.json'))
    wrapper('2.19',lambda:pilot('2.19','task-2_19-low-stability-alp-gpu','alp_results.json'))
    wrapper('2.21',lambda:pilot('2.21','task-2_21-stability-auxiliary-gpu','asp_results.json'))
    wrapper('2.41B',delete_audit)
    wrapper('2.40',fusion_audit)
    wrapper('2.37',tm_audit)
    wrapper('2.32',lambda:zero_audit('2.32',ROOT/'task-2_32-el-only-zero-shot-im'))
    wrapper('2.33',lambda:zero_audit('2.33',ROOT/'task-2_33-auxiliary-el-only-zero-shot-im'))
    wrapper('2.25',audit_25)
    wrapper('2.27',audit_27)
    wrapper('2.29C/2.30B',replicate_audits)
    wrapper('Teacher reported-zero sensitivity',teacher_audit)
    csvout(OUT/'HISTORICAL_SCORE_RECHECK.csv',checks)
    metadata=ledger()
    put(OUT/'HISTORICAL_AUDIT_RECEIPT.json',dict(UTC=utc(),checks=dict(Counter(r['status'] for r in checks)),**metadata))

if __name__=='__main__':
    main()
