"""Windows status and manuscript-ready aggregate output."""
from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import numpy as np
from protocol import ARMS, COHORTS, JST, PLAN, REPO, assigned, git, put, read, rows, stamp, table, text
from results import RESULT_PATH, zip_report

BATCH = re.compile(r"\b(EL|IM) batch (\d+)/(\d+) loss ([0-9.]+)")
EPOCH = re.compile(r"\bEPOCH_START (\w+) (EL|IM) (\d+)")
PROGRESS = {"Z790":"PanStab_FullEL_Z790_Progress.202612281357.md",
            "Z690-1":"PanStab_FullEL_Z690-1_Progress.202612281357.md"}


def gpu_info():
    app = shutil.which("nvidia-smi") or "/usr/lib/wsl/lib/nvidia-smi"
    output = subprocess.check_output([app,"--query-gpu=index,uuid,name,memory.total,memory.used,utilization.gpu",
                                       "--format=csv,noheader,nounits"],text=True,timeout=20)
    return [list(map(str.strip,line.split(","))) for line in output.splitlines()]


def tail(path, n=32768):
    with path.open("rb") as f:
        f.seek(max(0,path.stat().st_size-n))
        return f.read().decode(errors="replace")


def live(pid,start):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()
        return fields[0]!="Z" and fields[19]==str(start)
    except OSError:
        return False


def state(run,role):
    result = {}
    for key in assigned(role):
        directory=run/"workers"/key
        records = sorted(directory.glob("*.log"))
        if (directory/"predictions_complete.json").is_file():
            label = "推論済み・評価待ち"
        elif (directory/"fit_complete.json").is_file():
            label = "学習済み・推論待ち"
        elif (directory/"failed.json").is_file():
            label = "失敗"
        else:
            label = "待機"
        info = {"status":label}
        if records:
            log = records[-1]
            content = tail(log)
            batches = BATCH.findall(content)
            epochs = EPOCH.findall(content)
            info.update(log=str(log),log_jst=datetime.fromtimestamp(log.stat().st_mtime,JST).isoformat(timespec="seconds"))
            if batches:
                info["stage"],info["batch"],info["batches"],_=batches[-1]
                info["batch"],info["batches"]=int(info["batch"]),int(info["batches"])
            if epochs:
                info["stage"],info["epoch"]=epochs[-1][1],int(epochs[-1][2])
        for lane in (run/"supervisors").glob("lane-*.json"):
            current = read(lane)
            if current.get("key")==key and live(current["child_pid"],current["child_start"]):
                if current.get("log") and not records:
                    log=Path(current["log"])
                    if log.is_file():
                        content=tail(log)
                        batches=BATCH.findall(content)
                        epochs=EPOCH.findall(content)
                        info.update(log=str(log),log_jst=datetime.fromtimestamp(log.stat().st_mtime,JST).isoformat(timespec="seconds"))
                        if batches:
                            stage,batch,total,_=batches[-1]
                            info.update(stage=stage,batch=int(batch),batches=int(total))
                        if epochs:
                            info.update(stage=epochs[-1][1],epoch=int(epochs[-1][2]))
                info.update(status="稼働中",subprocess=current["phase"],pid=current["child_pid"],
                            gpu=current["gpu"],supervisor=current["pid"])
                if current["phase"]=="fit" and "epoch" not in info:
                    # Log tail during a long epoch may no longer include the phase header.
                    progress = list((run/"checkpoints"/key).glob("*.json"))
                    stage = info.get("stage","EL")
                    done = len([p for p in progress if p.name.startswith(stage+"_")])
                    info.update(stage=stage,epoch=min(done+1,PLAN["epochs"][stage]))
        if (run/"packet_status"/f"{key}.json").is_file():
            receipt = read(run/"packet_status"/f"{key}.json")
            info["status"] = {"local":"評価済み・送信待ち","remote":"送信照合済み"}[receipt["state"]]
        checkpoints = list((run/"checkpoints"/key).glob("*.json"))
        if checkpoints:
            saved = max(checkpoints,key=lambda p:p.stat().st_mtime)
            info["resume"] = saved.stem
        result[key] = info
    return result


