"""Address via chat + human-in-the-loop review.

User feedback: do not make me fill a form — I will give the address in
chat; before ordering there must be a review step where I confirm the
address. Payment/placement stays locked until that confirmation.
"""
import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import address_chat, langgraph_runtime, service
from backend.app.main import app

PROFILE = {'name': 'Rohan Kumar', 'diet': 'nonveg', 'allergens': [],
           'city': 'Delhi', 'budget': 1000}
EN = ('deliver to Rohan, 22/413 Sarita Vihar Delhi 110076, '
      'phone 9876543210')
HINGLISH = ('ye address pe bhejo: Aman, B-42 Lajpat Nagar, near metro '
            'station, Delhi, mere dost ke liye, phone 9812345678')


def _user():
    token = service.store.create_user(PROFILE)
    return token, service.store.user_for_token(token)


def _runtime():
    async def never(*args, **kwargs):  # address turns are deterministic
        raise AssertionError('model must not run for address turns')
    return langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=never)


def test_extract_english_address():
    out = address_chat.parse_address(EN, PROFILE)
    assert out['missing'] == []
    assert out['recipient_name'] == 'Rohan'
    assert out['recipient_type'] == 'self'
    assert out['phone'] == '9876543210'
    assert '22/413 Sarita Vihar' in out['address_line']
    assert '110076' in out['address_line']
    assert out['city'] == 'Delhi'


def test_extract_hinglish_for_someone_else():
    out = address_chat.parse_address(HINGLISH, PROFILE)
    assert out['missing'] == []
    assert out['recipient_name'] == 'Aman'
    assert out['recipient_type'] == 'other'
    assert out['landmark'] == 'metro station'
    assert 'B-42 Lajpat Nagar' in out['address_line']
    assert out['phone'] == '9812345678'


def test_missing_phone_asks_only_phone_then_completes():
    token, user = _user()

    async def scenario():
        runtime = _runtime()
        out = await runtime.chat(
            token, user['id'],
            'deliver to Rohan, 22/413 Sarita Vihar, Delhi')
        assert out['address_review']['missing'] == ['phone']
        assert 'phone' in out['reply'].casefold()
        assert service.store.list_addresses(user) == []
        done = await runtime.chat(token, user['id'], '9876543210')
        review = done['address_review']
        assert review['missing'] == [] and review['confirmed'] is False
        assert review['address']['phone'] == '9876543210'
        assert 'Address sahi hai' in done['reply']
        saved = service.store.list_addresses(user)
        assert len(saved) == 1 and saved[0]['confirmed_at'] is None

    asyncio.run(scenario())


def test_chat_address_saved_then_confirm_in_chat():
    token, user = _user()

    async def scenario():
        runtime = _runtime()
        out = await runtime.chat(token, user['id'], HINGLISH)
        review = out['address_review']
        assert review['confirmed'] is False
        assert review['address']['recipient_name'] == 'Aman'
        assert 'Aman' in out['reply'] and 'B-42' in out['reply']
        confirmed = await runtime.chat(token, user['id'],
                                       'address sahi hai')
        assert confirmed['address_review']['confirmed'] is True
        saved = service.store.list_addresses(user)
        assert saved[0]['confirmed_at'] is not None

    asyncio.run(scenario())


def test_confirm_gate_blocks_place_until_reviewed():
    _token, user = _user()
    parsed = address_chat.parse_address(EN, PROFILE)
    saved = service.store.create_address(
        user, {k: parsed[k] for k in
               ('recipient_type', 'recipient_name', 'phone',
                'address_line', 'landmark', 'city')})
    dish = next(d for d in service.store.dishes
                if d['name'].startswith('Pav Bhaji')
                and service.store.r_by_id[d['restaurant_id']]['city']
                == 'Delhi'
                and service.store.r_by_id[d['restaurant_id']]['is_open'])
    assert 'error' not in service.add_to_cart(user, dish['id'])
    cid = service.preview_order(user)['confirmation_id']
    refused = service.place_order(user, cid, address_id=saved['id'],
                                  require_address=True)
    assert refused['error'] == 'address_confirmation_required'
    service.store.confirm_address(user, saved['id'])
    placed = service.place_order(user, cid, address_id=saved['id'],
                                 require_address=True)
    assert placed['delivery_address']['recipient_name'] == 'Rohan'
    assert placed['delivery_address']['confirmed_at'] is not None


def test_edit_in_chat_replaces_and_needs_fresh_review():
    token, user = _user()

    async def scenario():
        runtime = _runtime()
        await runtime.chat(token, user['id'], EN)
        await runtime.chat(token, user['id'], 'address sahi hai')
        assert service.store.list_addresses(user)[0]['confirmed_at']
        edited = await runtime.chat(
            token, user['id'],
            'address change kar do: deliver to Rohan, 9/2 Kalkaji '
            'Delhi 110019, phone 9876543210')
        review = edited['address_review']
        assert review['confirmed'] is False
        assert 'Kalkaji' in review['address']['address_line']
        # The edited address is unconfirmed until reviewed again.
        current = service.store.address_for(user, review['address']['id'])
        assert current['confirmed_at'] is None
        again = await runtime.chat(token, user['id'], 'address sahi hai')
        assert again['address_review']['confirmed'] is True

    asyncio.run(scenario())


