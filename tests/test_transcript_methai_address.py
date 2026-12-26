"""Transcript 26 Dec: Hinglish methai, bare address in review, budget.

- "ujhe achi under 100 methai btaon" was treated as a named dish
  ("Achi methai btaon") and answered with Vada Pav / Pani Puri.
  methai/mithai/meetha is the sweet category; ujhe/achi/btaon are
  filler. Only dessert cards, under ₹100.
- Address typed during review ("aali village sarita viahr new delhi
  110076") was treated as a dish. Pincode + place words = address
  draft; ask only for the missing phone; show the review card.
- Review showed "Inside your ₹10,00,000 budget" — the no-cap default
  must read as no budget limit, never a fake ten-lakh budget.
"""
import asyncio
from pathlib import Path

from backend.app import address_chat, langgraph_runtime, service

PROFILE = {'name': 'Rohan Kumar', 'diet': 'nonveg', 'allergens': [],
           'city': 'Delhi', 'budget': 1000000}
HTML = (Path(__file__).resolve().parents[1]
        / 'genie-web' / 'index.html').read_text()


def _runtime():
    async def never(*args, **kwargs):
        raise AssertionError('model must not run for these turns')
    return langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=never)


def test_methai_is_sweet_category_not_named_dish():
    for message in ('ujhe achi under 100 methai btaon',
                    'mujhe achi under 100 mithai batao',
                    'achi methai dikhao'):
        assert service.dish_availability(message) is None, message
        assert service._is_sweet_query(message), message


def test_runtime_methai_under_100_only_desserts():
    token = service.store.create_user(PROFILE)
    user = service.store.user_for_token(token)

    async def scenario():
        runtime = _runtime()
        out = await runtime.chat(
            token, user['id'], 'ujhe achi under 100 methai btaon')
        assert 'not on the menu' not in out['reply']
        assert 'Vada Pav' not in out['reply']
        assert out['suggestions'], out['reply']
        for dish in out['suggestions']:
            assert dish['name'].split(' (')[0] in service.DESSERT_BASES
            assert dish['price'] <= 100

    asyncio.run(scenario())


def test_bare_address_with_pincode_is_address_not_dish():
    message = 'aali village sarita viahr new delhi 110076'
    assert address_chat.is_address_message(message)
    assert service.dish_availability(message) is None
    parsed = address_chat.parse_address(message, PROFILE)
    assert parsed['missing'] == ['phone']  # name from profile, city Delhi
    assert parsed['city'] == 'Delhi'
    assert 'aali village sarita viahr' in parsed['address_line']
    assert '110076' in parsed['address_line']


def test_house_number_locality_variants_are_addresses():
    # All three exact variants from the transcript; house-number
    # pattern NN/NNN + locality is always an address, never a dish.
    for message in ('aali village sarita viahr new delhi 110076',
                    '22/413 aali village sarita vihar',
                    '22/413 aali village sarita viha new delhi 110076 .'):
        assert address_chat.is_address_message(message), message
        assert service.dish_availability(message) is None, message
        parsed = address_chat.parse_address(message, PROFILE)
        assert parsed is not None, message
        assert parsed['missing'] == ['phone'], message
        assert 'aali village' in parsed['address_line'], message


def test_runtime_address_in_review_asks_only_phone_then_review_card():
    token = service.store.create_user(PROFILE)
    user = service.store.user_for_token(token)

    async def scenario():
        runtime = _runtime()
        out = await runtime.chat(
            token, user['id'],
            'aali village sarita viahr new delhi 110076')
        assert out['suggestions'] == []
        assert 'not on the menu' not in out['reply']
        assert out['address_review']['missing'] == ['phone']
        assert 'phone' in out['reply'].casefold()
        done = await runtime.chat(token, user['id'], '9876543210')
        review = done['address_review']
        assert review['missing'] == [] and review['confirmed'] is False
        assert review['address']['phone'] == '9876543210'
        assert '110076' in review['address']['address_line']
        assert 'Address sahi hai' in done['reply']

    asyncio.run(scenario())


def test_ui_router_and_budget_wording():
    # UI mirror of the same rules.
    assert 'methai' in HTML and 'ujhe' in HTML and 'btaon' in HTML
    assert 'viahr' in HTML and 'state.preview&&place' in HTML
    # No-cap default reads as no limit, never ₹10,00,000 in review.
    assert 'No budget limit set' in HTML
    assert 'noBudget' in HTML
