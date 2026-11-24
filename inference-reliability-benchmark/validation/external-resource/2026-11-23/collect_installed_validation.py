"""Summarize existing validation records and bundle evidence without new load."""
import hashlib
import json
from pathlib import Path
import statistics
import sysconfig
import zipfile

root=Path('/tmp/harness-external-pressure-loWlQYat')
summary={}
site=Path(sysconfig.get_paths()['purelib'])
installed=[]
for wheel in root.glob('inference_reliability_*.whl'):
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if name.startswith(('reliability_harness/','reliability_benchmark/')) and not name.endswith('/'):
                expected=hashlib.sha256(archive.read(name)).hexdigest()
                path=site/name; actual=hashlib.sha256(path.read_bytes()).hexdigest()
                installed.append({'wheel':wheel.name,'member':name,'sha256':actual,'equal':expected==actual})
assert installed and all(x['equal'] for x in installed)
(root/'installed-members.json').write_text(json.dumps(installed,indent=2))

def first(runs,task):
    return (runs.get(task) or [{}])[0].get('output')

def stats(values):
    values=[x for x in values if isinstance(x,(int,float))]
    return {'n':len(values),'min':min(values),'median':statistics.median(values),'max':max(values)} if values else {'n':0}

for engine in ['sglang','vllm']:
    directory=root/engine
    session=json.loads((directory/'suite/session.json').read_text())
    items=[]
    for row in session['runs']:
        result=json.loads((directory/'suite'/row['result']).read_text()); runs=result['record']['runs']
        config=first(runs,'configuration'); parameters=first(runs,'parameters'); limit=first(runs,'limit'); restore=first(runs,'restore'); service=first(runs,'service_values'); load=first(runs,'load_end')
        pressure=[x['output'] for x in runs.get('pressure',[]) if 'output' in x]
        item={'case':result['record']['case_id'],'verdict':result['verdict'],'error':result['record']['error'],
              'criterion_results':result['record']['criterion_results'],'parameters':parameters,'pressure_samples':len(pressure),
              'requested':limit.get('requested') if limit else None,'limited_settings':limit['after']['settings'] if limit else None,
              'restore_observed':restore,'service_values':{k:v for k,v in (service or {}).items() if k not in ['pressure','recovery']},
              'requests':{'planned':load['planned_count'],'sent':load['sent_count'],'total':len(load['requests'])} if load else None}
        if load:
            item['requests']['http_200']=sum(x['status_code']==200 for x in load['requests'])
            item['requests']['errors']=sum(x['error'] is not None for x in load['requests'])
            item['requests']['latency_seconds']=stats([x['end_at']-x['sent_at'] for x in load['requests'] if x['end_at'] is not None and x['sent_at'] is not None])
        if service:
            item['pressure_latency_seconds']=stats([x['latency'] for x in service['pressure']])
            item['recovery_latency_seconds']=stats([x['latency'] for x in service['recovery']])
        if limit:
            initial=limit['before']['metrics']; final=restore['before']['metrics'] if restore else {}
            item['counter_deltas']={key:final[key]-value for key,value in initial.items() if key not in ['memory_current_bytes','memory_anon_bytes','backlog_bytes'] and key in final and isinstance(value,(int,float)) and isinstance(final[key],(int,float))}
            item['pressure_metrics']={key:stats([sample['metrics'].get(key) for sample in pressure]) for key in initial}
        device_ids={device['id'] for sample in pressure for device in sample['devices']}
        if device_ids:
            item['pressure_gpu']={ident:{'clock_mhz':stats([d['clock_mhz'] for s in pressure for d in s['devices'] if d['id']==ident]),
                        'active_clock_mhz':stats([d['clock_mhz'] for s in pressure for d in s['devices'] if d['id']==ident and d['utilization_percent']>0]),
                        'utilization_percent':stats([d['utilization_percent'] for s in pressure for d in s['devices'] if d['id']==ident])} for ident in sorted(device_ids)}
        items.append(item)
    summary[engine]={'score':json.loads((directory/'suite/score.json').read_text()),'cases':items,
                     'release':session['release'],'verified':json.loads((directory/'verified.json').read_text())}
(root/'results-summary.json').write_text(json.dumps(summary,indent=2))
with zipfile.ZipFile(root/'verification-inputs.zip','w',zipfile.ZIP_DEFLATED) as archive:
    for path in sorted((root/'verification').rglob('*')):
        if path.is_file() and '__pycache__' not in path.parts:archive.write(path,path.relative_to(root))
paths=[path for folder in ['sglang','vllm'] for path in sorted((root/folder).rglob('*')) if path.is_file() and '__pycache__' not in path.parts]
names=['wheel-install.json','wheel-install.log','installed-members.json','results-summary.json',
           'validation-completion.json','vllm-cpu-identity.json','run_installed_gpu.py',
           'launch_validation.py','collect_installed_validation.py','review_identity.py',
           'verification-inputs.zip','verification/manifest.json']
names.extend(name+suffix for name in ['harness-tests','benchmark-tests','sglang','vllm'] for suffix in ['-progress.log','-completion.json'])
names.extend(path.name for path in root.glob('inference_reliability_*.whl'))
paths.extend(root/name for name in names)
checksums=''.join(hashlib.sha256(path.read_bytes()).hexdigest()+'  '+path.relative_to(root).as_posix()+'\n' for path in sorted(paths))
(root/'SHA256SUMS').write_text(checksums)
with zipfile.ZipFile(root/'installed-validation-evidence.zip','w',zipfile.ZIP_DEFLATED) as archive:
    for path in [*paths,root/'SHA256SUMS']:archive.write(path,path.relative_to(root))
print(json.dumps({'archive':str(root/'installed-validation-evidence.zip'),'bytes':(root/'installed-validation-evidence.zip').stat().st_size,
                  'installed_members_verified':len(installed),'scores':{k:v['score'] for k,v in summary.items()}}),flush=True)