def estimations(run, role, current):
    rates = {s:[] for s in ("EL","IM")}
    for key in assigned(role):
        for path in (run/"checkpoints"/key).glob("*.json"):
            r = read(path)
            rates[r["stage"]].append(float(r["audit"]["elapsed_seconds"]))
    etas = []
    for lane in PLAN["roles"][role]:
        if not rates["EL"]:
            etas.append("最初のEL epochの実測待ち")
            continue
        remaining = 0.0
        unknown_im = False
        for key in lane:
            if (run/"workers"/key/"fit_complete.json").is_file():
                continue
            paths = list((run/"checkpoints"/key).glob("*.json"))
            for stage,goal in PLAN["epochs"].items():
                n = len([p for p in paths if p.name.startswith(stage+"_")])
                if n==goal:
                    continue
                if not rates[stage]:
                    unknown_im = True
                    continue
                fraction = 0
                r = current[key]
                if r.get("stage")==stage and r["status"]=="稼働中" and r.get("batches"):
                    fraction = min(r["batch"]/r["batches"],1)
                remaining += (goal-n-fraction)*float(np.median(rates[stage][-3:]))
        eta = (datetime.now(JST)+timedelta(seconds=remaining)).isoformat(timespec="minutes")
        etas.append(eta+("（IMの実測待ち。ELの残り時間のみ）" if unknown_im else "（学習のみ）"))
    return etas


def progress(run,role,destination):
    current = state(run,role)
    marker = read(run/"launch.json") if (run/"launch.json").is_file() else {}
    gate_path=run/"private/GATE_REPORT.json"
    gate=read(gate_path) if gate_path.is_file() else {}
    from shlex import join
    python=read(run/"preflight/host.json")["python"] if (run/"preflight/host.json").is_file() else sys.executable
    resume=join([python,str(Path(__file__).with_name("run.py")),"resume","--role",role,
                 "--run",str(run),"--downloads",str(destination)])
    from collections import Counter
    tally = Counter(r["status"] for r in current.values())
    collecting = run/"collection.json"
    remote = read(collecting) if collecting.is_file() else {}
    baseline=run/"preflight/A_REUSE_MANIFEST.json"
    verified=remote.get("verified",[])
    if baseline.is_file():
        verified=sorted(set(verified)|set(read(baseline)["old_packets"]))
    if gate.get("status")=="FAIL" and not marker:
        for r in current.values():
            if r["status"]=="待機":
                r["status"]="未着手（ゲート不合格）"
        tally=Counter(r["status"] for r in current.values())
    report = [f"# PanStab Full EL・{role}",f"\n確認（JST） {stamp()}",f"\n実装 `{marker.get('implementation_commit',git('rev-parse','HEAD'))}`",
              f"\n担当 {len(current)}件。"+ "、".join(f"{k} {n}件" for k,n in tally.items())+"。",
              f"\n回収済み {len(verified)}/21件（旧A 3 + 新規18）。",
              f"\nゲート {gate.get('status','検証中')}。採点済みEL陽性 {gate.get('scored_full_EL_pairs',0):,}件。"]
    if gate:
        report.extend(f"\n- {r}" for r in gate["reasons"])
    if marker:
        authorization=read(run/"GATE_STATUS.json")
        report.append(f"\n実行許可 {authorization['status']}。")
        if authorization["status"]=="EXPLORATORY_RELEASE":
            report.append("\n事前登録の実測判定はFAILのままです。固定マスクで探索的に実施します。")
        report.append(f"\n手動復帰コマンド `{resume}`。")
    else:
        report.append("\n合格した手渡し契約の導入後に手動復帰コマンドを有効化。")
    if gate.get("status")=="FAIL" and not marker:
        report.append("\n本番学習はゲートにより保留。完了予定は未設定。")
    else:
        for i,eta in enumerate(estimations(run,role,current)):
            report.append(f"\nGPU {i}の見込み {eta}。")
    report.append("\n"+ " / ".join(f"{p.name} 空き {shutil.disk_usage(p).free/2**30:.1f} GiB"
                                for p in (run,destination)))
    try:
        report.append("\n"+" / ".join(f"GPU {r[0]} {r[2]}, {r[4]}/{r[3]} MiB, 使用率 {r[5]}%"
                                     for r in gpu_info()))
    except (OSError,subprocess.SubprocessError):
        report.append("\nGPU占有率の取得に失敗。")
    report.append("\n| キー | 状態 | GPU | 段階・epoch・バッチ | 最終ログJST | 再開点 |\n|---|---|---|---|---|---|")
    for key,r in current.items():
        detail = f"{r.get('stage','')} {r.get('epoch','')} {r.get('batch','')}/{r.get('batches','')}"
        report.append(f"| {key} | {r['status']} | {r.get('gpu','')} | {detail} | {r.get('log_jst','')} | {r.get('resume','')} |")
    for key,r in current.items():
        if "log" in r:
            report.append(f"\n{key} `{r['log']}`")
    for artifact in ("validation_zip.json","mask_zip.json","machine_zip.json","h_vs_a_zip.json","integrated_zip.json"):
        if (run/artifact).is_file():
            r = read(run/artifact)
            report.append(f"\n成果物 `{r['path']}`、{r['bytes']:,} bytes、SHA-256 `{r['sha256']}`。")
    for name in ("h_vs_a_zip.json","integrated_zip.json"):
        artifact = run/name
        if artifact.is_file():
            evidence = read(artifact)
            for key in ("commit_url","result_url","csv_url"):
                if evidence.get(key):
                    report.append(f"\n公開先 {evidence[key]}")
    if remote.get("error"):
        report.append(f"\n回収・公開の最終障害 {remote['error']}")
    text(destination/PROGRESS[role],"\n".join(report)+"\n")
    return current


