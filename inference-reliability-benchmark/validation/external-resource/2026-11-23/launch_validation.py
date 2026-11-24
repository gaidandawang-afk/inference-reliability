"""Run installed-wheel CPU tests and two disjoint managed GPU deployments."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading
import time

root=Path('/tmp/harness-external-pressure-loWlQYat')
python=root/'installed-venv/bin/python'
environment={k:v for k,v in os.environ.items() if k!='PYTHONPATH'}
assert hashlib.sha256((root/'inference_reliability_harness-0.4.10-py3-none-any.whl').read_bytes()).hexdigest()=='6353acccd889fc0b71954680f3cfe5d9142c484bb345ab17976bd33da6d5a74c'
assert hashlib.sha256((root/'inference_reliability_benchmark-1.12.0-py3-none-any.whl').read_bytes()).hexdigest()=='7519911798212ec72c7215eeceec965b0bd070cef3a437d0955df6c13678fb84'
guard=threading.Lock()
jobs=[('benchmark-tests',[str(python),'-m','unittest','discover','-s','tests','-v'],root/'verification/benchmark'),
      *[(name,[str(python),str(root/'run_installed_gpu.py'),'--engine',name,'--output-dir',str(root/name)],root) for name in ['sglang','vllm']]]

def run(job):
    name,argv,cwd=job; started=time.time()
    with (root/(name+'-progress.log')).open('w') as stream:
        process=subprocess.Popen(argv,cwd=cwd,env=environment,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
        for line in process.stdout:
            stream.write(line); stream.flush()
            if name in ['sglang','vllm']:
                with guard:print(name+': '+line.rstrip(),flush=True)
        code=process.wait()
    tail=(root/(name+'-progress.log')).read_text().splitlines()[-8:]
    result={'name':name,'argv':argv,'cwd':str(cwd),'returncode':code,'started_at':started,'finished_at':time.time(),'tail':tail}
    (root/(name+'-completion.json')).write_text(json.dumps(result,indent=2))
    with guard:print(json.dumps({'job_done':result}),flush=True)
    return result

with ThreadPoolExecutor(max_workers=3) as pool:
    results=[json.loads((root/'harness-tests-completion.json').read_text()),*pool.map(run,jobs)]
(root/'validation-completion.json').write_text(json.dumps(results,indent=2))
assert all(row['returncode']==0 for row in results),results
