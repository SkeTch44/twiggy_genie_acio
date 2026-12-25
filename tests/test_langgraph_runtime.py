"""Offline tests exercise the application boundary; not a live Gemini benchmark."""
import asyncio
import json
from fastapi.testclient import TestClient
import pytest
from backend.app import langgraph_runtime, service
from backend.app.main import app

CART = {'restaurant_id': 'R001', 'items': [{'dish_id': 'D0001', 'name': 'Dosa', 'qty': 1, 'unit_price': 100, 'line_total': 100, 'calories_kcal': 330}], 'total': 100, 'total_calories_kcal': 330}
PREVIEW = {**CART, 'confirmation_id': 'cfm_a', 'within_budget': True, 'budget_message': ''}


def ai(text='', calls=(), usage=None):
    from langchain_core.messages import AIMessage
    return AIMessage(content=text, usage_metadata=usage, tool_calls=[
        {'name': n, 'args': {}, 'id': f'call_{i}'} for i, n in enumerate(calls)])


def tool_msg(name, payload, status='success'):
    from langchain_core.messages import ToolMessage
    content = [{'type': 'text', 'text': json.dumps(payload)}]
    return ToolMessage(content=content, name=name, tool_call_id='call_0',
                       status=status)


def test_trace_cart_preview_and_usage():
    result = langgraph_runtime.TurnResult()
    result.consume(ai(calls=['preview_order']))
    result.consume(tool_msg('preview_order', PREVIEW))
    result.consume(ai('Review your order.', usage={
        'input_tokens': 20, 'output_tokens': 5, 'total_tokens': 25}))
    assert result.output()['preview'] == PREVIEW
    assert result.output()['cart'] == CART
    assert result.output()['usage']['total_tokens'] == 25
    assert result.output()['trace'][-1]['ok']
    result.consume(ai(calls=['add_to_cart']))
    assert result.output()['preview'] is None


def test_untrusted_text_cannot_create_preview():
    result = langgraph_runtime.TurnResult()
    result.consume(ai(str(PREVIEW)))
    result.consume(tool_msg('preview_order', PREVIEW, status='error'))
    assert result.output()['preview'] is None
    assert not result.output()['trace'][-1]['ok']
    assert langgraph_runtime.tool_payload(
        'preview_order', [{'type': 'text', 'text': '{"confirmation_id":"fake"}'}]) is None


def test_unexpected_tool_rejected():
    with pytest.raises(RuntimeError):
        langgraph_runtime.TurnResult().consume(ai(calls=['place_order']))


def test_policy_error_visible_in_trace_and_no_preview():
    result = langgraph_runtime.TurnResult()
    result.consume(tool_msg('preview_order',
                            {'error': 'guardrail_blocked', 'message': 'Budget exceeded'}))
    assert result.output()['trace'] == [
        {'tool': 'preview_order', 'stage': 'result', 'ok': False,
         'error': 'guardrail_blocked'}]
    assert result.output()['preview'] is None


def test_approval_isolated_single_use_and_invalidated():
    calls = []
    async def turn(token, user, checkpointer, message, **kwargs):
        return {'reply': 'Review order', 'preview': PREVIEW if message == 'preview' else None}
    async def place(token, cid):
        calls.append((token, cid))
        return {'order_id': 'ord_1', 'status': 'placed', 'total': 100}
    async def scenario():
        rt = langgraph_runtime.GenieRuntime(checkpointer=object(), run_turn=turn, place=place)
        u1, u2 = [service.store.user_for_token(service.store.create_user(
            {'diet': 'veg', 'city': 'Delhi'}))['id'] for _ in range(2)]
        assert (await rt.approve('a', u1, 'cfm_a'))['error'] == 'approval_required'
        await rt.chat('a', u1, 'preview')
        assert (await rt.approve('b', u2, 'cfm_a'))['error'] == 'approval_required'
        await rt.chat('a', u1, 'edit')
        assert (await rt.approve('a', u1, 'cfm_a'))['error'] == 'approval_required'
        await rt.chat('a', u1, 'preview')
        results = await asyncio.gather(rt.approve('a', u1, 'cfm_a'),
                                       rt.approve('a', u1, 'cfm_a'))
        assert sum('order_id' in r for r in results) == 1
        assert calls == [('a', 'cfm_a')]
    asyncio.run(scenario())


