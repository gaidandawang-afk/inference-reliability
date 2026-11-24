"""Archive this experiment's inputs and observations, excluding installed environments."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

root = Path('/tmp/harness-calibration-IKlhzxsk')
validation = root / 'validation'
status = json.loads((validation / 'status.json').read_text())
assert status['stage'] == 'complete', status
for engine in ('sglang', 'vllm', 'vllm-quota'):
    session = json.loads((root / engine / 'session.json').read_text())
    assert session['release']['remaining'] == 0
quota = json.loads((root / 'vllm-quota/quota-control.json').read_text())
assert quota['last_restore']['restored'] is True
verifier = root / 'verify_observations.py'
subprocess.run([sys.executable, str(verifier), '--root', str(validation)], check=True)
release = {'gpus': subprocess.check_output([
    'nvidia-smi', '--query-gpu=index,uuid,memory.used', '--format=csv,noheader'], text=True), 'containers': {}}
for container in ('sglang-ssh-nightly-cu13-20261010', 'reliability-vllm-load-20261122'):
    processes = subprocess.check_output(['docker', 'top', container, '-eo', 'pid,pgid,comm'], text=True)
    assert len(processes.strip().splitlines()) == 2, processes
    state, = json.loads(subprocess.check_output(['docker', 'inspect', container], text=True))
    release['containers'][container] = {'processes': processes, 'id': state['Id'],
        'image': state['Image'], 'cpu': {key: state['HostConfig'][key] for key in ('NanoCpus', 'CpuQuota', 'CpuPeriod')},
        'clock_cpu': subprocess.check_output(['docker', 'exec', container, 'cat',
            '/proc/self/timens_offsets', '/sys/fs/cgroup/cpu.max', '/sys/fs/cgroup/cpuset.cpus.effective'], text=True)}
(validation / 'release-check.json').write_text(json.dumps(release, indent=2))
files = {}
for path in root.rglob('*'):
    relative = path.relative_to(root)
    if not path.is_file() or 'venv' in relative.parts or '__pycache__' in relative.parts:
        continue
    if path.name in ('evidence.zip', 'evidence-manifest.json'):
        continue
    files[relative.as_posix()] = path
manifest = {name: sha256(path.read_bytes()).hexdigest() for name, path in sorted(files.items())}
(root / 'evidence-manifest.json').write_text(json.dumps(manifest, indent=2))
with ZipFile(root / 'evidence.zip', 'w', ZIP_DEFLATED, compresslevel=6) as archive:
    for name, path in files.items():
        archive.write(path, name)
    archive.write(root / 'evidence-manifest.json', 'evidence-manifest.json')
print(json.dumps({'files': len(files), 'zip_bytes': (root / 'evidence.zip').stat().st_size,
                  'sha256': sha256((root / 'evidence.zip').read_bytes()).hexdigest(), 'release': release}))
