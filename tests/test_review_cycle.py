import json
from datetime import datetime, timedelta

from scripts import review_team as team
from services.improvement_service import ImprovementSettings, save, storage


def run_queue(tmp_path, monkeypatch, outcomes):
    db = tmp_path / 'data.db'
    cfg = storage(db)
    save(cfg / 'settings.json', ImprovementSettings(mode='auto').model_dump())
    save(cfg / 'models.json', [])
    batch = {'id':'batch', 'sha':'abc', 'items':[{'limitations':''}], 'consolidated': True,
             'issues':[{'id':str(i), 'input':0, 'inputs':[], 'state':'queued'} for i in range(4)]}
    save(tmp_path / 'state.json', {'seen':[], 'batches':[batch]})
    calls = []
    def process(job, *args):
        calls.append(job['id'])
        job['state'] = next(outcomes)
        args[-1]()
    monkeypatch.setattr(team, 'process', process)
    monkeypatch.setattr(team, 'capture', lambda db: calls.append('scan'))
    monkeypatch.setattr(team, 'inbox', lambda *args: [])
    def run(now, manual=False):
        team.execute(db, tmp_path, None, now, manual=manual)
        return json.loads((cfg / 'latest.json').read_bytes())
    return run, calls


def test_full_rest_even_with_restart_and_new_records(tmp_path, monkeypatch):
    run, calls = run_queue(tmp_path, monkeypatch, iter(['approved'] * 4))
    now = datetime(2026,12,16,21,30,tzinfo=team.IST)
    report = run(now)
    assert report['status']=='cooldown' and report['round_approved']==2
    until = datetime.fromisoformat(report['next_run'])
    assert now + timedelta(hours=5) <= until < now + timedelta(hours=5,minutes=1)
    run(until - timedelta(seconds=1), True)
    run(until - timedelta(seconds=1))
    assert calls == ['0','1']
    report = run(until)
    assert calls == ['0','1','2','3']
    run(datetime.fromisoformat(report['next_run']))
    assert calls[-1] == 'scan'


def test_rejections_retry_same_job_keep_first_approval(tmp_path, monkeypatch):
    run, calls = run_queue(tmp_path, monkeypatch, iter(['approved','pending','pending','approved']))
    r = run(datetime.now(team.IST))
    assert r['round_approved']==1 and r['wait_reason']=='attempts'
    assert calls == ['0','1','1']
    r = run(datetime.fromisoformat(r['next_run']))
    assert calls == ['0','1','1','1']
    assert r['round_approved']==2 and r['wait_reason']=='approved'


def test_migrate_active_pair():
    q = {'batches':[{'issues':[{'state':'approved'}, {'state':'approved'}]}]}
    at = datetime.now(team.IST)
    assert not team.begin_cycle(q, at + timedelta(minutes=3), 2, at)
    assert team.cycle_info(q)['next_run'] == (at + timedelta(hours=5)).isoformat()


def test_upgrade_migrates_without_touching_analysis(tmp_path, monkeypatch):
    run, calls = run_queue(tmp_path, monkeypatch, iter([]))
    path = tmp_path / 'state.json'
    q = json.loads(path.read_bytes())
    for job in q['batches'][0]['issues'][:2]:
        job['state'] = 'approved'
    save(path, q)
    control = storage(tmp_path / 'data.db') / 'control.json'
    save(control, {'action':'pause', 'resume_after_checkpoint':True})
    report = run(datetime.now(team.IST))
    assert not calls
    assert report['round_approved'] == 2 and report['wait_reason'] == 'approved'
    assert json.loads(control.read_bytes())['action'] == 'resume'
