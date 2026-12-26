"""LLM Ops tracing + semantic-memory consolidation (harness layer).

Tracing: one SQL row per agent run — intent source, provider, latency,
tokens, tools called, guardrail outcome, error class. No message text,
no PII, no secrets. Read via GET /api/metrics (summary) — the eval/
diagnosis loop from the harness architecture: trace -> eval/observe ->
diagnose -> gate -> release.

Consolidation: after N chats (CONSOLIDATE_AFTER, default 20) a small
Groq model distills episodic chat turns into durable semantic facts.
Gate: facts never overwrite explicit taste/allergens (those live in
users.profile and always win); diet/allergen keys from the LLM are
dropped. Key: GROQ_WHISPER_API_KEY, fallback GROQ_API_KEY.
"""
import json
import logging
import os
import time
import uuid

import httpx
from sqlalchemy import func, insert, select, update

from . import db

log = logging.getLogger(__name__)


def langsmith_configured(env=None):
    env = os.environ if env is None else env
    return bool((env.get('LANGSMITH_API_KEY') or '').strip()
                and (env.get('LANGSMITH_TRACING') or 'true').strip().lower()
                in ('true', '1', 'yes'))


def configure_langsmith(env=None):
    """Enable LangSmith tracing only when a key exists.

    LangChain/LangGraph auto-trace when LANGSMITH_TRACING=true and
    LANGSMITH_API_KEY are set. Without a key we force tracing off so
    the app never errors or leaks; own SQL run_traces always record.
    Returns True when LangSmith tracing is active.
    """
    env = os.environ if env is None else env
    if (env.get('LANGSMITH_API_KEY') or '').strip():
        env.setdefault('LANGSMITH_TRACING', 'true')
        env.setdefault('LANGSMITH_PROJECT', 'twiggy-genie')
        # Legacy names some LangChain versions read.
        env.setdefault('LANGCHAIN_TRACING_V2', env['LANGSMITH_TRACING'])
        env.setdefault('LANGCHAIN_API_KEY', env['LANGSMITH_API_KEY'])
        env.setdefault('LANGCHAIN_PROJECT', env['LANGSMITH_PROJECT'])
    else:
        env['LANGSMITH_TRACING'] = 'false'
        env['LANGCHAIN_TRACING_V2'] = 'false'
    return langsmith_configured(env)


def _otel_span(out, guardrail):
    """One OpenTelemetry span per run (no PII). No-op without SDK."""
    try:
        from opentelemetry import trace as otel_trace
        tracer = otel_trace.get_tracer('twiggy-genie')
        with tracer.start_as_current_span('genie.run') as span:
            span.set_attribute('intent_source',
                               str(out.get('intent_source') or 'deterministic'))
            span.set_attribute('provider',
                               str(out.get('model_provider') or 'deterministic'))
            span.set_attribute('latency_ms', int(out.get('latency_ms') or 0))
            span.set_attribute('guardrail', guardrail)
    except Exception:
        pass

SMALL_MODEL = os.getenv('CONSOLIDATE_MODEL', 'openai/gpt-oss-20b')
_FORBIDDEN_FACT_KEYS = {'diet', 'allergens', 'allergy', 'veg', 'budget'}


def record_trace(engine, user_id, out):
    """Persist one run trace. Never raises into the chat path."""
    try:
        usage = out.get('usage') or {}
        tokens = usage.get('total_tokens') if isinstance(usage, dict) else None
        tools = [t.get('tool') for t in (out.get('trace') or [])
                 if isinstance(t, dict) and t.get('tool')]
        blocked = out.get('blocked_matches') or []
        guardrail = 'blocked' if blocked else 'ok'
        if out.get('error'):
            guardrail = 'error'
        _otel_span(out, guardrail)
        with engine.begin() as conn:
            conn.execute(insert(db.run_traces).values(
                id=uuid.uuid4().hex, user_id=user_id,
                created_at=time.time(),
                intent_source=str(out.get('intent_source') or 'deterministic'),
                provider=str(out.get('model_provider') or 'deterministic'),
                latency_ms=int(out.get('latency_ms') or 0),
                tokens=tokens, tools=tools, guardrail=guardrail,
                error=(str(out['error'])[:120] if out.get('error') else None)))
    except Exception:
        log.warning('Trace record failed', exc_info=True)


