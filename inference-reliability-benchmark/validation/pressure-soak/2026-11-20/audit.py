import json, subprocess, socket
from pathlib import Path
from urllib.parse import urlsplit
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators

def command(*args): return subprocess.check_output(args,text=True).strip()
summary=[]
groups={}
endpoints=set()
for label in ['sglang','vllm-verified']:
 root=Path(label)
 session=json.loads((root/'suite/session.json').read_text())
 for run in session['runs']:
  result=json.loads((root/'suite'/run['result']).read_text())
  validators()['result'].validate(result)
  assert replay(result)['record']['criterion_results']==result['record']['criterion_results']
  r=result['record']['runs']
  row={'engine':label,'case':Path(run['case']).stem,'verdict':result['verdict'],'pgid':run['pgid'],'not_true':{k:v for k,v in result['record']['criterion_results'].items() if v['value'] is not True}}
  if 'pressure' in r:
   row['peaks']={field:max(s['value'] for v in r['pressure'] for s in v['output'][field]) for field in ['running','waiting','kv_used_ratio']}
  if 'profile' in r:
   baseline=r['baseline'][0]['output']
   row['elapsed_seconds']=r['tick'][-1]['output']['monotonic_seconds']-r['begin'][0]['output']['monotonic_seconds']
   row['rounds']=len(r['profile'])
   row['max_growth']={k:max(x['output'][k]-baseline[k] for x in r['profile']) for k in ['rss_bytes','fds','threads']}
  summary.append(row)
for base in ['sglang','vllm','vllm-verified','startup-probe']:
 for path in Path(base).rglob('session.json'):
  s=json.loads(path.read_text())
  for e in s['environment']:
   if e['event']=='start':groups.setdefault(e['container'],set()).add(e['pgid']);endpoints.add(e['endpoint'])
   if e['event']=='release':assert e['remaining']==0
post={'containers':{},'endpoints':{},'gpu':command('nvidia-smi','--query-gpu=index,uuid,memory.used,memory.total','--format=csv,noheader')}
for container,pgids in groups.items():
 info,=json.loads(command('docker','inspect',container))
 rows=command('docker','exec',container,'ps','-eo','pid,pgid,state,comm').splitlines()[1:]
 live=[line.strip() for line in rows if int(line.split()[1]) in pgids and line.split()[2] not in ('Z','X')]
 assert not live
 post['containers'][container]={'image':info['Image'],'running':info['State']['Running'],'pgids':sorted(pgids),'live':live}
for endpoint in endpoints:
 u=urlsplit(endpoint)
 with socket.socket() as s:
  s.settimeout(2);listening=s.connect_ex((u.hostname,u.port))==0
 assert not listening
 post['endpoints'][endpoint]={'listening':listening}
Path('verified.json').write_text(json.dumps(summary,indent=2))
Path('postflight.json').write_text(json.dumps(post,indent=2))
print(json.dumps(summary,indent=2))
