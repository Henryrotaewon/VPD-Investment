"""Reproduce remote failure through exact pinned push/finish functions, isolated git only."""
import subprocess,tempfile,os,json,pathlib
source=pathlib.Path('target/run_contest.sh').read_text()
push=next(x for x in source.splitlines() if x.startswith('push()'))
finish=next(x for x in source.splitlines() if x.startswith('finish()'))
yaml=pathlib.Path('target/workflow.yml').read_text()
def run(args,cwd=None,check=True):
 return subprocess.run(args,cwd=cwd,check=check,capture_output=True,text=True)
with tempfile.TemporaryDirectory() as d:
 p=pathlib.Path(d);bare=p/'remote.git';old=p/'worker';new=p/'successor'
 run(['git','init','--bare',str(bare)]);run(['git','clone',str(bare),str(old)])
 run(['git','config','user.email','audit@example.invalid'],old);run(['git','config','user.name','Audit Fixture'],old)
 (old/'ledger.jsonl').write_text('old\n');run(['git','add','.'],old);run(['git','commit','-m','old'],old);run(['git','push','origin','HEAD'],old)
 hook=bare/'hooks/pre-receive';hook.write_text('#!/bin/sh\nexit 1\n');hook.chmod(0o755)
 (old/'ledger.jsonl').write_text('old\nnew-fill\n')
 env=os.environ|{'L':str(old),'GITHUB_OUTPUT':str(p/'output')}
 script='set -uo pipefail\nsleep(){ :; }\n'+push+'\n'+finish+'\nok=1\nfinish 1\n'
 proc=subprocess.run(['bash','-c',script],env=env,capture_output=True,text=True)
 run(['git','clone',str(bare),str(new)])
 print(json.dumps(dict(worker_ledger=(old/'ledger.jsonl').read_text(),successor_ledger=(new/'ledger.jsonl').read_text(),shell_exit=proc.returncode,handoff_output=(p/'output').read_text(),workflow_handoff_on_again="steps.loop.outputs.again == '1'" in yaml,remote_rejected='pre-receive hook declined' in proc.stderr,local_head=run(['git','rev-parse','HEAD'],old).stdout.strip(),remote_head=run(['git','rev-parse','HEAD'],new).stdout.strip()),ensure_ascii=False))