def historical(folder):
    old = REPO/"experiments/el20_im30_followup/results"
    if not (old/"PAIRED_BOOTSTRAP.csv").is_file() or not (old/"MATCHED_METRICS_BY_SEED.csv").is_file():
        text(folder/"HISTORICAL_NOTE.md","Historical aggregate tables unavailable.\n")
        return
    previous = rows(old/"MATCHED_METRICS_BY_SEED.csv")
    contrast = rows(old/"PAIRED_BOOTSTRAP.csv")
    new = rows(folder/"ABSOLUTE_METRICS.csv")
    paired = rows(folder/"PAIRED_BOOTSTRAP.csv")
    values = []
    for c in COHORTS:
        for s in ("EL20","IM30"):
            for m in ("AP","AUROC"):
                prior = [r for r in previous if (r["arm"],r["cohort"],r["stage"],r["population"])==("A",c,s,"full")]
                if len(prior)==3 and all((int(r["n"]),int(r["positive"]))==COHORTS[c][:2] for r in prior):
                    current=[r for r in new if (r["arm"],r["cohort"],r["stage"])==("A",c,s)]
                    values.append({"cohort":c,"stage":s,"metric":m,"quantity":"A",
                                   "historical":float(np.mean([float(r[m]) for r in prior])),
                                   "expanded":float(np.mean([float(r[m]) for r in current]))})
                p = [r for r in contrast if (r["population"],r["contrast"],r["metric"])==(f"{c}__full__{s}","H-R_mean",m)]
                x = next(r for r in paired if (r["cohort"],r["stage"],r["metric"],r["contrast"])==(c,s,m,"H_minus_R_mean"))
                if len(p)==1 and len(prior)==3:
                    values.append({"cohort":c,"stage":s,"metric":m,"quantity":"H_minus_R_mean",
                                   "historical":float(p[0]["delta"]),"expanded":float(x["estimate"])})
    if values:
        for row in values:
            row["historical_design"]="restricted nine-mer training"
        previous_full=REPO/"experiments/full_el_im_20261220/results/integrated"
        if (previous_full/"ABSOLUTE_METRICS.csv").is_file() and (previous_full/"PAIRED_BOOTSTRAP.csv").is_file():
            previous_abs=rows(previous_full/"ABSOLUTE_METRICS.csv")
            previous_paired=rows(previous_full/"PAIRED_BOOTSTRAP.csv")
            for x in list(values):
                tag=(x["cohort"],x["stage"])
                m=x["metric"]
                if x["quantity"]=="A":
                    matches=[float(z[m]) for z in previous_abs if (z["cohort"],z["stage"])==tag and z["arm"]=="A"]
                    v=float(np.mean(matches)) if len(matches)==3 else None
                else:
                    matches=[float(z["estimate"]) for z in previous_paired
                             if (z["cohort"],z["stage"])==tag and z["metric"]==m and z["contrast"]=="H_minus_R_mean"]
                    v=matches[0] if len(matches)==1 else None
                if v is not None:
                    values.append({**x,"historical":v,"historical_design":"previous full-length 2.69% removal"})
        table(folder/"HISTORICAL_COMPARISON.csv",values)
    text(folder/"HISTORICAL_NOTE.md",f"""Historical aggregates are pinned to `{PLAN['historical_public_commit']}`.
The historical 9-mer experiment and previous full-length experiment used different teacher coverage.
The fixed evaluation populations contain only 9-mers.
This descriptive table does not estimate a causal training-length effect or a cross-experiment interval.
""")


