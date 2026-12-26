"""MCP speed regressions: fewer database round trips per tool call.

Live latency is dominated by per-query round trips to the hosted
database, so these tests pin the query count of the order flow.
"""
from sqlalchemy import event

from backend.app import service


def _user():
    profile = dict(diet='veg', allergens=[], city='Delhi', budget=5000)
    return service.store.user_for_token(service.store.create_user(profile))


def _count_queries(fn):
    statements = []

    def listener(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(service.store.engine, 'before_cursor_execute', listener)
    try:
        result = fn()
    finally:
        event.remove(service.store.engine, 'before_cursor_execute', listener)
    return result, statements


def test_search_and_menu_are_single_queries():
    u = _user()
    search, statements = _count_queries(
        lambda: service.search_restaurants(u, query='pav bhaji',
                                           max_price=200, limit=5))
    assert search['restaurants']
    assert len(statements) == 1

    rid = search['restaurants'][0]['id']
    menu, statements = _count_queries(lambda: service.get_menu(u, rid))
    assert menu['menu']
    assert len(statements) == 1
    assert service.get_menu(u, 'R9999') == {'error': 'restaurant_not_found'}


def test_order_flow_query_budget():
    u = _user()
    search = service.search_restaurants(u, query='pav bhaji',
                                        max_price=200, limit=5)
    dish = search['restaurants'][0]['recommended_dishes'][0]

    _cart, statements = _count_queries(
        lambda: service.add_to_cart(u, dish['id']))
    # Cart lock read, one joined catalog query, cart update,
    # confirmation clear. No group-owner profile write when already empty.
    assert len(statements) <= 6

    preview, statements = _count_queries(lambda: service.preview_order(u))
    assert preview['confirmation_id']
    assert len(statements) <= 6

    order, statements = _count_queries(
        lambda: service.place_order(u, preview['confirmation_id']))
    assert order['status'] == 'placed'
    # No restriction or group-owner profile writes when both are empty.
    assert len(statements) <= 9
