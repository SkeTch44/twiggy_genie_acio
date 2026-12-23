"""Offline tests exercise the application boundary; not a live Gemini benchmark."""
import asyncio
from types import SimpleNamespace as NS
from fastapi.testclient import TestClient
import pytest
from backend.app import adk_runtime, service
from backend.app.main import app

CART = {'restaurant_id': 'R001', 'items': [{'dish_id': 'D0001', 'name': 'Dosa', 'qty': 1, 'unit_price': 100, 'line_total': 100, 'calories_kcal': 330}], 'total': 100, 'total_calories_kcal': 330, 'total_calories_kcal': 330}
PREVIEW = {**CART, 'confirmation_id': 'cfm_a', 'within_budget': True, 'budget_message': ''}


def event(calls=(), responses=(), text=None, usage=None):
    return NS(get_function_calls=lambda: [NS(name=n) for n in calls],
              get_function_responses=lambda: [NS(name=n, response=r) for n,r in responses],
              is_final_response=lambda: text is not None,
              content=NS(parts=[NS(text=text, thought=False)]) if text else None,
              usage_metadata=usage, partial=False)


def test_event_trace_and_usage():
    result = adk_runtime.TurnResult()
    result.consume(event(calls=['preview_order']))
    result.consume(event(responses=[('preview_order', {'structuredContent': PREVIEW})]))
    result.consume(event(text='Review your order.', usage=NS(prompt_token_count=20, candidates_token_count=5,total_token_count=25)))
    assert result.output()['preview'] == PREVIEW
    assert result.output()['cart'] == CART
    assert result.output()['usage']['total_tokens'] == 25
    assert result.output()['trace'][-1]['ok']
    result.consume(event(calls=['add_to_cart']))
    assert result.output()['preview'] is None


def test_untrusted_text_cannot_create_preview():
    result = adk_runtime.TurnResult()
    result.consume(event(text=str(PREVIEW)))
    result.consume(event(responses=[('preview_order', {'structuredContent': PREVIEW, 'isError': True})]))
    assert result.output()['preview'] is None
    assert not result.output()['trace'][-1]['ok']
    assert adk_runtime.tool_payload('preview_order', {'structuredContent': {'confirmation_id': 'fake'}}) is None


def test_unexpected_tool_rejected():
    with pytest.raises(RuntimeError):
        adk_runtime.TurnResult().consume(event(calls=['place_order']))


def test_approval_isolated_single_use_and_invalidated():
    calls = []
    async def turn(token, user, sessions, message, **kwargs):
        return {'reply': 'Review order', 'preview': PREVIEW if message == 'preview' else None}
    async def place(token, cid):
        calls.append((token, cid))
        return {'order_id': 'ord_1', 'status': 'placed', 'total': 100}
    async def scenario():
        rt = adk_runtime.GenieRuntime(sessions=object(), run_turn=turn, place=place)
        u1,u2 = [service.store.user_for_token(service.store.create_user({'diet':'veg','city':'Delhi'}))['id'] for _ in range(2)]
        assert (await rt.approve('a', u1, 'cfm_a'))['error'] == 'approval_required'
        await rt.chat('a', u1, 'preview')
        assert (await rt.approve('b', u2, 'cfm_a'))['error'] == 'approval_required'
        await rt.chat('a', u1, 'edit')
        assert (await rt.approve('a', u1, 'cfm_a'))['error'] == 'approval_required'
        await rt.chat('a', u1, 'preview')
        results = await asyncio.gather(rt.approve('a',u1,'cfm_a'), rt.approve('a',u1,'cfm_a'))
        assert sum('order_id' in r for r in results) == 1
        assert calls == [('a','cfm_a')]
    asyncio.run(scenario())


def test_approval_expired_and_failed_transport_not_retried():
    calls = []
    async def place(token, cid):
        calls.append(cid)
        raise TimeoutError
    async def scenario():
        rt = adk_runtime.GenieRuntime(sessions=object(), place=place)
        u = service.store.user_for_token(service.store.create_user({'diet':'veg','city':'Delhi'}))['id']
        rt.state.arm(u, PREVIEW, 0)
        assert (await rt.approve('a',u,'cfm_a'))['error'] == 'approval_required'
        rt.state.arm(u, PREVIEW, adk_runtime.time.time()+60)
        with pytest.raises(TimeoutError):
            await rt.approve('a',u,'cfm_a')
        assert (await rt.approve('a',u,'cfm_a'))['error'] == 'approval_required'
        assert calls == ['cfm_a']
    asyncio.run(scenario())


