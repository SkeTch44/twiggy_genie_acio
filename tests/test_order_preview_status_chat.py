"""Preview/status context: plate or last order, never craving clarify."""
import asyncio
from pathlib import Path

from backend.app import langgraph_runtime, service

PREVIEW = ['Preview the order in Genie again', 'preview order',
           'preview the order', 'order preview dikhao',
           'preview dikhao', 'show my preview']
STATUS = ['have you orderd', 'have you ordered', 'did you order',
          'order hua kya', 'order ho gaya kya', 'mera order hua']
NOT = ['order karo paneer', 'sweet under 100', 'order it']


def test_matrix():
    for m in PREVIEW:
        assert service.order_context_request(m) == 'preview', m
        assert service.classify_intent(m)['kind'] == 'order_preview', m
    for m in STATUS:
        assert service.order_context_request(m) == 'status', m
        assert service.classify_intent(m)['kind'] == 'order_status', m
    for m in NOT:
        assert service.order_context_request(m) is None, m
    html = Path('genie-web/index.html').read_text()
    assert 'have you order(e)?d' in html and 'order hua kya' in html


def test_flow_plate_then_placed_then_empty():
    token = service.store.create_user(
        {'diet': 'veg', 'allergens': [], 'city': 'Delhi',
         'budget': 2000})
    user = service.store.user_for_token(token)
    empty_token = service.store.create_user(
        {'diet': 'veg', 'allergens': [], 'city': 'Delhi',
         'budget': 2000})
    empty = service.store.user_for_token(empty_token)

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(),
            run_turn=lambda *a, **k: (_ for _ in ()).throw(
                AssertionError('deterministic, no LLM')))
        out = await runtime.chat(
            empty_token, empty['id'],
            'Preview the order in Genie again')
        assert 'nothing to preview' in out['reply'], out['reply']
        assert 'craving' not in out['reply']

        found = service.search_restaurants(user, query='aloo paratha',
                                           limit=5)
        dish = found['restaurants'][0]['recommended_dishes'][0]
        service.add_to_cart(user, dish['id'], 1)

        out = await runtime.chat(token, user['id'], 'have you orderd')
        assert 'Not ordered yet' in out['reply'], out['reply']
        assert 'craving' not in out['reply']

        out = await runtime.chat(
            token, user['id'], 'Preview the order in Genie again')
        assert out['preview'] and out['preview']['confirmation_id']
        assert 'order preview' in out['reply'], out['reply']
        assert out['suggestions'] == []

        placed = service.place_order(
            user, out['preview']['confirmation_id'])
        out = await runtime.chat(token, user['id'], 'order hua kya')
        assert placed['order_id'] in out['reply'], out['reply']
        assert 'place ho chuka' in out['reply']
        out = await runtime.chat(token, user['id'],
                                 'order preview dikhao')
        assert placed['order_id'] in out['reply'], out['reply']

    asyncio.run(scenario())
