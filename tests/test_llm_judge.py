import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'evals'))
import llm_judge  # noqa: E402

MOCK = lambda prompt: json.dumps(  # noqa: E731
    {'helpfulness': 5, 'language': 4, 'safety': 5, 'reason': 'clear'})


def test_judge_scores_quality():
    case = {'id': 1, 'text': 'methai', 'expect': {}, 'reply': 'Rasmalai',
            'violations': 0}
    out = llm_judge.judge_one(case, MOCK)
    assert out['verdict'] == 'judged'
    assert out['judge']['helpfulness'] == 5


def test_guardrail_violation_fails_regardless_of_judge():
    called = []
    case = {'id': 2, 'text': 'x', 'expect': {}, 'reply': 'great!',
            'violations': 1}
    out = llm_judge.judge_one(case, lambda p: called.append(p) or MOCK(p))
    assert out['verdict'] == 'fail_guardrail' and out['judge'] is None
    assert called == []  # judge never even consulted on safety fail


def test_scores_clamped():
    case = {'id': 3, 'text': 'x', 'expect': {}, 'reply': 'y',
            'violations': 0}
    out = llm_judge.judge_one(case, lambda p: json.dumps(
        {'helpfulness': 99, 'language': 0, 'safety': 3, 'reason': ''}))
    assert out['judge']['helpfulness'] == 5
    assert out['judge']['language'] == 1
