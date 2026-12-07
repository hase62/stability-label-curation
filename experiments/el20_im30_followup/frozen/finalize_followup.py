"""Render, inventory and verify aggregate-only interim/final handoffs."""
import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
import shutil
import tempfile
import zipfile
from common import *


def table(path):
    with path.open(newline='',encoding='utf-8-sig') as stream:
        return list(csv.DictReader(stream))


def assemble(mode):
    historical=D/'metrics/historical'
    final=mode=='final'
    evaldir=D/'metrics'/('new' if final else 'old')
    scope='追試・監査' if final else '既存結果・CPU融合の途中報告'
    status=read(D/'reports/supervisor_status.json')
    native_review=read(D/'metrics/old/PUBLICATION_NUMERIC_RECONCILIATION.json')
    recheck=read(historical/'HISTORICAL_AUDIT_RECEIPT.json') if (historical/'HISTORICAL_AUDIT_RECEIPT.json').is_file() else {}
    result=read(evaldir/'EVALUATION_RECEIPT.json')
    rows=table(evaldir/'PAIRED_BOOTSTRAP.csv')
    subset=[r for r in rows if r['metric']=='AP' and
            (r['contrast']=='T-P' and r['population']=='A0201' or r['population']=='full')]
    expected=len(read(D/'config/02_EXPERIMENT_CONTRACT.json')['queue'])
    done=result['new_fits_evaluated']
    nfit=status['fit_complete']
    stage_last=status.get('last_completed_epoch') or '未完了'
    state='COMPLETE' if final and done==expected and not status['failed'] else ('PARTIAL' if final else 'RUNNING')
    renderer=P.project_data_dir/'modern_models_task2_39/env_mixmhcpred/bin/python'
    if importlib.util.find_spec('matplotlib') is None:
        if not renderer.is_file():
            raise RuntimeError('Existing non-GPU renderer not available')
        env=dict(os.environ,MPLBACKEND='Agg',MPLCONFIGDIR=str(D/'cache/matplotlib'))
        os.execve(str(renderer),[str(renderer),'-B',str(Path(__file__)),mode],env)
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    payload=D/'handoff'/mode
    payload.mkdir(parents=True,exist_ok=False)
    def include(path,dest):
        out=payload/dest
        out.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,out)
    for p in evaldir.glob('*.csv'):
        include(p,'metrics/'+p.name)
    include(evaldir/'EVALUATION_RECEIPT.json','metrics/EVALUATION_RECEIPT.json')
    include(D/'reports/HISTORICAL_EVIDENCE_NOTES.md','historical/HISTORICAL_EVIDENCE_NOTES.md')
    include(D/'reports/REPRODUCTION_AND_CHAIN.md','REPRODUCTION_AND_CHAIN.md')
    include(D/'metrics/old/TABLE_S9_OVERLAP_RECHECK.csv','historical/TABLE_S9_OVERLAP_RECHECK.csv')
    for name in ('contract_tests.log','resume_sentinel.log'):
        path=D/'logs'/name
        if path.is_file():
            include(path,'qa/'+name)
    if final:
        endpoint=[]
        for arm,seed in read(D/'config/02_EXPERIMENT_CONTRACT.json')['queue']:
            fit=(D/'receipts'/f'{arm}_{seed}_completed.json').is_file()
            predictions=(D/'receipts'/f'{arm}_{seed}_predictions_frozen.json').is_file()
            failure=D/'receipts'/f'{arm}_{seed}_queue_failure.json'
            endpoint.append(dict(arm=arm,seed=seed,fit_complete=fit,predictions_frozen=predictions,
                failure_stage=read(failure).get('stage') if failure.is_file() else '', status='COMPLETE' if fit and predictions else 'INCOMPLETE'))
        csvout(payload/'REPLICATION_FINAL_STATUS.csv',endpoint)
    for p in sorted(historical.glob('*.csv')):
        include(p,'historical/'+p.name)
    if recheck:
        include(historical/'HISTORICAL_AUDIT_RECEIPT.json','historical/HISTORICAL_AUDIT_RECEIPT.json')
    for rel in ('metrics/DATA_AND_CHECKPOINT_AUDIT.csv','metrics/REPLICATION_MATRIX.csv',
                'preflight/FILTER_AUTHENTICATION.json','config/02_EXPERIMENT_CONTRACT.json',
                'preflight/PRETRAINING_PROTOCOL_SEAL.json','metrics/old/PUBLICATION_NUMERIC_RECONCILIATION.json'):
        include(D/rel,rel)
    for p in sorted((D/'scripts').glob('*.py')):
        include(p,'scripts/'+p.name)
    figure=payload/'figures'
    figure.mkdir()
    csvout(figure/'FOREST_AP_SOURCE.csv',subset)
    for cohort in ('IMPROVE','Neo'):
        picked=[r for r in subset if r['cohort']==cohort and r['lower_95'] and r['upper_95']]
        if not picked:
            continue
        fig,ax=plt.subplots(figsize=(9,max(3.,.30*len(picked)+1.7)))
        ax.axvline(0,color='.55',linewidth=.8,linestyle='--')
        for i,row in enumerate(picked):
            lo,hi,x=[float(row[k]) for k in ('lower_95','upper_95','mean_delta')]
            color='#326B91' if row['stage']=='EL20' else '#A85832'
            ax.hlines(i,lo,hi,color=color,linewidth=1.35)
            ax.plot(x,i,'o',color=color,markersize=3.2)
        ax.set_yticks(range(len(picked)),[f"{r.get('phase', r['stage']).replace('post_Tm_EL20_parent','post-Tm')}  {r['contrast']}"+('  A*02:01' if r['population']=='A0201' else '') for r in picked])
        ax.invert_yaxis()
        ax.set_xlabel('Mean paired AP difference (95% conditional bootstrap interval)')
        ax.set_title(f'{cohort} | '+('frozen follow-up scores' if final else 'authenticated existing scores'))
        fig.tight_layout()
        fig.savefig(figure/f'FOREST_AP_{cohort}.pdf')
        plt.close(fig)
    if final:
        existing=table(PARENT_RUN/'metrics/ALL900_EPOCH_METRICS.csv')
        epoch_rows=existing+[read(p) for p in sorted((D/'metrics/epochs').glob('*.json'))]
        csvout(figure/'LEARNING_CURVES_SOURCE.csv',epoch_rows)
        for stage,metrics in (('EL',('train_update_BCE','validation_AP','validation_AUROC','macro_HLA_AP')),('IM',('train_update_BCE',))):
            for metric in metrics:
                fig,ax=plt.subplots(figsize=(9,5))
                for arm in ('A',)+ARMS:
                    data=defaultdict(list)
                    for r in epoch_rows:
                        if r['arm']==arm and r['stage']==stage and r.get(metric) not in (None,''):
                            data[int(r['epoch'])].append(float(r[metric]))
                    if data:
                        xs=sorted(data)
                        ax.plot(xs,[sum(data[x])/len(data[x]) for x in xs],label=arm)
                ax.set_xlabel(stage+' epoch')
                ax.set_ylabel(metric)
                ax.legend(ncol=3,fontsize=8,frameon=False)
                fig.tight_layout()
                fig.savefig(figure/f'LEARNING_{stage}_{metric}.pdf')
                plt.close(fig)
    blocks=[
        dict(item='Old selected 24 comparisons source',status='UNRESOLVED',detail='No independently identifiable selection ledger in reviewed Windows Downloads, publication ZIP, fixed Git snapshot, or WSL2 evidence bundles. 245-row base ledger recovered.'),
        dict(item='Neo SPEARMINT fusion',status='BLOCKED',detail='Authenticated Task 2.40 stored scores cover IMPROVE only.'),
        dict(item='Teacher zero measurements',status='PARTIAL',detail='Reference available; numeric sensitivity cannot resolve all reported-zero provenance.'),
        dict(item='new fit queue',status=state,detail=f'{done}/{expected} new trajectories evaluated in this output.')]
    csvout(payload/'BLOCKS_AND_DEVIATIONS.csv',blocks)
    if not final:
        result_lines=[r for r in subset if r['contrast']=='A_SPEARMINT_minus_A_rank']
    else:
        result_lines=subset
    findings='\n'.join(
        f"- {r['cohort']} {r['population']} {r['stage']} {r['contrast']} ΔAP {float(r['mean_delta']):+.6f} "
        f"[{float(r['lower_95']):+.6f}, {float(r['upper_95']):+.6f}]"
        for r in result_lines if r['lower_95'] and r['upper_95'])
    report=f"""# 安定性介入の{scope}

実行状態 **{state}**。新規runは `{D.name}`。元の公開固定版は `el20-im30-v1.0.3` の `89babb657b6a234c5de34bb63cd38c5863aa3264` です。

現行の6条件・3 seedの保存予測72本とcheckpoint map 36本を確認しました。公開Table 1、Table 2、Table S10に対応する集計の数値照合は {native_review['rows']} 件、差異 {native_review['discrepancies']} 件でした。S13は元スコアと元閾値で検算し、244数値の最大差は 1.11×10⁻¹⁶ でした。Table S9の14行の元入力と旧補足図S9–S10の18行の作図元も照合しました。

旧実験の台帳245行を回収しました。集計値の元参照 {recheck.get('pointer_status', {}).get('PASS', '未集計')} 件を照合し、点推定・区間など保存スコアからの再検算 {recheck.get('checks', {}).get('verified_from_scores', '未集計')} 件が一致しました。実行記録・出典照合は `historical/` を参照してください。旧稿の24比較だけを選んだ独立の原ファイルは確認できていません。台帳の件数は実験本数を表しません。

追試39系列のうち、この出力で評価した系列は {done}。進捗票読み取り時の学習完了は {nfit}/39、実行中系列の完了エポックは {stage_last}。H/RはEL陽性を6,279件除外する元マスク、UPは高順位増量と同じ重み分布の置換、AUXはELの補助損失とHLA内置換、T/P/Dは同一seedのA EL20からの実測Tm転移です。Tmの後に各モデルを既定のIM30で適応します。今回の凍結比較に外部評価結果による条件選択はありません。

{findings}

区間は凍結したモデル・コホート・成分に条件付けたペア付き95%区間です。新規学習の実行と検証状況は進捗票を参照してください。
"""
    (payload/'REPORT_JA.md').write_text(report)
    (payload/'MANUSCRIPT_MATERIALS_EN.md').write_text(
        '# Methods and interpretation for the follow-up\n\n'
        'The comparison varied the point of intervention: selection of EL-positive training observations, '
        'HLA-specific EL weights, an auxiliary EL loss, an A*02:01 measured-Tm transfer task, or '
        'score fusion after model fitting. The comparisons paired seeds and held the evaluation cohort fixed. '
        'The AP contrast averages the metric differences across seeds. Intervals reflect conditional paired '
        'component resampling of the frozen prediction vectors.\n\n'
        'The cohorts were previously used for exploratory analyses. Thermal melting temperature and kinetic '
        'half-life are separate inputs. The permutation controls test the assignment of stability information '
        'to observations while preserving the corresponding distribution. The matched deletion controls '
        'preserve the HLA and peptide-length quotas.\n\n'+findings+'\n')
    include(D/'logs/s13_recheck_with_path.log','historical/S13_RECHECK.log')
    for p in (D/'reports').glob('*_resume_validation.json'):
        include(p,'qa/'+p.name)
    hashed={p.relative_to(payload).as_posix():sha(p) for p in sorted(payload.rglob('*')) if p.is_file()}
    (payload/'SHA256SUMS.txt').write_text(''.join(f'{h}  {n}\n' for n,h in hashed.items()))
    package=D/'handoff'/f'Stability_All_Experiments.{mode}.{D.name.rsplit("_",1)[-1]}.zip'
    assert not package.exists()
    with zipfile.ZipFile(package,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for p in sorted(payload.rglob('*')):
            if p.is_file():
                n=p.relative_to(payload).as_posix()
                assert p.suffix in {'.csv','.json','.md','.log','.pdf','.py','.txt'} and 'private/' not in n
                if p.suffix=='.csv':
                    with p.open(newline='',encoding='utf-8-sig') as stream:
                        header=set(next(csv.reader(stream)))
                    assert not header.intersection({'peptide','label','source_id','positive_probability','patient','sample'})
                z.write(p,n)
    windows=Path(W['windows_output_folder'])
    if mode=='interim_audited':
        windows=windows/'audited_interim'
        windows.mkdir(exist_ok=False)
    out=windows/package.name
    assert not out.exists()
    with package.open('rb') as src,out.open('xb') as dst:
        shutil.copyfileobj(src,dst)
    assert sha(out)==sha(package)
    with tempfile.TemporaryDirectory(dir=D/'handoff') as tmp,zipfile.ZipFile(out) as z:
        assert z.testzip() is None and set(z.namelist())==set(hashed)|{'SHA256SUMS.txt'}
        z.extractall(tmp)
        assert all(sha(Path(tmp)/n)==h for n,h in hashed.items())
        count=len(z.namelist())
    for name in ('REPORT_JA.md','MANUSCRIPT_MATERIALS_EN.md','SHA256SUMS.txt'):
        source=payload/name
        copy=windows/(('INTERIM_' if not final else '')+name)
        assert not copy.exists()
        shutil.copyfile(source,copy)
        assert sha(copy)==sha(source)
    receipt=dict(status=state,zip=str(out),bytes=out.stat().st_size,sha256=sha(out),
                 members=count,CRC='PASS',member_hashes='PASS',reextraction='PASS',new_fits_evaluated=done)
    put(windows/f'{mode.upper()}_ZIP_VERIFICATION.json',receipt)
    if final:
        target=windows/'PROGRESS_JA.md'
        temp=target.with_name('.PROGRESS.final.pending')
        temp.write_text(report+f"\n検証済みZIP `{out.name}`。SHA-256 `{receipt['sha256']}`。\n")
        os.replace(temp,target)
    print(json.dumps(receipt,ensure_ascii=False),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=('interim','interim_audited','final'),nargs='?',default='final')
    assemble(parser.parse_args().mode)
