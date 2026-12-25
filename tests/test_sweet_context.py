"""Sweet/context regression: transcript 25 Dec.

Profile Delhi, veg, no peanut, no dairy: every dessert is blocked.
The reply must explain why, follow-ups must not resurrect stale dishes
or order status, and current-location answers stay plain.
"""
import asyncio
from pathlib import Path

from backend.app import langgraph_runtime, service
from backend.app.mcp_contract import validate_output

PROFILE = dict(diet='veg', allergens=['peanut', 'dairy'], city='Delhi',
               budget=1000)


def _user():
    token = service.store.create_user(PROFILE)
    return token, service.store.user_for_token(token)


def test_all_five_sweets_blocked_with_reasons():
    _token, user = _user()
    result = service.search_restaurants(user, query='sweet', limit=30)
    assert validate_output('search_restaurants', result) == result
    assert result['restaurants'] == []
    blocked = {m['name']: m['reason'] for m in result['blocked_matches']}
    assert set(blocked) == {'Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
                            'Fruit Custard', 'Peanut Chikki'}
    assert 'dairy' in blocked['Gulab Jamun']
    assert 'dairy' in blocked['Rasmalai']
    assert 'dairy' in blocked['Chocolate Brownie']
    assert 'egg' in blocked['Chocolate Brownie']
    assert 'dairy' in blocked['Fruit Custard']
    assert 'peanut' in blocked['Peanut Chikki']


def test_exact_transcript_sequence_never_resurrects_stale_context():
    token, user = _user()
    calls = []

    async def stale_turn(*args, **kwargs):
        calls.append(args)
        return {'reply': 'Schezwan Fried Rice is available at Royal Point 3',
                'suggestions': [{'name': 'Schezwan Fried Rice'}]}

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=stale_turn)
        # Simulate the earlier Schezwan search/order context.
        runtime.session_state[user['id']] = {
            'recent_turns': [], 'language': 'english',
            'last_search': {'query': 'tasty', 'suggestions': [
                {'name': 'Schezwan Fried Rice',
                 'restaurant_name': 'Royal Point 3', 'city': 'Delhi'}]},
            'cart': None, 'last_category': 'tasty', 'blocked_sweets': []}

        sweet = await runtime.chat(token, user['id'],
                                   'i want eat somthing sweet')
        assert sweet['suggestions'] == []
        for dish in ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
                     'Fruit Custard', 'Peanut Chikki'):
            assert dish in sweet['reply']
        assert 'dairy' in sweet['reply'] and 'peanut' in sweet['reply']
        assert 'Schezwan' not in sweet['reply']
        assert 'update your taste profile' in sweet['reply']

        why = await runtime.chat(token, user['id'], 'why')
        assert 'Gulab Jamun' in why['reply']
        assert 'delivered' not in why['reply']
        assert 'order' not in why['reply'].casefold().split('profile')[0]

        where = await runtime.chat(token, user['id'],
                                   'where is it available')
        assert 'No sweet is safely available' in where['reply']
        assert 'Schezwan' not in where['reply']
        assert where['suggestions'] == []

        location = await runtime.chat(
            token, user['id'], 'what is my current location.',
            location=(28.5355, 77.3910))
        assert 'browser' in location['reply']
        assert 'Delhi' in location['reply']
        assert 'km' not in location['reply']
        assert 'minutes' not in location['reply']

        again = await runtime.chat(token, user['id'],
                                   'i want eat somyting sweet .')
        assert 'Schezwan' not in again['reply']
        assert again['suggestions'] == []
        # Every turn above was deterministic; the stale model never ran.
        assert calls == []

    asyncio.run(scenario())


def test_empty_search_clears_previous_suggestions():
    import json
    from langchain_core.messages import ToolMessage

    def tool(payload):
        return ToolMessage(
            content=[{'type': 'text', 'text': json.dumps(payload)}],
            name='search_restaurants', tool_call_id='c1')

    result = langgraph_runtime.TurnResult('sweet')
    result.suggestions = [{'name': 'Schezwan Fried Rice',
                           'restaurant_name': 'Royal Point 3'}]
    result.consume(tool({'restaurants': [], 'blocked_matches': []}))
    assert result.output()['suggestions'] == []


def test_ui_sweet_context_handlers_present():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'blockedSweetText' in html
    assert 'answerContextQuestion' in html
    assert 'state.blockedSweets=search.blocked_matches' in html
    assert 'No sweet that is safe for you is available' not in html
    assert 'Optional taste' in html
    assert 'authDiet' not in html and 'tasteFields' not in html


def test_fresh_signup_unrestricted_sweet_works():
    from fastapi.testclient import TestClient
    from backend.app.main import app
    import uuid
    with TestClient(app) as client:
        email = f"fresh{uuid.uuid4().hex[:8]}@example.com"
        out = client.post('/api/auth/signup', json={
            'email': email, 'password': 'password1234',
            'profile': {'name': 'Fresh'}})
        assert out.status_code == 201, out.text
        headers = {'Authorization': 'Bearer ' + out.json()['token']}
        profile = client.get('/api/profile', headers=headers).json()
        assert profile['diet'] == 'nonveg'
        assert profile['allergens'] == []
        result = client.get('/api/restaurants', headers=headers,
                            params={'query': 'sweet', 'limit': 30}).json()
        names = [d['name'].split(' (')[0] for r in result['restaurants']
                 for d in r['recommended_dishes']]
        assert names and all(n in {
            'Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
            'Fruit Custard', 'Peanut Chikki'} for n in names)


def test_per_order_no_dairy_blocks_then_clears():
    token = service.store.create_user({'name': 'Fresh'})
    user = service.store.user_for_token(token)
    assert user['allergens'] == []
    parsed = service.parse_order_restrictions(
        'no dairy for this order, something sweet', {})
    assert parsed == {'allergens': ['dairy']}
    service.store.set_order_restrictions(user, parsed)
    effective = service.store.user_for_token(token)
    result = service.search_restaurants(effective, query='sweet', limit=30)
    names = [d['name'] for r in result['restaurants']
             for d in r['recommended_dishes']]
    assert names and all('Peanut Chikki' in n for n in names)
    blocked = {m['name'] for m in result['blocked_matches']}
    assert {'Gulab Jamun', 'Rasmalai', 'Fruit Custard'} <= blocked
    # Ordering for someone else replaces taste for that order only.
    parsed = service.parse_order_restrictions(
        'ordering for someone else, veg', parsed)
    assert parsed == {'diet': 'veg', 'allergens': []}
    service.store.set_order_restrictions(user, {})
    assert service.store.user_for_token(token)['allergens'] == []


def test_chat_history_delete_isolated_and_first_query_title():
    from fastapi.testclient import TestClient
    from backend.app.main import app
    token, user = _user()
    other_token, _other = _user()
    headers = {'Authorization': 'Bearer ' + token}
    with TestClient(app) as client:
        saved = client.put('/api/chats/chat-test1', headers=headers, json={
            'title': 'i want sweet',
            'messages': [{'role': 'user', 'text': 'i want sweet'}]})
        assert saved.status_code == 200
        chats = client.get('/api/chats', headers=headers).json()['chats']
        # History saved as the query asked, not a date heading.
        assert chats[0]['title'] == 'i want sweet'
        other = client.get('/api/chats', headers={
            'Authorization': 'Bearer ' + other_token}).json()['chats']
        assert all(c['id'] != 'chat-test1' for c in other)
        deleted = client.delete('/api/chats/chat-test1', headers=headers)
        assert deleted.json()['deleted'] is True
        assert client.get('/api/chats', headers=headers).json()['chats'] == []
