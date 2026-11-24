import json, runpy, traceback
from pathlib import Path
try:
    runpy.run_module('vllm.entrypoints.openai.api_server', run_name='__main__')
except BaseException as exc:
    Path('/tmp/c2c4-startup-exception.json').write_text(json.dumps({'type':type(exc).__name__, 'message':str(exc), 'frames':traceback.format_exception(exc)},indent=2))
    raise