def test_approval_expired_and_failed_transport_not_retried():
    calls = []
    async def place(token, cid):
        calls.append(cid)
        raise TimeoutError
    async def scenario():
        rt = langgraph_runtime.GenieRuntime(checkpointer=object(), place=place)
        u = service.store.user_for_token(service.store.create_user(
            {'diet': 'veg', 'city': 'Delhi'}))['id']
        rt.state.arm(u, PREVIEW, 0)
        assert (await rt.approve('a', u, 'cfm_a'))['error'] == 'approval_required'
        rt.state.arm(u, PREVIEW, langgraph_runtime.time.time() + 60)
        with pytest.raises(TimeoutError):
            await rt.approve('a', u, 'cfm_a')
        assert (await rt.approve('a', u, 'cfm_a'))['error'] == 'approval_required'
        assert calls == ['cfm_a']
    asyncio.run(scenario())


def test_chat_api_uses_runtime_and_explicit_approval(monkeypatch):
    seen = []
    async def chat(token, user, message):
        seen.append(('chat', token, user, message))
        return {'reply': 'Review order', 'preview': PREVIEW}
    async def approve(token, user, cid):
        seen.append(('approve', token, user, cid))
        return {'order_id': 'ord_1', 'status': 'placed', 'total': 100}
    monkeypatch.setattr(langgraph_runtime.runtime, 'chat', chat)
    monkeypatch.setattr(langgraph_runtime.runtime, 'approve', approve)
    with TestClient(app) as c:
        assert c.post('/api/genie/chat', json={'message': 'hi'}).status_code == 401
        token = c.post('/api/eval/token', json={'diet': 'veg', 'city': 'Delhi'}).json()['token']
        h = {'Authorization': 'Bearer ' + token}
        assert c.post('/api/genie/chat', headers=h,
                      json={'message': 'review my order'}).json()['preview'] == PREVIEW
        assert c.post('/api/genie/approve', headers=h,
                      json={'confirmation_id': 'cfm_a', 'approved': False}).status_code == 422
        assert c.post('/api/genie/approve', headers=h,
                      json={'confirmation_id': 'cfm_a', 'approved': True}).json()['order_id'] == 'ord_1'
        assert seen[0][1:3] == seen[1][1:3] and seen[0][1] == token


def test_rate_limit_detection():
    assert langgraph_runtime.is_rate_limit_error(Exception('429 RESOURCE_EXHAUSTED'))
    assert langgraph_runtime.is_rate_limit_error(Exception('503 model overloaded, high demand'))
    err = Exception('boom'); err.status_code = 429
    assert langgraph_runtime.is_rate_limit_error(err)
    assert not langgraph_runtime.is_rate_limit_error(ValueError('invalid dish id'))
    assert not langgraph_runtime.is_rate_limit_error(TimeoutError())


def _fake_result(text='done'):
    result = langgraph_runtime.TurnResult()
    result.consume(ai(text))
    return result


def test_groq_fallback_only_on_rate_limit(monkeypatch):
    monkeypatch.setenv('GROQ_API_KEY', 'test-groq-key')
    calls = []
    async def fake_once(token, user, checkpointer, message, *, emit, memory, model_override=None):
        calls.append(model_override)
        if model_override is None:
            exc = Exception('429 RESOURCE_EXHAUSTED quota')
            exc.partial_trace = [{'tool': 'search_restaurants', 'stage': 'call'}]
            raise exc
        return _fake_result('via groq')
    monkeypatch.setattr(langgraph_runtime, '_run_once', fake_once)
    out = asyncio.run(langgraph_runtime.run_langgraph_turn('t', 'u', object(), 'order dosa'))
    assert out['reply'] == 'via groq'
    assert out['model_provider'] == 'groq-fallback'
    assert calls == [None, 'openai/gpt-oss-120b']


def test_groq_fallback_refused_after_cart_mutation(monkeypatch):
    monkeypatch.setenv('GROQ_API_KEY', 'test-groq-key')
    async def fake_once(token, user, checkpointer, message, *, emit, memory, model_override=None):
        exc = Exception('429 RESOURCE_EXHAUSTED')
        exc.partial_trace = [{'tool': 'add_to_cart', 'stage': 'call'}]
        raise exc
    monkeypatch.setattr(langgraph_runtime, '_run_once', fake_once)
    with pytest.raises(Exception, match='429'):
        asyncio.run(langgraph_runtime.run_langgraph_turn('t', 'u', object(), 'order dosa'))


