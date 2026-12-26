"""MCP address flow inside the exact 7 tools (Claude pav bhaji case)."""
from backend.app import service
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


def test_preview_without_address_lists_saved_and_flags_required():
    user = _user_with_cart()
    preview = service.preview_order(user)
    assert validate_output('preview_order', preview) == preview
    assert preview['address_required'] is True
    assert preview['delivery_address'] is None
    assert preview['saved_addresses'] == []
    # Address given only at place time: must preview again first.
    out = service.place_order(user, preview['confirmation_id'],
                              delivery_address=ADDR)
    assert out['error'] == 'address_changed'


def test_new_address_at_preview_bound_into_confirmation_and_order():
    user = _user_with_cart()
    preview = service.preview_order(user, delivery_address=ADDR)
    assert validate_output('preview_order', preview) == preview
    assert preview['address_required'] is False
    assert preview['delivery_address']['city'] == 'Delhi'
    assert preview['saved_addresses'][0]['id'] == \
        preview['delivery_address']['id']
    order = service.place_order(user, preview['confirmation_id'])
    assert validate_output('place_order', order) == order
    assert order['delivery_address']['phone'] == ADDR['phone']
    status = service.order_status(user, order['order_id'])
    assert status['delivery_address']['address_line']


def test_saved_address_id_and_changed_address_rejected():
    user = _user_with_cart()
    first = service.preview_order(user, delivery_address=ADDR)
    addr_id = first['delivery_address']['id']
    other = service.store.create_address(user, {
        **ADDR, 'address_line': '9 Other Street, Rohini', 'phone': '9999999999'})
    out = service.place_order(user, first['confirmation_id'],
                              address_id=other['id'])
    assert out['error'] == 'address_changed'
    # Same saved id at preview works and places.
    preview = service.preview_order(user, address_id=addr_id)
    assert preview['delivery_address']['id'] == addr_id
    order = service.place_order(user, preview['confirmation_id'],
                                address_id=addr_id)
    assert order['status'] == 'placed'


def test_invalid_address_and_unknown_id_errors():
    user = _user_with_cart()
    bad = service.preview_order(user, delivery_address={
        **ADDR, 'phone': '123'})
    assert bad['error'] == 'invalid_address'
    missing = service.preview_order(user, address_id='addr_nope')
    assert missing['error'] == 'address_not_found'
