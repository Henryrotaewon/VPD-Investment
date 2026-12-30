"""Same original audit item 9 fixtures, extend only late mandatory-slot timing.
Run with exact pinned target and original audit_assessment_schedule on PYTHONPATH.
"""
import sys,types,tempfile,json
from pathlib import Path
sys.modules['strategy']=types.ModuleType('strategy')
sys.modules['strategy'].params=lambda cfg:{"name":"audit_fixture"}
import audit_assessment_schedule as a
from core import ms
with tempfile.TemporaryDirectory(prefix='eval-boundary-') as d:
    root=Path(d)
    for sec in (90,120):
        p=root/str(sec);b,m=a.make(p,a.CFG['rounds'][0]);k=a.opened(b,a.T+1000)
        x=a.T+60*a.M;m.t=x+1000*sec;b.desk.done[x]=a.FX(x);b.due_points(m.t)
        print(json.dumps({'late_seconds':sec,'rows':a.rows(p,'marks.jsonl')[1:]},ensure_ascii=False))
    p=root/'end';b,m=a.make(p,a.CFG['rounds'][0]);k=a.opened(b,a.T+1000)
    end=ms(a.CFG['rounds'][0]['end_kst']);b.m['marked']=end-30*a.M;m.t=end+3*a.M;b.desk.done[end]=a.FX(end);b.due_points(m.t)
    print(json.dumps({'case':'late_end','closed':b.m['closed'],'row':a.rows(p,'marks.jsonl')[-1]},ensure_ascii=False))
    p=root/'daily';b,m=a.make(p,a.CFG['rounds'][0]);x=ms('2027-01-04T07:30:00+09:00');m.t=x
    b.point('07:30',4_750_000,x,a.FX(x,'잠정'),x)
    print(json.dumps({'case':'0730_mdd','include':b.with_0730,'actual_fraction':b.m['mdd'],'expected_fraction':0.05,'last':a.rows(p,'marks.jsonl')[-1]},ensure_ascii=False))