def trace_summary(engine):
    """Aggregate for /api/metrics: counts, avg latency, guardrail outcomes."""
    try:
        with engine.connect() as conn:
            total = conn.execute(select(func.count()).select_from(
                db.run_traces)).scalar() or 0
            avg = conn.execute(select(func.avg(
                db.run_traces.c.latency_ms))).scalar()
            by_guardrail = dict(conn.execute(select(
                db.run_traces.c.guardrail, func.count()).group_by(
                db.run_traces.c.guardrail)).all())
            by_source = dict(conn.execute(select(
                db.run_traces.c.intent_source, func.count()).group_by(
                db.run_traces.c.intent_source)).all())
        return {'runs': total,
                'avg_latency_ms': round(avg) if avg else 0,
                'guardrail': by_guardrail, 'intent_source': by_source}
    except Exception:
        return {'runs': 0, 'avg_latency_ms': 0, 'guardrail': {},
                'intent_source': {}}


def _groq_key():
    return os.getenv('GROQ_WHISPER_API_KEY') or os.getenv('GROQ_API_KEY')


def _distill(turns, llm_call=None):
    """Small-LLM distillation -> dict of durable facts (gate applied)."""
    text = '\n'.join(f"{t.get('role')}: {t.get('text', '')[:200]}"
                     for t in turns[-24:])
    prompt = ('Distill durable food-preference facts from this chat as a '
              'flat JSON object of short string values (e.g. '
              '{"likes": "spicy", "usual_city": "Delhi"}). Never include '
              'diet, allergens or budget. JSON only.\n' + text)
    if llm_call is not None:
        raw = llm_call(prompt)
    else:
        key = _groq_key()
        if not key:
            return None
        resp = httpx.post(
            'https://api.groq.com/openai/v1/chat/completions',
            headers={'Authorization': f'Bearer {key}'},
            json={'model': SMALL_MODEL, 'temperature': 0,
                  'messages': [{'role': 'user', 'content': prompt}]},
            timeout=20)
        resp.raise_for_status()
        raw = resp.json()['choices'][0]['message']['content']
    facts = json.loads(raw[raw.index('{'):raw.rindex('}') + 1])
    return {str(k)[:40]: str(v)[:120] for k, v in facts.items()
            if str(k).casefold() not in _FORBIDDEN_FACT_KEYS}


def consolidate_if_needed(engine, user_id, turns, llm_call=None):
    """Count chats; at the threshold distill facts into semantic memory.

    Returns merged facts dict when consolidation ran, else None.
    Explicit taste/allergens are never touched — different table.
    """
    threshold = int(os.getenv('CONSOLIDATE_AFTER', '20'))
    try:
        with engine.begin() as conn:
            row = conn.execute(select(db.semantic_facts).where(
                db.semantic_facts.c.user_id == user_id)).mappings().first()
            count = (row['chat_count'] if row else 0) + 1
            facts = dict(row['facts']) if row else {}
            if count < threshold:
                values = {'facts': facts, 'chat_count': count,
                          'updated_at': time.time()}
                if row:
                    conn.execute(update(db.semantic_facts).where(
                        db.semantic_facts.c.user_id == user_id).values(**values))
                else:
                    conn.execute(insert(db.semantic_facts).values(
                        user_id=user_id, **values))
                return None
        distilled = _distill(turns, llm_call=llm_call)
        if distilled is None:
            return None
        facts.update(distilled)
        with engine.begin() as conn:
            conn.execute(update(db.semantic_facts).where(
                db.semantic_facts.c.user_id == user_id).values(
                facts=facts, chat_count=0, updated_at=time.time()))
        return facts
    except Exception:
        log.warning('Consolidation failed', exc_info=True)
        return None


def semantic_facts_for(engine, user_id):
    try:
        with engine.connect() as conn:
            row = conn.execute(select(db.semantic_facts.c.facts).where(
                db.semantic_facts.c.user_id == user_id)).first()
        return dict(row[0]) if row else {}
    except Exception:
        return {}