def manuscript(folder,lock,marker):
    ap=[r for r in rows(folder/"PAIRED_BOOTSTRAP.csv") if r["metric"]=="AP"]
    record = read(folder/"population_flow.json")
    methods = """# Draft methods and results

## Methods

The 18 intervention fits used seeded fresh BigMHC initialization, 20 eluted-ligand (EL)
epochs and 30 immunogenicity (IM) adaptation epochs. The three A fits are authenticated historical
results with the same population, initialization, sampler, evaluation cohorts and draws. Eligible naturally represented human HLA-I
and peptide lengths from the BigMHC v4 training files were retained. Historical EL assignments were
held fixed by peptide. New peptide groups were assigned by a seeded class-balanced greedy split with
HLA training anchors. Training-side rows within same-length Hamming distance two of the fixed IMPROVE
peptides or exactly matching the fixed Neo peptides were excluded before fitting.
The selective arm removed the bottom tenth (rounded down within HLA and length) of EL positives
ranked by NetMHCstabpan 1.0 stability-only predicted half-life. Each of five random controls removed the same number within each HLA and length stratum.
All arms used the same IM training rows and an unweighted objective. The primary contrast compares H
with the arithmetic mean of the five random-arm AP estimates for each seed and then averages the three
paired seed contrasts. The 2.5th and 97.5th percentiles of 10,000 common component-resampling attempts
give conditional intervals for these fitted models and fixed masks. Percentile intervals are unadjusted.
Precision at 10 and 20 uses a tie-averaged boundary, accounting for resampled multiplicity.
The independent measured-stability qualification retained its FAIL because of sparse coverage and
unresolved predictor training ancestry. A separate, frozen amendment authorized this exploratory fit.

## Results

"""
    text(folder/"METHODS_RESULTS_EN.md",methods+"\n".join(
        f"- {r['cohort']} {r['stage']} {r['contrast']}: ΔAP {float(r['estimate']):+.6f}, "
        f"95% interval [{float(r['lower_95']):+.6f}, {float(r['upper_95']):+.6f}], "
        f"{r['valid_draws']} valid draws." for r in ap)+
        "\n\nThe held-out evaluations retain their previous 9-mer composition. They provide no estimate of "
        "performance on longer peptides or independent clinical validation. This post hoc comparison "
        "changes both the teacher and removal scope, and cannot isolate the effect of either alone.\n")
    result = [f"# 全21系列の統合結果\n\n固定実装 `{marker['implementation_commit']}`。",
              f"EL学習 {record['partitions']['EL_train'][0]:,}行、IM学習 {record['partitions']['IM_train'][0]:,}行。",
              "各比較は3 seedの対応差の平均です。区間は固定マスクと学習済みモデルに条件付きで、多重比較は未調整です。"]
    for r in ap:
        if r["contrast"]=="H_minus_R_mean":
            includes = float(r["lower_95"])<=0<=float(r["upper_95"])
            result.append(f"- {r['cohort']} {r['stage']} H−R平均 {float(r['estimate']):+.6f} "
                          f"[{float(r['lower_95']):+.6f}, {float(r['upper_95']):+.6f}]。"
                          + ("区間はゼロを含みます。" if includes else "区間はゼロを含みません。"))
    result.append("統合には両機の集計と共通draw番号別の指標を使用しました。他機の行別予測と重みは収録対象外です。")
    text(folder/"REPORT_JA.md","\n\n".join(result)+"\n")


