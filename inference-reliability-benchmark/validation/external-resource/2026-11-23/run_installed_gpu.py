"""Validate installed wheels with unchanged packaged external-pressure cases."""
import argparse
import hashlib
from importlib import metadata, resources
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
import jq
import yaml
import reliability_benchmark
import reliability_harness
from reliability_benchmark.cli import cases
from reliability_benchmark.scoring import score
from reliability_harness import Harness
from reliability_harness.cli import save_json
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators

CASE_IDS=['c2-cpu-quota','c2-memory-reclaim','c2-device-clock','c2-network-bandwidth','c2-slow-device']


def write(path,value):
    path.write_text(json.dumps(value,indent=2),encoding='utf-8')


def command(argv):
    p=subprocess.run(argv,capture_output=True,text=True,timeout=120)
    row={'argv':argv,'returncode':p.returncode,'stdout':p.stdout.strip(),'stderr':p.stderr.strip()}
    if p.returncode:raise RuntimeError(json.dumps(row))
    return row


def independent_score(session,directory):
    values=[]; items=[]
    for row in session['runs']:
        result=json.loads((directory/row['result']).read_text())
        record=result['record']; declaration=record.get('metadata',{}).get('scoring')
        if declaration is None:values.append(result['verdict'])
        else:
            for criterion in declaration['criteria']:
                value=record.get('criterion_results',{}).get(criterion,{}).get('value')
                values.append(value); items.append({'case':record['case_id'],'criterion':criterion,'value':value,'points':int(value is True)})
    result={'total':len(values),'passed':sum(v is True for v in values),'failed':sum(v is False for v in values),
            'undetermined':sum(v is None for v in values),'score':sum(v is True for v in values)/len(values)}
    if items:result['items']=items
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine',choices=['sglang','vllm'],required=True)
    parser.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args(); out=args.output_dir.resolve(); out.mkdir(parents=True,exist_ok=False)
    assert not os.environ.get('PYTHONPATH'),'PYTHONPATH must not shadow installed wheels'
    prefix=Path(sys.prefix).resolve()
    for module in [reliability_harness,reliability_benchmark]:assert Path(module.__file__).resolve().is_relative_to(prefix),module.__file__
    devices=['4','5'] if args.engine=='sglang' else ['6','7']
    relative='sglang/airr20/native-tp2.yaml' if args.engine=='sglang' else 'vllm/airr20/pp2.yaml'
    original=resources.files('reliability_harness').joinpath('templates/'+relative).read_bytes()
    deployment=yaml.safe_load(original)
    deployment['launch']['env']['CUDA_VISIBLE_DEVICES']=','.join(devices)
    if args.engine=='vllm':
        deployment['launch'].update(container='reliability-vllm-load-20261122',endpoint='http://{container_ip}:6357')
    assert deployment['launch']['argv']==yaml.safe_load(original)['launch']['argv']
    template=out/'deployment.yaml'; template.write_text(yaml.safe_dump(deployment,sort_keys=False),encoding='utf-8')
    inputs=out/'inputs'; inputs.mkdir(); suite=out/'suite'; suite.mkdir(); replayed=out/'replayed'; replayed.mkdir()
    catalog=cases(); paths=[]; manifest={'engine':args.engine,'python':sys.executable,'packages':{},'cases':{},
      'packaged_template_sha256':hashlib.sha256(original).hexdigest(),'template_sha256':hashlib.sha256(template.read_bytes()).hexdigest(),
      'deployment_changes':{'CUDA_VISIBLE_DEVICES':','.join(devices),**({'container':deployment['launch']['container'],'endpoint':deployment['launch']['endpoint']} if args.engine=='vllm' else {})}}
    for name,module in [('inference-reliability-harness',reliability_harness),('inference-reliability-benchmark',reliability_benchmark)]:
        manifest['packages'][name]={'version':metadata.version(name),'module':module.__file__}
    for case_id in CASE_IDS:
        raw=catalog[case_id].read_bytes(); path=inputs/(case_id+'.yaml'); path.write_bytes(raw); paths.append(path)
        manifest['cases'][case_id]={'sha256':hashlib.sha256(raw).hexdigest(),'unchanged_packaged_bytes':path.read_bytes()==raw}
    write(out/'manifest.json',manifest)
    bin_dir=Path(sys.executable).parent
    write(out/'operations.json',json.loads(command([str(bin_dir/'reliability-harness'),'operations','--template',str(template)])['stdout']))
    write(out/'validate.json',command([str(bin_dir/'reliability-benchmark'),'validate',*map(str,paths),'--template',str(template)]))
    container=deployment['launch']['container']; info=json.loads(command(['docker','inspect',container])['stdout'])[0]
    relative_group=next(x[3:] for x in Path(f'/proc/{info["State"]["Pid"]}/cgroup').read_text().splitlines() if x.startswith('0::'))
    cgroup=Path('/sys/fs/cgroup')/relative_group.lstrip('/')

    def snapshot():
        return {**{key:(cgroup/key).read_text().strip() for key in ['cpu.max','memory.high']},
          'qdisc':json.loads(command(['docker','exec',container,'tc','-j','-s','qdisc','show','dev','eth0'])['stdout']),
          'gpu':command(['nvidia-smi','-i',','.join(devices),'--query-gpu=index,uuid,clocks.sm,clocks.applications.graphics,power.limit,utilization.gpu,memory.used','--format=csv,noheader,nounits']),
          'gpu_processes':command(['nvidia-smi','-i',','.join(devices),'--query-compute-apps=gpu_uuid,pid,process_name','--format=csv,noheader,nounits']),
          'processes':command(['docker','top',container,'-eo','pid,pgid,comm'])}

    def restored(snapshot_value):
        return snapshot_value['cpu.max']==before['cpu.max'] and snapshot_value['memory.high']==before['memory.high'] and all(x.get('kind')=='noqueue' for x in snapshot_value['qdisc'] if x.get('root'))

    before=snapshot(); write(out/'before.json',before)
    assert not before['gpu_processes']['stdout']
    for line in before['gpu']['stdout'].splitlines():
        fields=[value.strip() for value in line.split(',')]
        assert int(fields[-2])==0 and int(fields[-1])<100,fields
    assert before['memory.high']=='max' and all(x.get('kind')=='noqueue' for x in before['qdisc'] if x.get('root'))
    assert before['cpu.max']==('max 100000' if args.engine=='sglang' else '800000 100000')
    assert [x.split()[-1] for x in before['processes']['stdout'].splitlines()[1:]]==(['sshd'] if args.engine=='sglang' else ['sleep'])
    expected_gpus={line.split(',')[1].strip() for line in before['gpu']['stdout'].splitlines()}
    write(out/'gpu-default.json',command(['docker','exec','--privileged',container,'nvidia-smi','-i',','.join(devices),'-rgc']))
    summary={'runs':[],'release':None,'environment':[]}; verification={'cases':[]}; harness=None; compiled={}
    try:
        print(json.dumps({'stage':'starting','engine':args.engine}),flush=True)
        harness=Harness.start(template); summary['deployment']=harness.environment.deployment
        print(json.dumps({'stage':'ready','engine':args.engine,'pgid':harness.environment.target.pgid}),flush=True)
        for index,path in enumerate(paths,1):
            print(json.dumps({'stage':'case_start','engine':args.engine,'case':path.stem}),flush=True)
            result=harness.run(path); name=f'{index:02d}-{path.stem}.json'; save_json(suite/name,result)
            row={'case':str(path),'result':name,'pgid':harness.environment.target.pgid,'run_id':result['record']['run_id'],'verdict':result['verdict']}
            summary['runs'].append(row); write(out/'progress.json',summary)
            after=snapshot(); write(out/(path.stem+'-after.json'),after)
            validators()['result'].validate(result); source=yaml.safe_load(path.read_bytes())
            assert result['record'].get('metadata')==source.get('metadata')
            assert replay(result)==result
            command([str(bin_dir/'reliability-harness'),'replay',str(suite/name),'--output',str(replayed/name)])
            assert json.loads((replayed/name).read_text())==result
            transforms=0
            for task,runs in result['record']['runs'].items():
                for attempt,run in enumerate(runs):
                    if run['operation_id']=='kernel.transform' and 'output' in run:
                        arguments=run['arguments']; expression=arguments['jq']
                        if expression not in compiled:compiled[expression]=jq.compile(expression)
                        assert compiled[expression].input_value(arguments['value']).all()==[run['output']],(path.stem,task,attempt)
                        transforms+=1
            selected=None
            if source['tasks']['configuration']['arguments']['value']['resource']=='gpu_clock':
                initial=result['record']['runs'].get('initial',[])
                if initial and 'output' in initial[0]:
                    selected={x['id'] for x in initial[0]['output']['devices']}; assert selected==expected_gpus
            check={'case':path.stem,'record_error':result['record']['error'],'metadata_preserved':True,'schema_valid':True,'cli_replay_equal':True,'transforms_recalculated':transforms,'controls_restored':restored(after),'discovered_gpu_ids':sorted(selected) if selected else None,'verdict':result['verdict'],'criterion_results':result['record']['criterion_results']}
            verification['cases'].append(check); write(out/'verification-progress.json',verification)
            print(json.dumps({'stage':'case_done','engine':args.engine,'case':path.stem,'verdict':result['verdict'],'error':result['record']['error'],'controls_restored':restored(after)}),flush=True)
            assert restored(after),'control restoration failed; not starting another case'
    except BaseException as exc:
        summary['error']={'type':type(exc).__name__,'message':str(exc),'traceback':traceback.format_exc()}
        print(json.dumps({'stage':'error','engine':args.engine,**summary['error']}),flush=True)
    finally:
        if harness is not None:
            try:harness.close()
            except BaseException as exc:summary['close_error']=repr(exc)
            summary['release']=harness.release_result; summary['environment']=harness.environment.observations
        write(suite/'session.json',summary)
        final=snapshot(); write(out/'after.json',final)
        verification['final_controls_restored']=restored(final)
        verification['final_no_gpu_processes']=not final['gpu_processes']['stdout']
        verification['final_original_processes_only']=[x.split()[-1] for x in final['processes']['stdout'].splitlines()[1:]]==[x.split()[-1] for x in before['processes']['stdout'].splitlines()[1:]]
        if summary['runs']:
            result_score=score(summary,suite); write(suite/'score.json',result_score)
            independent=independent_score(summary,suite); write(out/'score-recalculated.json',independent)
            verification['score_equal']=independent==result_score; verification['score']=result_score
        verification['release']=summary['release']; write(out/'verified.json',verification)
    print(json.dumps({'stage':'finished','engine':args.engine,'score':verification.get('score'),'verification':{k:v for k,v in verification.items() if k not in ['cases','score']},'error':summary.get('error')}),flush=True)
    assert len(summary['runs'])==len(paths) and not summary.get('error') and not summary.get('close_error')
    assert all(verification[key] for key in ['final_controls_restored','final_no_gpu_processes','final_original_processes_only','score_equal'])
    assert summary['release']['remaining']==0


if __name__=='__main__':main()
