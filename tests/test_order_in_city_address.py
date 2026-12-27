"""Order-in-city intent must never hijack into address capture.

Rohan transcript, 27 Dec 2026: after a clarify, "i want to irder in
delhi" (typo) was read as a street address ("i want to irder in",
Delhi), Genie asked for a phone number, and the garbage sentence
reached the "Address sahi hai" review gate. A bare city name was
counting as locality signal, and the extracted line was never
validated as address-shaped. Fake name/phone only in these tests.
"""
import asyncio

from backend.app import address_chat, service
from tests.test_negative_correction import _runtime

PROFILE = {'name': 'Test User', 'city': 'Delhi'}


def test_order_in_city_variants_route_as_city_intent():
    cases = {
        'i want to irder in delhi': 'Delhi',
        'i want to order in delhi': 'Delhi',
        'i want to oreder in Mumbai': 'Mumbai',
        'i want to ordr in bangalore': 'Bengaluru',
        'order in Pune': 'Pune',
        'delhi me order karna hai': 'Delhi',
        'mujhe pune me order karna hai': 'Pune',
        'mujhe khana order karna hai delhi me': 'Delhi',
    }
    for message, city in cases.items():
        assert service.order_in_city(message) == city, message
        route = service.classify_intent(message)
        assert route['kind'] == 'order_in_city', (message, route)
        assert route['city'] == city, message
        assert not address_chat.is_address_message(message), message
        assert address_chat.parse_address(message, PROFILE) is None
    # A dish in the message keeps its food route.
    assert service.order_in_city(
        'i want to order paneer in delhi') is None


def test_intent_sentence_is_not_an_address_line():
    assert not address_chat.address_like('i want to irder in')
    assert not address_chat.address_like('I Want To Irder In')
    assert address_chat.is_intent_sentence('i want to irder in')
    assert address_chat.address_like('22/413 Sarita Vihar')
    assert address_chat.address_like('B-42 Lajpat Nagar')
    # A phone number cannot complete a garbage draft into review.
    draft = {'recipient_type': 'self', 'recipient_name': 'Test User',
             'phone': '', 'address_line': 'i want to irder in',
             'landmark': '', 'city': 'Delhi', 'missing': ['phone']}
    merged = address_chat.parse_address('9876543210', PROFILE, draft)
    assert 'address_line' in merged['missing'], merged


def test_screenshot_flow_no_phone_ask_no_saved_address():
    async def scenario():
        runtime, token, user, calls = _runtime('Delhi')
        out = await runtime.chat(token, user['id'], 'zorblax flibber')
        # Clarify variant rotates; any clarify sets up the flow.
        assert ('craving' in out['reply']
                or 'Sweet, spicy' in out['reply']
                or 'dish' in out['reply']), out
        out = await runtime.chat(
            token, user['id'], 'i want to irder in delhi')
        assert 'ordering in Delhi' in out['reply'], out
        assert 'phone' not in out['reply'].casefold(), out
        assert 'Noted' not in out['reply'], out
        # Phone alone afterwards must not resurrect a garbage address.
        out = await runtime.chat(token, user['id'], '9876543210')
        assert 'Address sahi hai' not in out['reply'], out
        assert 'Irder' not in out['reply'], out
        assert service.store.list_addresses(user) == []
        # City intent then a real ask still works in that city.
        out = await runtime.chat(
            token, user['id'], 'delhi me order karna hai')
        assert 'Delhi me order' in out['reply'], out
        out = await runtime.chat(token, user['id'], 'methai')
        assert out['suggestions'], out
        assert calls == []

    asyncio.run(scenario())


def test_real_addresses_still_work():
    parsed = address_chat.parse_address(
        '22/413 Sarita Vihar, Delhi', PROFILE)
    assert parsed['address_line'] == '22/413 Sarita Vihar', parsed
    assert parsed['city'] == 'Delhi'
    assert parsed['missing'] == ['phone']

    parsed = address_chat.parse_address(
        'Test User, B-42 Lajpat Nagar, Delhi 110024, '
        'phone 9876543210', PROFILE)
    assert parsed['missing'] == [], parsed
    assert 'Lajpat Nagar' in parsed['address_line'], parsed
    assert parsed['phone'] == '9876543210'

    parsed = address_chat.parse_address(
        'aali village sarita vihar new delhi 110076', PROFILE)
    assert parsed is not None and 'address_line' not in \
        parsed['missing'], parsed

    async def scenario():
        runtime, token, user, calls = _runtime('Delhi')
        out = await runtime.chat(
            token, user['id'],
            'mera address hai 22/413 Sarita Vihar Delhi, '
            'phone 9876543210')
        assert 'Address sahi hai' in out['reply'], out
        assert '22/413 Sarita Vihar' in out['reply'], out
        assert calls == []

    asyncio.run(scenario())