def test_chat_api_uses_runtime_and_explicit_approval(monkeypatch):
    seen=[]
    async def chat(token,user,message):
        seen.append(('chat',token,user,message))
        return {'reply':'Review order','preview':PREVIEW}
    async def approve(token,user,cid):
        seen.append(('approve',token,user,cid))
        return {'order_id':'ord_1','status':'placed','total':100}
    monkeypatch.setattr(adk_runtime.runtime,'chat',chat)
    monkeypatch.setattr(adk_runtime.runtime,'approve',approve)
    with TestClient(app) as c:
        assert c.post('/api/genie/chat',json={'message':'hi'}).status_code == 401
        token=c.post('/api/eval/token',json={'diet':'veg','city':'Delhi'}).json()['token']
        h={'Authorization':'Bearer '+token}
        assert c.post('/api/genie/chat',headers=h,json={'message':'checkout'}).json()['preview']==PREVIEW
        assert c.post('/api/genie/approve',headers=h,json={'confirmation_id':'cfm_a','approved':False}).status_code==422
        assert c.post('/api/genie/approve',headers=h,json={'confirmation_id':'cfm_a','approved':True}).json()['order_id']=='ord_1'
        assert seen[0][1:3]==seen[1][1:3] and seen[0][1]==token


def test_rate_limit_detection():
    assert adk_runtime.is_rate_limit_error(Exception('429 RESOURCE_EXHAUSTED'))
    assert adk_runtime.is_rate_limit_error(Exception('503 model overloaded, high demand'))
    err = Exception('boom'); err.status_code = 429
    assert adk_runtime.is_rate_limit_error(err)
    assert not adk_runtime.is_rate_limit_error(ValueError('invalid dish id'))
    assert not adk_runtime.is_rate_limit_error(TimeoutError())


def _fake_result(text='done'):
    result = adk_runtime.TurnResult()
    result.consume(event(text=text))
    return result


def test_groq_fallback_only_on_rate_limit(monkeypatch):
    monkeypatch.setenv('GROQ_API_KEY', 'test-groq-key')
    calls = []
    async def fake_once(token, user, sessions, message, *, emit, memory, model_override=None):
        calls.append(model_override)
        if model_override is None:
            exc = Exception('429 RESOURCE_EXHAUSTED quota')
            exc.partial_trace = [{'tool': 'search_restaurants', 'stage': 'call'}]
            raise exc
        return _fake_result('via groq')
    monkeypatch.setattr(adk_runtime, '_run_once', fake_once)
    out = asyncio.run(adk_runtime.run_adk_turn('t', 'u', object(), 'order dosa'))
    assert out['reply'] == 'via groq'
    assert out['model_provider'] == 'groq-fallback'
    assert calls == [None, 'groq/openai/gpt-oss-120b']


def test_groq_fallback_refused_after_cart_mutation(monkeypatch):
    monkeypatch.setenv('GROQ_API_KEY', 'test-groq-key')
    async def fake_once(token, user, sessions, message, *, emit, memory, model_override=None):
        exc = Exception('429 RESOURCE_EXHAUSTED')
        exc.partial_trace = [{'tool': 'add_to_cart', 'stage': 'call'}]
        raise exc
    monkeypatch.setattr(adk_runtime, '_run_once', fake_once)
    with pytest.raises(Exception, match='429'):
        asyncio.run(adk_runtime.run_adk_turn('t', 'u', object(), 'order dosa'))


def test_no_fallback_without_groq_key_or_on_other_errors(monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    async def rate_limited(token, user, sessions, message, *, emit, memory, model_override=None):
        exc = Exception('429 RESOURCE_EXHAUSTED')
        exc.partial_trace = []
        raise exc
    monkeypatch.setattr(adk_runtime, '_run_once', rate_limited)
    with pytest.raises(Exception, match='429'):
        asyncio.run(adk_runtime.run_adk_turn('t', 'u', object(), 'hi'))

    monkeypatch.setenv('GROQ_API_KEY', 'test-groq-key')
    async def broken(token, user, sessions, message, *, emit, memory, model_override=None):
        exc = ValueError('bad request')
        exc.partial_trace = []
        raise exc
    monkeypatch.setattr(adk_runtime, '_run_once', broken)
    with pytest.raises(ValueError):
        asyncio.run(adk_runtime.run_adk_turn('t', 'u', object(), 'hi'))