def test_llm_fallback_fills_only_missing_fields():
    class FakeReply:
        content = ('{"recipient_type": "other", "recipient_name": "Aman",'
                   ' "phone": "9812345678", "address_line": "B-42",'
                   ' "landmark": "", "city": "Delhi"}')

    class FakeModel:
        async def ainvoke(self, prompt):
            return FakeReply()

    async def scenario():
        fields = await address_chat.llm_extract(
            'bhejo usko', model_factory=FakeModel)
        base = {'recipient_type': 'self', 'recipient_name': '',
                'phone': '', 'address_line': 'B-42 Lajpat Nagar',
                'landmark': '', 'city': 'Delhi', 'missing': ['phone']}
        merged = address_chat.merge_fields(base, fields)
        assert merged['missing'] == []
        assert merged['phone'] == '9812345678'
        # Parser-found fields win over model output.
        assert merged['address_line'] == 'B-42 Lajpat Nagar'

    asyncio.run(scenario())


def test_confirm_api_and_isolation():
    token, _user_row = _user()
    other_token, _other = _user()
    headers = {'Authorization': 'Bearer ' + token}
    with TestClient(app) as client:
        created = client.post('/api/addresses', headers=headers, json={
            'recipient_type': 'self', 'recipient_name': 'Rohan',
            'phone': '9876543210', 'address_line': '22/413 Sarita Vihar',
            'landmark': '', 'city': 'Delhi'}).json()
        assert created['confirmed_at'] is None
        # Another account cannot confirm (or even see) this address.
        denied = client.post(
            f"/api/addresses/{created['id']}/confirm",
            headers={'Authorization': 'Bearer ' + other_token})
        assert denied.status_code == 404
        confirmed = client.post(
            f"/api/addresses/{created['id']}/confirm", headers=headers)
        assert confirmed.status_code == 200
        assert confirmed.json()['confirmed_at'] is not None


def test_ui_chat_first_address_and_confirm_tick():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'Add Address' in html
    assert 'type it in chat' not in html.lower()
    assert 'type the address in chat' not in html.lower()
    assert 'type your delivery address in chat' not in html.lower()
    assert 'Address sahi hai' in html
    assert 'renderAddressReview' in html
    assert 'isAddressText' in html
    # The form no longer auto-opens as the primary burden.
    assert 'if(!state.addresses.length)form.hidden=false' not in html


RAW_QUERY = ('i am live in the 22/413 Aali village sarita vihar i want '
             'you to order me something like chole bhature .under 300, '
             'Delhi · 8527520975')


def test_order_request_stripped_from_address():
    # The order sentence must never become the delivery address.
    out = address_chat.parse_address(
        RAW_QUERY, {'name': 'rohan', 'city': 'Delhi'})
    assert out['missing'] == []
    assert out['phone'] == '8527520975'
    assert out['city'] == 'Delhi'
    assert 'chole' not in out['address_line'].lower()
    assert 'order' not in out['address_line'].lower()
    assert 'live' not in out['address_line'].lower()


def test_raw_saved_address_cleaned_to_standard_structure():
    # Old rows hold the raw query; display is structured, not the query.
    cleaned = address_chat.clean_address({
        'recipient_name': 'rohan', 'address_line': RAW_QUERY,
        'landmark': '', 'city': 'Delhi', 'phone': '8527520975'})
    assert cleaned['recipient_name'] == 'Rohan'
    assert cleaned['address_line'] == '22/413 Aali Village, Sarita Vihar'
    assert cleaned['city'] == 'Delhi'
    assert cleaned['phone'] == '8527520975'


def test_create_address_stores_structured_not_raw():
    _token, user = _user()
    saved = service.store.create_address(user, {
        'recipient_type': 'self', 'recipient_name': 'rohan',
        'phone': '8527520975', 'address_line': RAW_QUERY,
        'landmark': '', 'city': 'Delhi'})
    assert saved['recipient_name'] == 'Rohan'
    assert saved['address_line'] == '22/413 Aali Village, Sarita Vihar'
    listed = service.store.list_addresses(user)
    assert listed[0]['address_line'] == '22/413 Aali Village, Sarita Vihar'
    # Pincode/landmark become their own structured fields when present.
    with_pin = address_chat.clean_address({
        'recipient_name': 'Rohan',
        'address_line': '22/413 Sarita Vihar Delhi 110076',
        'landmark': 'tailors', 'city': 'Delhi', 'phone': '9876543210'})
    assert with_pin['pincode'] == '110076'
    assert '110076' not in with_pin['address_line']
    assert with_pin['landmark'] == 'tailors'


def test_ui_structured_address_block():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'function addressBlock(a)' in html
    assert '<b>Name:</b>' in html and '<b>Address:</b>' in html
    assert '<b>City:</b>' in html and '<b>Phone:</b>' in html
    assert 'Deliver to ${esc(address.recipient_name)}' not in html
