import pytest
from pydantic import ValidationError
from backend.app import service
from backend.app.langgraph_agent import REQUIRED_TOOLS
from backend.app.mcp_contract import OUTPUTS, output_schema, validate_output


def test_exact_seven_typed_outputs():
    assert set(OUTPUTS) == REQUIRED_TOOLS
    for name in REQUIRED_TOOLS:
        schema = output_schema(name)
        assert schema['type'] == 'object'
        assert len(schema['anyOf']) == 2
        assert validate_output(name, {'error': 'example'}) == {'error': 'example'}
        with pytest.raises(ValidationError):
            validate_output(name, {'unexpected': True})


def test_all_success_payloads_and_flat_error_contract():
    token = service.store.create_user({'diet': 'veg', 'allergens': ['peanut'], 'city': 'Delhi', 'budget': 500})
    user = service.store.user_for_token(token)
    def call(name, *args):
        result = getattr(service, name)(user, *args)
        assert validate_output(name, result) == result
        return result
    search = call('search_restaurants')
    menu = call('get_menu', search['restaurants'][0]['id'])
    assert 'description' not in menu['restaurant']
    dish = next(d for d in menu['menu'] if d['eligible'])
    assert call('view_cart')['total'] == 0
    assert call('add_to_cart', dish['id'])['total'] == dish['price']
    assert call('place_order', 'invalid')['error'] == 'confirmation_required'
    preview = call('preview_order')
    order = call('place_order', preview['confirmation_id'])
    assert call('order_status', order['order_id'])['status'] == 'placed'
    assert call('place_order', preview['confirmation_id'])['error'] == 'confirmation_required'
    assert call('get_menu', 'missing')['error'] == 'restaurant_not_found'


def test_strict_output_rejects_untrusted_extra_data():
    with pytest.raises(ValidationError):
        validate_output('view_cart', {'restaurant_id': None, 'items': [], 'total': '100'})
    with pytest.raises(ValidationError):
        validate_output('view_cart', {'restaurant_id': None, 'items': [], 'total': 0, 'token': 'secret'})
