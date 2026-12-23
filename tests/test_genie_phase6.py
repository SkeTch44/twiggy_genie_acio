"""Persistence, feedback and SSE tests; no model call required."""
import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
import pytest
from backend.app import adk_runtime, service, db
from backend.app.genie_state import GenieState, session_url
from backend.app.main import app


def user():
    token = service.store.create_user({'diet': 'veg', 'city': 'Delhi', 'budget': 500})
    return token, service.store.user_for_token(token)['id']


def preview():
    return {'confirmation_id': 'cfm_test', 'restaurant_id': 'R001', 'total': 100, 'total_calories_kcal': 330,
            'within_budget': True, 'budget_message': '', 'items': [
                {'dish_id': 'D0001', 'name': 'Dosa', 'qty': 1, 'unit_price': 100, 'line_total': 100, 'calories_kcal': 330}]}


def test_durable_approval_two_connections_and_replay():
    _, uid = user()
    _, other = user()
    first = GenieState(service.store.engine)
    second_engine = db.make_engine(str(service.store.engine.url))
    second = GenieState(second_engine)
    try:
        first.arm(uid, preview(), time.time()+60)
        assert second.consume(other, 'cfm_test') is None
        assert second.consume(uid, 'wrong') is None
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(s.consume, uid, 'cfm_test') for s in (first, second)]
            assert sum(f.result() is not None for f in tasks) == 1
        assert first.consume(uid, 'cfm_test') is None
    finally:
        second_engine.dispose()


def test_approval_and_memory_survive_runtime_recreation():
    token, uid = user()
    _, other = user()
    seen = []
    async def turn(token, uid, sessions, message, *, emit, memory):
        seen.append(memory)
        return {'reply': 'Review order', 'preview': preview() if message == 'checkout' else None}
    async def place(token, cid):
        return {'order_id': 'ord_test', 'status': 'placed', 'total': 100}
    async def scenario():
        a = adk_runtime.GenieRuntime(sessions=object(), run_turn=turn, place=place)
        await a.chat(token, uid, 'checkout')
        b = adk_runtime.GenieRuntime(sessions=object(), run_turn=turn, place=place)
        assert (await b.approve(token, uid, 'cfm_test'))['order_id'] == 'ord_test'
        c = adk_runtime.GenieRuntime(sessions=object(), run_turn=turn, place=place)
        await c.chat(token, uid, 'my last order')
        assert seen[0] is None and seen[1]['items'][0]['dish_id'] == 'D0001'
        assert c.state.recall(other) is None
        assert (await c.approve(token, uid, 'cfm_test'))['error'] == 'approval_required'
    asyncio.run(scenario())


def test_failed_order_does_not_create_memory():
    token, uid = user()
    async def place(token, cid):
        return {'error': 'cart_changed'}
    async def scenario():
        rt = adk_runtime.GenieRuntime(sessions=object(), place=place)
        rt.state.arm(uid, preview(), time.time()+60)
        assert (await rt.approve(token, uid, 'cfm_test'))['error'] == 'cart_changed'
        assert rt.state.recall(uid) is None
        assert (await rt.approve(token, uid, 'cfm_test'))['error'] == 'approval_required'
    asyncio.run(scenario())


def test_async_session_url():
    from types import SimpleNamespace
    assert session_url(SimpleNamespace(url='sqlite:////tmp/test.db')) == 'sqlite+aiosqlite:////tmp/test.db'
    assert session_url(SimpleNamespace(url='postgresql+psycopg://u:p%40ss@localhost/db')) == 'postgresql+asyncpg://u:p%40ss@localhost/db'


def parse_frames(text):
    return [(lines[0][7:], json.loads(lines[1][6:])) for frame in text.split('\n\n')
            if (lines := frame.splitlines()) and lines[0].startswith('event: ')]


def test_authenticated_sse_event_order(monkeypatch):
    token, uid = user()
    async def chat(token_arg, uid_arg, msg, *, emit):
        assert (token_arg, uid_arg, msg) == (token, uid, 'cart')
        await emit('tool', {'tool':'view_cart','stage':'call'})
        await emit('tool', {'tool':'view_cart','stage':'result','ok':True})
        await emit('cart', {'items': [], 'total':0,'restaurant_id':None})
        return {'reply':'Empty cart', 'preview':None}
    monkeypatch.setattr(adk_runtime.runtime, 'chat', chat)
    with TestClient(app) as c:
        assert c.post('/api/genie/chat/stream',json={'message':'cart'}).status_code == 401
        response = c.post('/api/genie/chat/stream',headers={'Authorization':'Bearer '+token},json={'message':'cart'})
    assert response.headers['content-type'].startswith('text/event-stream')
    events = parse_frames(response.text)
    assert [k for k,v in events] == ['tool','tool','cart','final']
    assert events[-1][1]['reply'] == 'Empty cart'


def test_stream_failure_safe_message(monkeypatch):
    token, _ = user()
    async def chat(*args, **kwargs):
        raise RuntimeError('secret API key must not leak')
    monkeypatch.setattr(adk_runtime.runtime, 'chat', chat)
    with TestClient(app) as c:
        response = c.post('/api/genie/chat/stream',headers={'Authorization':'Bearer '+token},json={'message':'cart'})
    assert parse_frames(response.text)[-1][0] == 'error'
    assert 'secret API key' not in response.text


def test_real_adk_session_persistence(tmp_path):
    pytest.importorskip('google.adk')
    pytest.importorskip('aiosqlite')
    from google.adk.sessions import DatabaseSessionService
    async def scenario():
        url = 'sqlite+aiosqlite:///' + str(tmp_path/'sessions.db')
        a = DatabaseSessionService(db_url=url)
        await a.create_session(app_name='test', user_id='a', session_id='default', state={'favorite':'dosa'})
        b = DatabaseSessionService(db_url=url)
        session = await b.get_session(app_name='test', user_id='a', session_id='default')
        assert session.state['favorite'] == 'dosa'
        assert await b.get_session(app_name='test', user_id='b', session_id='default') is None
    asyncio.run(scenario())


def test_policy_error_visible_in_trace_and_no_preview():
    from types import SimpleNamespace as NS
    result = adk_runtime.TurnResult()
    event = NS(get_function_calls=lambda: [], get_function_responses=lambda: [NS(
        name='preview_order', response={'structuredContent': {'error':'guardrail_blocked','message':'Budget exceeded'}})],
        usage_metadata=None, is_final_response=lambda: False)
    result.consume(event)
    assert result.output()['trace'] == [{'tool':'preview_order','stage':'result','ok':False,'error':'guardrail_blocked'}]
    assert result.output()['preview'] is None
