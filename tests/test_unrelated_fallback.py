"""Unrelated queries get a topic-aware scope reply, never the same
craving clarify template every time (Ayush transcript, 27 Dec 2026).
"""
import asyncio

from backend.app import langgraph_runtime, service


def _user():
    profile = dict(diet='veg', allergens=[], city='Delhi', budget=500)
    token = service.store.create_user(profile)
    return token, service.store.user_for_token(token)


def test_screenshot_queries_route_and_reply_by_topic():
    cases = {
        'Hi, whats the weather today?': ('weather', 'weather'),
        'whats the server name you are running on?':
            ('system', 'technical details'),
        'I want to crave about you': ('personal', 'only for food'),
        'who is the prime minister of india?':
            ('unrelated', 'outside my job'),
        'write python code for me': ('unrelated', 'outside my job'),
        'which cities do you serve': ('cities', 'Delhi'),
    }
    replies = set()
    for message, (kind, fragment) in cases.items():
        route = service.classify_intent(message)
        assert route['intent'] == 'general', (message, route)
        assert route['kind'] == kind, (message, route)
        reply = service.unrelated_reply(message)
        assert fragment in reply, (message, reply)
        assert 'what are you craving' not in reply
        replies.add(reply)
    # Topic-aware: not one template for everything.
    assert len(replies) >= 5


def test_food_and_order_queries_unaffected():
    assert service.classify_intent('methai')['intent'] == 'food'
    assert service.classify_intent(
        'pav bhaji under 200')['intent'] == 'food'
    assert service.classify_intent(
        'what is my order status')['intent'] == 'order'
    assert service.classify_intent(
        'how does this work')['kind'] == 'how_it_works'


def test_runtime_unrelated_zero_cards_no_llm_and_clarify_rotates():
    token, user = _user()
    calls = []

    async def model_turn(*args, **kwargs):
        calls.append(args)
        return {'reply': 'Paris.', 'suggestions': [{'name': 'X'}],
                'preview': {'total': 1}}

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        seen = []
        for message in ('Hi, whats the weather today?',
                        'whats the server name you are running on?',
                        'I want to crave about you'):
            out = await runtime.chat(token, user['id'], message)
            assert out['suggestions'] == [], message
            assert out['preview'] is None, message
            seen.append(out['reply'])
        assert len(set(seen)) == 3, seen
        clarifies = []
        for message in ('zorblax flibber', 'asdfgh', 'qwerty zxcv'):
            out = await runtime.chat(token, user['id'], message)
            assert out['suggestions'] == [], message
            clarifies.append(out['reply'])
        assert len(set(clarifies)) == 3, clarifies
        assert calls == []

    asyncio.run(scenario())