def early_report(folder,marker):
    table_rows = rows(folder/"PAIRED_BOOTSTRAP.csv")
    opening = """# PanStab Full EL H と A の先行比較

既存の無介入Aと低予測安定性で除外したHを同じ3 seedで比較しました。
各seedのH−Aを求めてから算術平均し、共通の成分再標本化10,000回で
条件付き95% percentile区間を算出しました。IMPROVEとNeoは既存の
探索的評価集団です。事前登録の実測判定はFAILであり、補助測定の逆方向と
学習元からの独立性に未解決の点が残ります。

この段階で推定したのは無介入Aに対する差です。ランダム除外との公平な
対応差は対照系列の完了後に評価します。

|コホート|時点|指標|H−A|条件付き95%区間|有効draw|
|---|---|---|---|---|---|
"""
    body = []
    for r in table_rows:
        interval = (f"[{float(r['lower_95']):+.6f}, {float(r['upper_95']):+.6f}]"
                    if r["lower_95"] and r["upper_95"] else "未定義")
        body.append(f"|{r['cohort']}|{r['stage']}|{r['metric']}|"
                    f"{float(r['estimate']):+.6f}|{interval}|{r['valid_draws']}|")
    text(folder/"REPORT_JA.md",opening+"\n".join(body)+f"\n\n運用版 `{marker['implementation_commit']}`。\n")


def plot(folder):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    absolute=rows(folder/"ABSOLUTE_METRICS.csv")
    table(folder/"FIGURE_ABSOLUTE_METRICS_SOURCE.csv",absolute)
    arms=[arm for arm in ARMS if any(r["arm"]==arm for r in absolute)]
    panels=[(c,s) for c in COHORTS for s in ("EL20","IM30")]
    for metric in ("AP","AUROC","PPV10","PPV20"):
        fig,axes=plt.subplots(2,2,figsize=(9,6),layout="constrained")
        for ax,(cohort,stage) in zip(axes.flat,panels,strict=True):
            for i,arm in enumerate(arms):
                values=[r for r in absolute if (r["arm"],r["cohort"],r["stage"])==(arm,cohort,stage)]
                for r in values:
                    j=int(r["figure_seed"])
                    ax.scatter(i+(j-2)*.12,float(r[metric]),c=f"C{j-1}",label=f"Seed {j}" if i==0 else None)
            ax.set(xticks=range(len(arms)),xticklabels=arms,title=f"{cohort} {stage}",ylabel=metric)
        axes[0,0].legend(frameon=False)
        fig.savefig(folder/f"ABSOLUTE_{metric}.pdf")
        plt.close(fig)
    for metric in ("AP","AUROC","PPV10","PPV20"):
        paired=rows(folder/f"FIGURE_PAIRED_{metric}_SOURCE.csv")
        names=list(dict.fromkeys(r["contrast"] for r in paired))
        fig,axes=plt.subplots(2,2,figsize=(10,8),layout="constrained")
        for ax,(c,s) in zip(axes.flat,panels,strict=True):
            for i,contrast in enumerate(names):
                r=next(r for r in paired if (r["cohort"],r["stage"],r["contrast"])==(c,s,contrast))
                if r["lower_95"] and r["upper_95"]:
                    ax.hlines(i,float(r["lower_95"]),float(r["upper_95"]),color="C0")
                ax.scatter(float(r["estimate"]),i,color="C0",
                           marker="o" if r["upper_95"] else "x")
            ax.axvline(0,c="0.45",lw=.8,ls="--")
            ax.set(yticks=range(len(names)),yticklabels=[x.replace("_minus_"," − ").replace("_mean"," mean")
                   for x in names],title=f"{c} {s}",xlabel=f"Δ {metric}")
        fig.savefig(folder/f"PAIRED_{metric}.pdf")
        plt.close(fig)



if __name__ == "__main__":
    plot(Path(sys.argv[1]))
