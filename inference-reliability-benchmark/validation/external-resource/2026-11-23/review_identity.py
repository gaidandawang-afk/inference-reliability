import json
from pathlib import Path

root=Path('/tmp/harness-external-pressure-loWlQYat')
path=root/'vllm/suite/01-c2-cpu-quota.json'
record=json.loads(path.read_text())['record']; runs=record['runs']; initial=runs['initial'][0]['output']
origin=runs['load'][0]['output']['started_at']
identity=lambda row:(row['pid'],row['start_time'])
baseline={identity(row):row for row in initial['processes']}
samples=[{'phase':phase,'index':index,'output':row['output']} for phase in ['baseline','pressure','recovery'] for index,row in enumerate(runs.get(phase,[])) if 'output' in row]
samples.sort(key=lambda row:row['output']['monotonic_seconds'])
missing=[]; new={}
for ident,process in baseline.items():
    flags=[ident in {identity(p) for p in sample['output']['processes']} for sample in samples]
    if not all(flags):
        first=flags.index(False); sample=samples[first]
        missing.append({'initial':process,'first_missing_phase':sample['phase'],'first_missing_index':sample['index'],
            'first_missing_seconds_from_load':sample['output']['monotonic_seconds']-origin,
            'first_missing_monotonic_seconds':sample['output']['monotonic_seconds'],
            'reappeared_after_first_missing':any(flags[first+1:]),'missing_samples':flags.count(False),
            'missing_by_phase':{phase:sum(not flag and row['phase']==phase for flag,row in zip(flags,samples)) for phase in ['baseline','pressure','recovery']}})
for sample in samples:
    for process in sample['output']['processes']:
        ident=identity(process)
        if ident not in baseline and ident not in new:
            new[ident]={'process':process,'first_phase':sample['phase'],'seconds_from_load':sample['output']['monotonic_seconds']-origin}
load=runs['load_end'][0]['output']
complete=lambda x:x['sent_at'] is not None and x['status_code']==200 and x['rid'] is not None and x['rid_consistent'] and x['done'] and x['ended'] and x['error'] is None and x['finish_type']=='length' and x['completion_tokens']==x['budget']
result={'record':str(path),'load_started_at':origin,'initial_monotonic_seconds':initial['monotonic_seconds'],
 'initial_processes':initial['processes'],'missing':missing,'new_process_identities':list(new.values()),
 'observed_pgids':sorted({p['pgid'] for sample in samples for p in sample['output']['processes']}),
 'process_count_range':[min(len(s['output']['processes']) for s in samples),max(len(s['output']['processes']) for s in samples)],
 'requests':{'planned':load['planned_count'],'sent':load['sent_count'],'complete':sum(complete(x) for x in load['requests']),'all_requested_tokens':sorted({x['budget'] for x in load['requests']})},
 'boundary':'Membership snapshots cover the managed process group; absence alone does not establish exit cause or observe a process outside this scope.'}
(root/'vllm-cpu-identity.json').write_text(json.dumps(result,indent=2))
print(json.dumps({key:value for key,value in result.items() if key!='initial_processes'},indent=2))
