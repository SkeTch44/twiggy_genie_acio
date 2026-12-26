"""Chat past-orders: "mere last 5 order ke details" from SQL.

Own orders only, id/date/items/total/status/restaurant, zero orders
honest, a details question never mutates the cart, and cancel/track
keep their own routes.
"""
import asyncio

from backend.app import langgraph_runtime, service

MATRIX = {
    'mere last 5 order ke details': 5,
    'last 5 orders': 5, 'last order': 1, 'pichle orders': 5,
    'pichla order': 1, 'order history': 5, 'mere orders dikhao': 5,
    'previous orders': 5, 'recent orders details': 5,
    'last three orders batao': 3, 'mera last order kya tha': 1,
    'show my last 2 orders': 2, 'order ke details batao': 5,
}
NOT_HISTORY = ['order it', 'cancel my last order', 'track my last order',
               'sweet under 100', 'order karo paneer']


def test_order_history_matrix():
    for message, limit in MATRIX.items():
        assert service.order_history_request(message) == limit, message
        route = service.classify_intent(message)
        assert route['kind'] == 'order_history', message
        assert route['limit'] == limit, message
    for message in NOT_HISTORY:
        assert service.order_history_request(message) is None, message


def _place(user, query):
    found = service.search_restaurants(user, query=query, limit=5)
    dish = found['restaurants'][0]['recommended_dishes'][0]
    assert 'error' not in service.add_to_cart(user, dish['id'], 1)
    preview = service.preview_order(user)
    return service.place_order(user, preview['confirmation_id'])


def test_last_orders_flow_own_only_zero_honest_no_cart_mutation():
    token = service.store.create_user(
        {'diet': 'veg', 'allergens': [], 'city': 'Delhi',
         'budget': 2000})
    user = service.store.user_for_token(token)
    other_token = service.store.create_user(
        {'diet': 'veg', 'allergens': [], 'city': 'Delhi',
         'budget': 2000})
    other = service.store.user_for_token(other_token)

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(),
            run_turn=lambda *a, **k: (_ for _ in ()).throw(
                AssertionError('deterministic, no LLM')))
        # Zero orders: honest, no invented history.
        out = await runtime.chat(other_token, other['id'],
                                 'mere last 5 order ke details')
        assert 'koi order nahi' in out['reply'], out['reply']
        assert out['orders'] == [] and out['suggestions'] == []

        placed = [_place(user, 'quinoa salad'),
                  _place(user, 'aloo paratha')]
        # Cart has an item; asking history must not touch it.
        found = service.search_restaurants(user, query='quinoa salad',
                                           limit=5)
        dish = found['restaurants'][0]['recommended_dishes'][0]
        service.add_to_cart(user, dish['id'], 1)
        cart_before = service.view_cart(user)

        out = await runtime.chat(token, user['id'],
                                 'mere last 5 order ke details')
        assert out['suggestions'] == []
        assert len(out['orders']) == 2
        for order in placed:
            assert order['order_id'] in out['reply']
        assert 'IST' in out['reply'] and '₹' in out['reply']
        assert service.view_cart(user) == cart_before

        out = await runtime.chat(token, user['id'], 'last order')
        assert len(out['orders']) == 1
        assert placed[-1]['order_id'] in out['reply']
        assert placed[0]['order_id'] not in out['reply']

        # Other user still sees none of these orders.
        out = await runtime.chat(other_token, other['id'],
                                 'order history')
        assert out['orders'] == []
        assert placed[0]['order_id'] not in out['reply']

    asyncio.run(scenario())
