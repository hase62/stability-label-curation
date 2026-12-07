"""Historical output-only Tm pass loop on the authenticated current A EL20."""
from common import *
from interventions import TM_SEED
from stability_label_curation import measured_tm_direct_transfer as tm
from storage import certify, cpu_tree


def fit_tm(torch, np, BigMHC, Dataset, enc, device, arm, seed):
    gate = read(D/'preflight/TM_FINAL_GATE.json')
    if gate['status'] != 'PASS':
        raise ValueError('Tm provenance gate has not passed')
    for path, expected in gate['hashes'].items():
        assert sha(path) == expected, path
    root = Path(gate['source_run'])
    source = records(root/'inputs/training.jsonl')
    encoded = tm.encode_inputs(torch, Dataset, enc, source, 64)
    encoded = {k: v.to(device) for k, v in encoded.items()}
    auxiliary_seed = TM_SEED[seed]
    schedule = read(root/'inputs'/f'orders_{auxiliary_seed}.json')
    target = torch.tensor(read(root/'inputs'/f'targets_{auxiliary_seed}.json')[arm],
                          dtype=torch.float32, device=device)
    weight = torch.tensor([r['sample_weight'] for r in source],dtype=torch.float32,device=device)
    cp = read(PARENT_RUN/'receipts'/f'A_{seed}_EL_20_checkpoint.json')
    path = Path(cp['checkpoint'])
    assert runner.checkpoint_identity(path,cp['keys']) == cp['files']
    native.reset(torch,np,auxiliary_seed)
    model = runner.load_checkpoint(torch,BigMHC,path,cp['keys'],device=device)
    assert runner.state_hashes(model) == cp['state']
    tm.freeze_output_only(model)
    opts = dict(gate['optimizer'])
    opts['betas'] = tuple(opts['betas'])
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad],**opts)
    prefix=f'{arm}_{seed}'
    folder=D/'resume'/prefix
    folder.mkdir(exist_ok=True)
    for epoch, order in enumerate(schedule,1):
        start=time.monotonic()
        numerators=[]
        denominators=[]
        for offset in range(0,len(order),64):
            ids=torch.tensor(order[offset:offset+64],device=device,dtype=torch.int64)
            optimizer.zero_grad(set_to_none=True)
            logits,_=model(encoded['mhc'][ids],encoded['pep'][ids])
            w=weight[ids]
            loss=tm.balanced_loss(torch,logits,target[ids],w)
            loss.backward()
            optimizer.step()
            full=w.sum()
            numerators.append(loss.detach()*full)
            denominators.append(full)
        aggregate=torch.stack(numerators).sum()/torch.stack(denominators).sum()
        if not torch.isfinite(aggregate) or float(torch.stack(denominators).sum())!=22720:
            raise ValueError('Tm loss or exposure failed')
        assert all(p.grad is None for n,p in model.named_parameters() if n not in tm.OUTPUT_KEYS)
        assert not any(m.training for m in model.modules())
        assert shared.optimizer_steps(optimizer)==[189*epoch]*2
        record=dict(arm=arm,seed=seed,stage='Tm',epoch=epoch,training_seconds=time.monotonic()-start,
                    tm_seed=auxiliary_seed,permutation_seed=2370000+auxiliary_seed,
                    steps=189*epoch,weighted_BCE=float(aggregate),order_sha256=digest(order))
        put(D/'metrics/epochs'/f'{prefix}_Tm_{epoch:02d}.json',record)
        state=runner.state_hashes(model)
        assert all(state[k]==v for k,v in cp['state'].items() if k not in tm.OUTPUT_KEYS)
        resume=folder/f'Tm_slot{epoch%2}.pt'
        pending=resume.with_suffix('.pending')
        with pending.open('xb') as f:
            np_rng=np.random.get_state()
            torch.save(dict(model=cpu_tree(model.state_dict()),optimizer=cpu_tree(optimizer.state_dict()),
                            gradients={k:cpu_tree(p.grad) for k,p in model.named_parameters()},
                            python_rng=random.getstate(),numpy_rng=[np_rng[0],np_rng[1].tolist(),*np_rng[2:]],
                            torch_cpu_rng=torch.get_rng_state(),torch_cuda_rng=torch.cuda.get_rng_state_all(),
                            epoch=epoch,gate_sha256=sha(D/'preflight/TM_FINAL_GATE.json')),f)
            f.flush()
            os.fsync(f.fileno())
        h=sha(pending)
        os.replace(pending,resume)
        generation=dict(path=str(resume),sha256=h,metric=record,state=state,optimizer_steps=189*epoch)
        put(D/'receipts/resume_generations'/f'{prefix}_Tm_{epoch:02d}.json',generation)
        atomic(folder/'Tm_latest.json',generation)
        atomic(D/'reports/current_progress.json',dict(status='RUNNING',arm=arm,seed=seed,
                   stage='Tm',completed_epoch=epoch,resume=str(resume),UTC=utc(),metric=record))
        print('TM_PASS_COMPLETE', prefix, epoch, record['weighted_BCE'],flush=True)
    changed=[k for k in cp['keys'] if state[k]!=cp['state'][k]]
    assert set(changed)==set(tm.OUTPUT_KEYS)
    out=certify(torch,np,BigMHC,Dataset,model,enc,[],D/'checkpoints'/f'{prefix}_Tm_post_EL20',device)
    out.update(arm=arm,seed=seed,stage='Tm_post_EL20',epoch=20,changed_parameters=changed,
               parent_EL20=cp['checkpoint'],parent_EL20_map=cp['map_SHA256'],optimizer_updates=3780)
    put(D/'receipts'/f'{prefix}_EL_20_checkpoint.json',out)
    return out
