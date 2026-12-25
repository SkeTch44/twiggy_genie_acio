"""Specific-dish availability: transcript 25 Dec.

Sweet worked (4 cards), then "does i have panner pista sweet" repeated
the same sweet gallery with no answer. Paneer pista is not in the
46-dish catalog: the reply must say so and label closest sweets.
"""
import asyncio
from pathlib import Path

from backend.app import langgraph_runtime, service


def test_parser_specific_dishes():
    pista = service.dish_availability('does i have panner pista sweet')
    assert pista['available'] is False
    assert pista['requested'] == 'Paneer pista sweet'
    assert pista['closest_query'] == 'sweet'
    assert pista['preferred'][0] == 'Rasmalai'
    assert pista['descriptions']['Rasmalai'] == 'milky, nutty'

    pizza = service.dish_availability('i want pizza')
    assert pizza['available'] is False
    assert pizza['requested'] == 'Pizza'

    paneer = service.dish_availability(
        'do you have paneer butter masala')
    assert paneer['available'] is True
    assert paneer['canonical'] == 'Paneer Butter Masala'

    # Generic/category and non-dish turns keep their existing flows.
    for message in ('i want to eat sweet', 'something tasty under 300',
                    'high protein', 'compare these', 'hello',
                    'what is my current location',
                    'merko order id dijiye', 'order paneer butter masala'):
        assert service.dish_availability(message) is None, message


def test_runtime_transcript_sequence():
    token = service.store.create_user({'name': 'Fresh', 'city': 'Delhi'})
    user = service.store.user_for_token(token)
    calls = []

    async def model_turn(*args, **kwargs):
        calls.append(args)
        return {'reply': 'model should not run', 'suggestions': []}

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)

        sweet = await runtime.chat(token, user['id'],
                                   'i want to eat sweet')
        assert sweet['suggestions']
        assert all(s['name'].split(' (')[0] in service.DESSERT_BASES
                   for s in sweet['suggestions'])

        pista = await runtime.chat(token, user['id'],
                                   'does i have panner pista sweet')
        assert 'Paneer pista sweet is not on the menu here' in \
            pista['reply']
        assert 'Rasmalai' in pista['reply']
        assert 'milky, nutty' in pista['reply']
        assert 'closest options, not Paneer pista sweet' in \
            pista['reply']
        assert 'Found' not in pista['reply']
        assert pista['suggestions']
        assert pista['suggestions'][0]['name'].split(' (')[0] == \
            'Rasmalai'
        assert all(s['name'].split(' (')[0] in service.DESSERT_BASES
                   for s in pista['suggestions'])

        pizza = await runtime.chat(token, user['id'], 'i want pizza')
        assert 'Pizza is not on the menu here' in pizza['reply']
        assert 'closest' in pizza['reply'].casefold()
        assert pizza['suggestions']
        assert all('pizza' not in s['name'].casefold()
                   for s in pizza['suggestions'])

        paneer = await runtime.chat(
            token, user['id'], 'do you have paneer butter masala')
        assert 'Yes — Paneer Butter Masala is available' in \
            paneer['reply']
        assert paneer['suggestions']
        assert all(s['name'].split(' (')[0] ==
                   'Paneer Butter Masala'
                   for s in paneer['suggestions'])

        assert calls == []  # all deterministic, model never ran

    asyncio.run(scenario())


def test_ui_specific_dish_handlers_present():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'function specificAsk' in html
    assert 'is not on the menu here' in html
    assert 'closest sweets' in html
    assert 'Yes — ${ask.specific.canonical} is available' in html
