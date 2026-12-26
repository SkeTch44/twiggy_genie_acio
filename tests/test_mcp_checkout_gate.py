"""MCP checkout gate: address + payment mandatory in code.

Transcript: order placed via Claude with no address/payment asked.
External agent forgetfulness must never place such an order.
"""
import asyncio

from backend.app import service
from backend.app.langgraph_runtime import GenieRuntime
from backend.app.mcp_contract import validate_output

ADDR = {'recipient_name': 'Rohan Kumar', 'phone': '8527520975',
        'address_line': '22/413 Aali Village, Sarita Vihar',
        'city': 'Delhi'}


def _user_with_cart():
    user = service.store.user_for_token(
        service.store.create_user({'city': 'Delhi', 'budget': 100000}))
    menu = service.search_restaurants(user, 'pav bhaji')
    dish = menu['restaurants'][0]['recommended_dishes'][0]
    service.add_to_cart(user, dish['id'])
    return user


def test_preview_flags_address_and_payment_required():
    user = _user_with_cart()
    preview = service.preview_order(user)
    assert validate_output('preview_order', preview) == preview
    assert preview['address_required'] is True
    assert preview['payment_required'] is True
    assert preview['payment_methods'] == ['cod', 'demo_qr']


def test_mcp_place_blocked_without_address_then_payment():
    user = _user_with_cart()
    preview = service.preview_order(user)
    out = service.place_order(user, preview['confirmation_id'],
                              require_checkout=True)
    assert out['error'] == 'address_required'
    assert 'Ask the user' in out['message']
    preview = service.preview_order(user, delivery_address=ADDR)
    out = service.place_order(user, preview['confirmation_id'],
                              require_checkout=True)
    assert out['error'] == 'payment_required'
    assert 'cod' in out['message']
    # Cart untouched by blocked attempts.
    assert service.view_cart(user)['items']


def test_mcp_place_with_address_and_payment_succeeds():
    user = _user_with_cart()
    preview = service.preview_order(user, delivery_address=ADDR,
                                    payment_method='cod')
    assert preview['payment_required'] is False
    order = service.place_order(user, preview['confirmation_id'],
                                require_checkout=True)
    assert validate_output('place_order', order) == order
    assert order['payment_method'] == 'cod'
    assert order['delivery_address']['city'] == 'Delhi'
    status = service.order_status(user, order['order_id'])
    assert status['payment_method'] == 'cod'


def test_payment_changed_since_preview_rejected():
    user = _user_with_cart()
    preview = service.preview_order(user, delivery_address=ADDR,
                                    payment_method='cod')
    out = service.place_order(user, preview['confirmation_id'],
                              payment_method='demo_qr',
                              require_checkout=True)
    assert out['error'] == 'payment_changed'


def test_add_address_now_chat_never_craving_template():
    user = _user_with_cart()
    preview = service.preview_order(user, delivery_address=ADDR,
                                    payment_method='cod')
    order = service.place_order(user, preview['confirmation_id'],
                                require_checkout=True)
    runtime = GenieRuntime()
    out = asyncio.run(runtime.chat(
        'tok', user['id'], 'Can u add address now ??'))
    assert 'craving' not in out['reply'].casefold()
    assert 'sorry' in out['reply'].casefold()
    assert order['order_id'] in out['reply']
    assert out['address_request']['can_attach'] is True
