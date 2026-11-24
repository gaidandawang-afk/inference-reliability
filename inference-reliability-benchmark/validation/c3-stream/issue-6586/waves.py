"""Run issue #6586's curl clients against a real, already ready OpenAI endpoint."""
import argparse
import json
import signal
import subprocess
import time
from pathlib import Path

MODEL = "meta-llama/Meta-Llama-3-8B"
MESSAGES = [{"role":"system","content":"You are a poetic assistant, skilled in explaining complex programming concepts with creative flair."},
            {"role":"user","content":"Compose a poem that explains the concept of recursion in programming."}]

def probe(url, output):
    body = {"model": MODEL, "messages": [{"role":"user","content":"Say hello."}], "max_tokens": 4,"temperature":0,"ignore_eos":True}
    p = subprocess.run(["curl","-sS","--max-time","30","-o",str(output),"-w","%{http_code}",
                        url,"-H","Content-Type: application/json","-d",json.dumps(body)], capture_output=True,text=True)
    try:
        result = json.loads(output.read_text())
        ok = (p.returncode == 0 and p.stdout == "200" and result["model"] == MODEL
              and result["choices"][0]["finish_reason"] == "length" and result["usage"]["completion_tokens"] == 4)
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        ok=False
    return {"http":p.stdout,"curl_exit":p.returncode,"error":p.stderr,"valid_completion":ok}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("out",type=Path)
    parser.add_argument("--rounds",type=int,default=10)
    a=parser.parse_args()
    a.out.mkdir(parents=True,exist_ok=False)
    result={"model":MODEL,"rounds":[],"warmup":probe(a.url,a.out/"initial-probe.json")}
    body={"model":MODEL,"max_tokens":100,"stream":True,"messages":MESSAGES}
    if result["warmup"]["valid_completion"]:
        for round_id in range(1,a.rounds+1):
            d=a.out/f"round-{round_id:02}"
            d.mkdir()
            start=time.monotonic()
            clients=[]
            row={"clients":[]}
            for wave in (1,2):
                for slot in range(1,5):
                    f=d/f"wave-{wave}-{slot}.sse"
                    t=time.monotonic()-start
                    proc=subprocess.Popen(["curl","-sS","-N","--max-time","10","-D",str(f.with_suffix(".headers")),
                                           "-o",str(f),a.url,"-H","Content-Type: application/json","-d",json.dumps(body)])
                    clients.append((wave,slot,t,f,proc))
                time.sleep(0.5)
            for wave,slot,t,f,proc in clients:
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            row["disconnect_s"]=time.monotonic()-start
            for wave,slot,t,f,proc in clients:
                rc=proc.wait()
                data=f.read_bytes() if f.exists() else b""
                row["clients"].append({"wave":wave,"slot":slot,"launch_s":t,"exit":rc,"sse_events":data.count(b"data: "),
                                       "done":b"data: [DONE]" in data})
            row["probe"]=probe(a.url,d/"probe.json")
            result["rounds"].append(row)
            (a.out/"result.json").write_text(json.dumps(result,indent=2))
            print(round_id,row["probe"],flush=True)
            if not row["probe"]["valid_completion"]:break
    (a.out/"result.json").write_text(json.dumps(result,indent=2))

if __name__=="__main__":
    main()
