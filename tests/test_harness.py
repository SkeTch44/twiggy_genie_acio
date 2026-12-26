import os
os.environ.setdefault('DATABASE_URL', 'sqlite://')
from backend.app import db, harness
from backend.app.service import store

def _user():
    token=store.create_user({'diet':'veg','allergens':['peanut'],'city':'Delhi','budget':500})
    return store.user_for_token(token)

def test_trace_recorded_no_pii():
    u=_user()
    harness.record_trace(store.engine,u['id'],{'intent_source':'llm','model_provider':'groq','latency_ms':42,'usage':{'total_tokens':99},'trace':[{'tool':'search_restaurants'}],'blocked_matches':[{'name':'x'}],'reply':'secret address text'})
    s=harness.trace_summary(store.engine)
    assert s['runs']>=1 and s['guardrail'].get('blocked',0)>=1 and s['intent_source'].get('llm',0)>=1
    with store.engine.connect() as c:
        row=c.execute(db.run_traces.select()).mappings().all()[-1]
    assert row['tokens']==99 and row['tools']==['search_restaurants']
    assert 'secret' not in str(dict(row))

def test_consolidation_gate_and_threshold(monkeypatch):
    monkeypatch.setenv('CONSOLIDATE_AFTER','2')
    u=_user(); turns=[{'role':'user','text':'spicy khana hai'}]
    assert harness.consolidate_if_needed(store.engine,u['id'],turns,llm_call=lambda p:'{"likes":"spicy","diet":"nonveg","allergens":"none"}') is None
    facts=harness.consolidate_if_needed(store.engine,u['id'],turns,llm_call=lambda p:'{"likes":"spicy","diet":"nonveg","allergens":"none"}')
    assert facts=={'likes':'spicy'}  # diet/allergen keys dropped by gate
    assert harness.semantic_facts_for(store.engine,u['id'])=={'likes':'spicy'}
    # explicit taste untouched: still veg+peanut in users.profile
    with store.engine.connect() as c:
        prof=c.execute(db.users.select().where(db.users.c.id==u['id'])).mappings().first()['profile']
    assert prof.get('diet')=='veg' or 'peanut' in str(prof)

def test_consolidation_no_key_safe(monkeypatch):
    monkeypatch.setenv('CONSOLIDATE_AFTER','1')
    monkeypatch.delenv('GROQ_WHISPER_API_KEY',raising=False)
    monkeypatch.delenv('GROQ_API_KEY',raising=False)
    u=_user()
    assert harness.consolidate_if_needed(store.engine,u['id'],[{'role':'user','text':'hi'}]) is None

def test_langsmith_no_key_fallback():
    env={}
    assert harness.configure_langsmith(env) is False
    assert env['LANGSMITH_TRACING']=='false'
    assert harness.langsmith_configured(env) is False

def test_langsmith_with_key_enables():
    env={'LANGSMITH_API_KEY':'lsv2_tr_test'}
    assert harness.configure_langsmith(env) is True
    assert env['LANGSMITH_TRACING']=='true'
    assert env['LANGSMITH_PROJECT']=='twiggy-genie'
    assert env['LANGCHAIN_TRACING_V2']=='true'

def test_langsmith_explicit_off_respected():
    env={'LANGSMITH_API_KEY':'k','LANGSMITH_TRACING':'false'}
    assert harness.configure_langsmith(env) is False

def test_health_langsmith_flag(monkeypatch):
    monkeypatch.delenv('LANGSMITH_API_KEY',raising=False)
    from fastapi.testclient import TestClient
    from backend.app.main import app
    with TestClient(app) as c:
        h=c.get('/health').json()
    assert h['langsmith_configured'] is False and h['ok'] is True
