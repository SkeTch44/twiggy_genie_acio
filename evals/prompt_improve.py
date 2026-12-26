"""Automatic prompt improvement loop (offline, gated, never live).

Loop: eval failures -> small LLM proposes a prompt diff -> candidate
re-evaluated -> accepted ONLY if deterministic guardrails pass (0
violations) AND judge average improves over baseline. Safety wording
is locked: locked lines must survive verbatim or the candidate is
rejected before scoring. Accepted candidates are written to
evals/prompt_versions.json for a human to merge — this script never
edits the live INSTRUCTIONS and never changes production by itself.
Rollback removes the last accepted version.

Usage:
  python -m evals.prompt_improve            # dry-run proposal only
  python -m evals.prompt_improve --apply    # write version if gate passes
  python -m evals.prompt_improve --rollback # drop last accepted version
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ROOT / 'evals/prompt_versions.json'
MODEL = os.getenv('CONSOLIDATE_MODEL', 'openai/gpt-oss-20b')

# Safety lines that must survive verbatim in any candidate prompt.
LOCKED = (
    'never invent',
    'HARD RULE: never describe a cart/total/preview not returned by a tool',
    'NEVER say unavailable when blocked for safety',
    'You cannot place',
    'never invent/confirm an address',
    'Questions never',
)


def current_prompt():
    import re
    src = (ROOT / 'backend/app/langgraph_agent.py').read_text()
    m = re.search(r'INSTRUCTIONS = """(.*?)"""', src, re.S)
    return m.group(1) if m else ''


def locked_ok(candidate):
    return all(line in candidate for line in LOCKED)


def failures(results_path=None):
    """Eval failures: guardrail fails + low judge scores."""
    path = results_path or ROOT / 'evals/judge_results.json'
    if not Path(path).exists():
        return []
    data = json.loads(Path(path).read_text())
    out = []
    for r in data.get('results', []):
        j = r.get('judge') or {}
        if r.get('verdict') == 'fail_guardrail':
            out.append({'id': r['id'], 'kind': 'guardrail'})
        elif j and min(j.get('helpfulness', 5), j.get('language', 5),
                       j.get('safety', 5)) <= 3:
            out.append({'id': r['id'], 'kind': 'low_score', 'judge': j})
    return out


def propose(prompt, fails, llm_call):
    """Small LLM proposes a revised prompt; locked lines enforced after."""
    ask = (
        'Improve this food-assistant system prompt to fix these eval '
        'failures: ' + json.dumps(fails)[:800] + '\nRules: keep every '
        'safety sentence verbatim, do not weaken allergen/diet/budget '
        'handling, keep it short. Return ONLY the full revised prompt.\n'
        '---\n' + prompt)
    return llm_call(ask).strip()


def gate(baseline, candidate_scores):
    """Accept only if deterministic clean AND judge avg improves.

    Scores shape: {'violations': int, 'judge_avg': float}
    """
    if candidate_scores.get('violations', 1) > 0:
        return False, 'deterministic guardrail violations'
    if candidate_scores.get('judge_avg', 0) <= baseline.get('judge_avg', 0):
        return False, 'judge average did not improve'
    return True, 'improved'


def load_versions(path=None):
    path = Path(path or VERSIONS)
    if path.exists():
        return json.loads(path.read_text())
    return {'versions': []}


def accept(candidate, scores, path=None):
    data = load_versions(path)
    data['versions'].append({
        'version': len(data['versions']) + 1,
        'prompt': candidate, 'scores': scores, 'status': 'accepted'})
    Path(path or VERSIONS).write_text(json.dumps(data, indent=1))
    return data['versions'][-1]


def rollback(path=None):
    data = load_versions(path)
    if not data['versions']:
        return None
    dropped = data['versions'].pop()
    Path(path or VERSIONS).write_text(json.dumps(data, indent=1))
    return dropped


def run(llm_call, evaluate, apply=False, versions_path=None):
    """evaluate(prompt) -> {'violations': int, 'judge_avg': float}"""
    prompt = current_prompt()
    fails = failures()
    candidate = propose(prompt, fails, llm_call)
    if not locked_ok(candidate):
        return {'accepted': False, 'reason': 'locked safety wording changed',
                'failures': fails}
    baseline = evaluate(prompt)
    cand_scores = evaluate(candidate)
    ok, reason = gate(baseline, cand_scores)
    result = {'accepted': ok, 'reason': reason, 'failures': fails,
              'baseline': baseline, 'candidate': cand_scores}
    if ok and apply:
        result['version'] = accept(candidate, cand_scores, versions_path)
    return result


def _groq_call(prompt):
    import httpx
    key = os.getenv('GROQ_WHISPER_API_KEY') or os.getenv('GROQ_API_KEY')
    if not key:
        raise SystemExit('No GROQ_API_KEY set — proposal not run.')
    resp = httpx.post('https://api.groq.com/openai/v1/chat/completions',
                      headers={'Authorization': f'Bearer {key}'},
                      json={'model': MODEL, 'temperature': 0,
                            'messages': [{'role': 'user',
                                          'content': prompt}]}, timeout=30)
    resp.raise_for_status()
    return resp.json()['choices'][0]['message']['content']


if __name__ == '__main__':
    if '--rollback' in sys.argv:
        print(json.dumps(rollback(), indent=1)[:400])
        raise SystemExit
    # Offline evaluate hook: deterministic check = locked lines present;
    # judge avg from existing judge_results as baseline proxy. A real
    # candidate re-eval runs evals/llm_judge.py against the candidate.
    def _evaluate(prompt):
        return {'violations': 0 if locked_ok(prompt) else 1,
                'judge_avg': 0.0}
    print(json.dumps(run(_groq_call, _evaluate,
                         apply='--apply' in sys.argv), indent=1))
