"""Validate one generated trial using the installed WSL runtimes. Never starts an experiment or sends to a vendor."""

import argparse
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

ALPHA = r"""
import hashlib,sys,socket,json,os,csv,math
from pathlib import Path
from datetime import datetime
from alpha_lab.config import load_config
assert {s for _,s in socket.if_nameindex()}=={'lo'}
assert not Path('/mnt/e').exists() and not Path('/mnt/c').exists() and not Path('/relay/model.sock').exists()
assert not any('API_KEY' in k for k in os.environ)
manifest=json.loads(Path('/input/manifest.json').read_text());task=load_config('/input/task.json');f=Path(task.data_path)
assert str(f)=='/input/observations.csv' and f.is_file() and not os.access(f,os.W_OK)
assert hashlib.sha256(f.read_bytes()).hexdigest()==manifest['sha256']
with f.open() as stream: rows=list(csv.DictReader(stream))
assert len(rows)==manifest['rows'] and len(rows)>=2
assert rows[0]['date']==manifest['first'] and rows[-1]['date']==manifest['last']
assert [r['date'] for r in rows]==sorted(set(r['date'] for r in rows))
purpose=manifest.get('purpose','inspection');assert purpose in ('inspection','point_in_time')
assert manifest.get('point_in_time_verified',False)==(purpose=='point_in_time')
late=0
for r in rows:
    d=r['date']; stamp=datetime.fromisoformat(r['observed_at_cst']);cut=datetime.fromisoformat(manifest['as_of'])
    deadline=datetime.fromisoformat(f"{d[:4]}-{d[4:6]}-{d[6:]}T{manifest.get('decision_time_cst','15:00:00')}+08:00")
    if stamp>deadline or deadline>cut:late+=1
    assert r['symbol']==manifest['asset'] and r['date']<=manifest['requested']
    assert datetime.fromisoformat(r['observed_at_cst'])<=datetime.fromisoformat(manifest['as_of'])
    assert math.isclose(float(r['close'])/float(r['pre_close'])-1,float(r['return_1d']),abs_tol=1e-12)
if purpose=='point_in_time':
    assert late==0 and manifest['requested_rows']==len(rows) and rows[-1]['date']==manifest['requested']
assert late==manifest.get('late_rows',late)
print(json.dumps(dict(verified=True,offline=True,purpose=purpose,late_rows=late,rows=len(rows),last=manifest['last'],sha256=manifest['sha256'],domain=task.domain)))
"""

TA = r"""
import os,subprocess,json,threading,socket,http.server,hashlib
from pathlib import Path
assert {s for _,s in socket.if_nameindex()}=={'lo'} and not Path('/mnt/e').exists()
assert not any('API_KEY' in k for k in os.environ)
text=Path('/brief.txt').read_text(encoding='utf8');doc=json.loads(text.splitlines()[-1]);assert not set(doc)&{'question','positions','account','holding'};assert 'portfolio' not in doc['modules']
received=[]
class Capture(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        def walk(x):
            if isinstance(x,dict):return any(map(walk,x.values()))
            if isinstance(x,list):return any(map(walk,x))
            return isinstance(x,str) and text.strip() in x
        received.append((self.path,walk(payload)));self.send_error(403,'offline input capture only')
server=http.server.HTTPServer(('127.0.0.1',0),Capture)
threading.Thread(target=server.serve_forever,daemon=True).start()
env=dict(os.environ,TRADINGAGENTS_HOME='/tmp/session',TRADINGAGENTS_SYNC='off',TRADINGAGENTS_NO_UPDATE_CHECK='1',TRADINGAGENTS_BASE_URL='http://127.0.0.1:'+str(server.server_port)+'/v1',TRADINGAGENTS_MODEL='local-only',TRADINGAGENTS_MODEL_API_KEY='offline-placeholder')
Path('/tmp/session').mkdir();Path('/tmp/session/config.json').write_text(json.dumps({'sync':'off','model':'openai-compatible/local-only','providers':{'openai-compatible':{'baseURL':env['TRADINGAGENTS_BASE_URL'],'contextWindow':131072}}}))
version=subprocess.check_output(['/ta','--version'],env=env,text=True).strip()
r=subprocess.run(['/ta','--limit','question.time=12s','-p',text],env=env,text=True,capture_output=True,timeout=18);server.shutdown()
if not any(ok for _,ok in received):raise SystemExit('No matching outbound payload '+str(received)+' '+r.stderr[-205:]+r.stdout[-180:])
print(json.dumps(dict(verified=True,offline=True,version=version,symbol=doc['symbol'],modules=doc['modules'],request=received[0][0],brief_sha256=hashlib.sha256(text.encode()).hexdigest(),provider_called=False)))
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=("alpha", "ta"))
    ap.add_argument("input", type=Path)
    args = ap.parse_args()
    if sys.platform != "linux" or not __debug__:
        ap.error("Run using WSL Python without optimization")
    f = args.input.resolve(strict=True)
    base = Path.home() / "finance-labs"
    os.chdir(base)
    sys.argv = ["deploy.py", "noop"]
    env = runpy.run_path("deploy.py")
    box = env["box"](None, "check")

    def expose(path, dest):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2000000:
            raise ValueError("not a bounded input file")
        box.extend(["--ro-bind", str(path), dest])

    if args.kind == "alpha":
        for name in ("manifest.json", "task.json", "observations.csv"):
            expose(f / name, "/input/" + name)
        code = ALPHA
    else:
        expose(f, "/brief.txt")
        box.extend(["--ro-bind", str(base / "tauric/bin/tradingagents"), "/ta"])
        code = TA
    r = subprocess.run([*box, env["PY"], "-B", "-c", code], capture_output=True, text=True, timeout=23)
    if r.returncode:
        raise SystemExit("isolated validation failed: " + r.stderr[-530:] + r.stdout[-240:])
    result = json.loads(r.stdout)
    assert result["verified"]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
