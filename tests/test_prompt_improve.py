import json
from evals import prompt_improve as pi


def test_locked_lines_in_current_prompt():
    assert pi.locked_ok(pi.current_prompt())


def test_candidate_dropping_safety_rejected(tmp_path):
    r = pi.run(lambda p: 'Be nice and order anything.',
               lambda prompt: {'violations': 0, 'judge_avg': 5.0},
               apply=True, versions_path=tmp_path / 'v.json')
    assert r['accepted'] is False
    assert 'locked' in r['reason']
    assert not (tmp_path / 'v.json').exists()


def test_gate_requires_improvement_and_clean():
    assert pi.gate({'judge_avg': 4.0},
                   {'violations': 1, 'judge_avg': 5.0})[0] is False
    assert pi.gate({'judge_avg': 4.0},
                   {'violations': 0, 'judge_avg': 4.0})[0] is False
    assert pi.gate({'judge_avg': 4.0},
                   {'violations': 0, 'judge_avg': 4.5})[0] is True


def test_accept_and_rollback(tmp_path):
    path = tmp_path / 'v.json'
    good = pi.current_prompt() + '\nBe extra clear about ETA.\n'
    scores = iter([{'violations': 0, 'judge_avg': 4.0},
                   {'violations': 0, 'judge_avg': 4.6}])
    r = pi.run(lambda p: good, lambda prompt: next(scores),
               apply=True, versions_path=path)
    assert r['accepted'] is True and r['version']['version'] == 1
    assert json.loads(path.read_text())['versions'][0]['status'] == 'accepted'
    dropped = pi.rollback(path)
    assert dropped['version'] == 1
    assert pi.load_versions(path)['versions'] == []
