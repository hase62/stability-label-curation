"""New namespace; native scientific functions imported from immutable run snapshot."""
from __future__ import annotations
import csv,gzip,hashlib,json,os,random,subprocess,sys,time,io,math
from pathlib import Path
from collections import Counter,defaultdict
from datetime import datetime,timezone
D=Path(__file__).resolve().parents[1]
W=json.loads((D/'config/workspace.json').read_text())
sys.path.insert(0,str(D/'source/native_project/src'))
from stability_label_curation.paths import resolve_paths
from stability_label_curation import hla_extended_epochs as native
from stability_label_curation import bigmhc_baseline_runner as runner
from stability_label_curation import bigmhc_el_multiepoch as baseline
from stability_label_curation import bigmhc_multiepoch as shared
from stability_label_curation import bigmhc_fully_trained_auxiliary as reuse
from stability_label_curation import bigmhc_el_positive_upweighting as prior
from stability_label_curation import el_stability_loss_adapter as binding
from stability_label_curation import el_only_zero_shot_im as scoring
P=resolve_paths(repository_root=Path(W['repository']))
FILTERED=('H','R1','R2','R3','R4','R5')
UP_ARMS=('UP','UP_perm')
AUX_ARMS=('AUX','AUX_perm')
TM_ARMS=('T','P','D')
ARMS=FILTERED+UP_ARMS+AUX_ARMS+TM_ARMS
SEEDS=(42,123,456)
PARENT_RUN=Path(W['parent_run'])
CONTRASTS=(('W_two-A','W_two','A'),('L-A','L','A'),('W_two-W_two_perm','W_two','W_two_perm'),('L-L_perm','L','L_perm'),('L-L_const','L','L_const'))
def utc():return datetime.now(timezone.utc).isoformat()
def sha(p):return runner.raw.sha256_file(Path(p))
def read(p):return json.loads(Path(p).read_text())
def digest(v):return scoring.digest(v)
def put(p,v):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
 with p.open('x') as s:json.dump(v,s,indent=2,sort_keys=True,allow_nan=False);s.write('\n');s.flush();os.fsync(s.fileno())
def atomic(p,v):
 p=Path(p);tmp=p.with_name(p.name+'.pending.'+str(os.getpid()));put(tmp,v);os.replace(tmp,p)
def csvout(p,rows):
 with Path(p).open('x',newline='') as s:
  w=csv.DictWriter(s,fieldnames=list(dict.fromkeys(k for r in rows for k in r)),lineterminator='\n');w.writeheader();w.writerows(rows)
def context():return read(D/'preflight/authenticated_context.json')
def resolved():return {k:Path(v['path']) for k,v in context()['native_inputs'].items()}
def rows(name):return native.load_rows(D/'inputs'/f'{name}.csv.gz')
def records(p):return [json.loads(s) for s in Path(p).open()]
def code_hashes():return {str(p.relative_to(D)):sha(p) for p in sorted((D/'scripts').glob('*.py'))}
def validate_seal():
 seal=read(D/'preflight/PRETRAINING_PROTOCOL_SEAL.json');assert seal['status']=='PASS'
 for rel,h in seal['source_hashes'].items():assert sha(D/rel)==h,rel
 for rel,h in seal['input_hashes'].items():assert sha(D/rel)==h,rel
 assert sha(D/'config/02_EXPERIMENT_CONTRACT.json')==seal['contract_sha256']
 return seal
def commands():
 with (D/'logs/commands.jsonl').open('a') as s:s.write(json.dumps({'UTC':utc(),'argv':[sys.executable,*sys.argv],'cwd':str(Path.cwd())})+'\n')
def train_boundary():
 """Deny any evaluation observation/label/score file and original-tree write in fit process."""
 log=(D/'logs'/('file_access_'+str(os.getpid())+'.jsonl')).open('x');busy=False
 def hook(event,args):
  nonlocal busy
  if event!='open' or busy or not args or not isinstance(args[0],(str,bytes,os.PathLike)):return
  f=Path(os.fsdecode(args[0])).absolute();mode=args[1] if len(args)>1 else '';flags=args[2] if len(args)>2 else 0
  write=(isinstance(mode,str) and any(c in mode for c in 'wax+')) or isinstance(flags,int) and flags>=0 and bool(flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC))
  private_eval=f.is_relative_to(D/'cohorts') or any(x in str(f).lower() for x in ['improve','neoepitope','neo_outcomes'])
  forbidden=(write and f.is_relative_to(P.codex_root) and not f.is_relative_to(D)) or private_eval
  if f.is_relative_to(P.codex_root):
   busy=True
   try:log.write(json.dumps({'path':str(f),'write':write,'denied':forbidden,'evaluation_access':private_eval})+'\n');log.flush()
   finally:busy=False
  if forbidden:raise PermissionError('Training storage/label boundary: '+str(f))
 sys.addaudithook(hook);return log