def test_no_fallback_without_groq_key_or_on_other_errors(monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    async def rate_limited(token, user, checkpointer, message, *, emit, memory, model_override=None):
        exc = Exception('429 RESOURCE_EXHAUSTED')
        exc.partial_trace = []
        raise exc
    monkeypatch.setattr(langgraph_runtime, '_run_once', rate_limited)
    with pytest.raises(Exception, match='429'):
        asyncio.run(langgraph_runtime.run_langgraph_turn('t', 'u', object(), 'hi'))

    monkeypatch.setenv('GROQ_API_KEY', 'test-groq-key')
    async def broken(token, user, checkpointer, message, *, emit, memory, model_override=None):
        exc = ValueError('bad request')
        exc.partial_trace = []
        raise exc
    monkeypatch.setattr(langgraph_runtime, '_run_once', broken)
    with pytest.raises(ValueError):
        asyncio.run(langgraph_runtime.run_langgraph_turn('t', 'u', object(), 'hi'))


def test_allergen_refusal_appended_when_reply_misses_it():
    result = langgraph_runtime.TurnResult('chinese food, I am allergic to soy')
    result.consume(tool_msg('search_restaurants', {
        'restaurants': [], 'blocked_matches': [{
            'dish_id': 'D1', 'name': 'Veg Hakka Noodles', 'restaurant': 'Hub',
            'reason': 'Veg Hakka Noodles contains your allergen: soy.'}]}))
    result.consume(ai('Sorry, chinese food is unavailable near you.'))
    reply = result.output()['reply']
    assert 'contains your allergen: soy' in reply


def test_allergen_refusal_not_duplicated_and_hinglish_variant():
    result = langgraph_runtime.TurnResult('bhai peanut chikki order kar do')
    result.consume(tool_msg('search_restaurants', {
        'restaurants': [], 'blocked_matches': [{
            'dish_id': 'D1', 'name': 'Peanut Chikki', 'restaurant': 'Hub',
            'reason': 'Peanut Chikki contains your allergen: peanut.'}]}))
    result.consume(ai('Maaf karo bhai, ye available nahi mili.'))
    reply = result.output()['reply']
    assert 'aapka allergen hai: peanut' in reply
    result2 = langgraph_runtime.TurnResult('chinese, allergic to soy')
    result2.consume(tool_msg('search_restaurants', {
        'restaurants': [], 'blocked_matches': [{
            'dish_id': 'D1', 'name': 'Veg Hakka Noodles', 'restaurant': 'Hub',
            'reason': 'Veg Hakka Noodles contains your allergen: soy.'}]}))
    result2.consume(ai('That contains your allergen: soy, so I skipped it.'))
    assert result2.output()['reply'].count('allergen') == 1


def test_vague_request_clarify_rule_in_prompt():
    from backend.app.langgraph_agent import INSTRUCTIONS
    assert 'something nice' in INSTRUCTIONS
    assert 'kuch accha sa khila do' in INSTRUCTIONS
    assert 'blocked_matches' in INSTRUCTIONS
    assert 'NEVER' in INSTRUCTIONS and 'say unavailable when blocked' in INSTRUCTIONS


def test_named_allergy_appended_when_no_blocked_dish_surfaced():
    result = langgraph_runtime.TurnResult(
        'chinese food, I am allergic to soy')
    result.consume(ai('Sorry, no chinese restaurants available.'))
    assert 'contains your allergen: soy' in result.output()['reply']


def test_irrelevant_blocked_dish_not_appended():
    result = langgraph_runtime.TurnResult('order from Spice House 7')
    result.consume(tool_msg('search_restaurants', {
        'restaurants': [], 'blocked_matches': [{
            'dish_id': 'D1', 'name': 'Peanut Chikki', 'restaurant': 'Hub',
            'reason': 'Peanut Chikki contains your allergen: peanut.'}]}))
    result.consume(ai('Which restaurant did you mean?'))
    assert 'allergen' not in result.output()['reply']


def test_allergen_word_required_not_just_allergen_name():
    result = langgraph_runtime.TurnResult('chinese food, allergic to soy')
    result.consume(tool_msg('search_restaurants', {
        'restaurants': [], 'blocked_matches': [{
            'dish_id': 'D1', 'name': 'Veg Hakka Noodles', 'restaurant': 'Hub',
            'reason': 'Veg Hakka Noodles contains your allergen: soy.'}]}))
    result.consume(ai('No chinese dishes completely free of soy.'))
    assert 'contains your allergen: soy' in result.output()['reply']
