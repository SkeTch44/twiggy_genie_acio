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
    # Guardrail: once placed, address locked at ANY stage — really
    # sorry reply, save for next order only, never attach.
    user = _user_with_cart()
    preview = service.preview_order(user, delivery_address=ADDR,
                                    payment_method='cod')
    order = service.place_order(user, preview['confirmation_id'],
                                require_checkout=True)
    runtime = GenieRuntime()
    out = asyncio.run(runtime.chat(
        'tok', user['id'], 'Can u add address now ??'))
    assert 'craving' not in out['reply'].casefold()
    assert "I'm really sorry this happened to you" in out['reply']
    assert 'once an order is placed' in out['reply'].casefold()
    assert 'cannot be added or changed at any stage' in \
        out['reply'].casefold()
    assert 'next order only' in out['reply'].casefold()
    assert order['order_id'] in out['reply']
    assert out['address_request']['can_attach'] is False
    assert out['address_request']['address_locked'] is True
    assert out['address_request']['save_for_next_order'] is True


def test_placed_order_address_locked_in_code_any_stage():
    user = _user_with_cart()
    preview = service.preview_order(user, delivery_address=ADDR,
                                    payment_method='cod')
    order = service.place_order(user, preview['confirmation_id'],
                                require_checkout=True)
    other = service.store.create_address(user, {
        'recipient_name': 'Rohan Kumar', 'phone': '9876543210',
        'address_line': '9/2 Kalkaji', 'city': 'Delhi'})
    # Even immediately after placing (status placed), no attach/change.
    out = service.attach_delivery_address(
        user, order['order_id'], other['id'])
    assert out['error'] == 'address_locked'
    assert "really sorry this happened to you" in out['message']
    status = service.order_status(user, order['order_id'])
    assert 'Sarita Vihar' in status['delivery_address']['address_line']
    assert 'Kalkaji' not in status['delivery_address']['address_line']


def test_add_address_now_full_chat_saves_next_order_only():
    user = _user_with_cart()
    preview = service.preview_order(user, delivery_address=ADDR,
                                    payment_method='cod')
    order = service.place_order(user, preview['confirmation_id'],
                                require_checkout=True)

    async def scenario():
        runtime = GenieRuntime()
        await runtime.chat('tok', user['id'], 'Can u add address now ??')
        review = await runtime.chat(
            'tok', user['id'],
            'deliver to Rohan, 9/2 Kalkaji Delhi 110019, '
            'phone 9876543210')
        assert review['address_review']['confirmed'] is False
        done = await runtime.chat('tok', user['id'], 'address sahi hai')
        assert "I'm really sorry this happened to you" in done['reply']
        assert 'next order only' in done['reply'].casefold()
        assert done['address_review']['address_locked'] is True
        assert done['address_review']['saved_for_next_order'] is True
        assert done['address_review']['locked_order_id'] == \
            order['order_id']

    asyncio.run(scenario())
    # Placed order untouched; new address saved + confirmed for next.
    status = service.order_status(user, order['order_id'])
    assert 'Sarita Vihar' in status['delivery_address']['address_line']
    saved = [a for a in service.store.list_addresses(user)
             if 'Kalkaji' in (a.get('address_line') or '')]
    assert saved and saved[0]['confirmed_at']
