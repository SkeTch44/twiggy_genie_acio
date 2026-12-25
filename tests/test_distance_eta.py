"""Distance + ETA from current location (user request).

Restaurant coordinates are simulated dataset points; origin priority is
explicit current location -> profile location -> city centre.
"""
import math
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import service
from backend.app.main import app
from backend.app.mcp_contract import validate_output

client = TestClient(app)
ADDRESS = {'recipient_type': 'self', 'recipient_name': 'Rohan',
           'phone': '9876543210', 'address_line': '22/413 Sarita Vihar',
           'landmark': '', 'city': 'Delhi',
           'lat': 28.5300, 'lng': 77.2900}


def user(**changes):
    profile = dict(diet='veg', allergens=['peanut'], city='Delhi',
                   budget=1000)
    return service.store.user_for_token(
        service.store.create_user({**profile, **changes}))


def test_haversine_known_pair_and_eta_formula():
    # Delhi (Connaught Place) -> Mumbai: ~1150 km great-circle.
    d = service.haversine_km(28.6315, 77.2167, 19.0760, 72.8777)
    assert 1100 < d < 1200
    assert service.haversine_km(28.6, 77.2, 28.6, 77.2) == 0
    # 11 km at 22 km/h = 30 min ride + 5 buffer; ETA adds prep.
    assert service.travel_minutes(11) == 35
    assert service.eta_minutes(11, 15) == 50
    assert service.travel_minutes(0) == service.DELIVERY_BUFFER_MIN


def test_search_and_menu_use_explicit_location():
    u = user()
    r = next(r for r in service.store.restaurants
             if r['city'] == 'Delhi' and r['is_open'])
    # Standing exactly at the restaurant: distance 0, ETA = prep + buffer.
    menu = service.get_menu(u, r['id'], lat=r['lat'], lng=r['lng'])
    assert validate_output('get_menu', menu) == menu
    assert menu['restaurant']['distance_km'] == 0
    dish = menu['menu'][0]
    assert dish['eta_min'] == dish['prep_minutes'] + 5
    # ~11 km north: distance and ETA both grow.
    far = service.get_menu(u, r['id'], lat=r['lat'] + 0.1, lng=r['lng'])
    assert 10 < far['restaurant']['distance_km'] < 12
    assert far['menu'][0]['eta_min'] > dish['eta_min'] + 25
    result = service.search_restaurants(
        u, query='paneer', lat=r['lat'], lng=r['lng'], limit=5)
    assert validate_output('search_restaurants', result) == result
    for rest in result['restaurants']:
        assert rest['travel_minutes'] == service.travel_minutes(
            rest['distance_km'])
        for d in rest['recommended_dishes']:
            assert d['distance_km'] == rest['distance_km']
            assert d['eta_min'] == service.eta_minutes(
                d['distance_km'], d['prep_minutes'])


def test_location_fallback_and_invalid_pair():
    u = user()  # no profile coords -> Delhi city-centre fallback
    result = service.search_restaurants(u, query='paneer', limit=3)
    assert result['restaurants']
    assert all(0 <= r['distance_km'] < 25 for r in result['restaurants'])
    assert service.search_restaurants(u, lat=28.6)['error'] == 'invalid_location'
    assert service.search_restaurants(
        u, lat=999, lng=77.2)['error'] == 'invalid_location'
    assert service.get_menu(u, 'R001', lng=77.2)['error'] == 'invalid_location'


def test_api_lat_lng_params_and_validation():
    token = client.post('/api/eval/token', json={
        'diet': 'veg', 'allergens': [], 'city': 'Delhi',
        'budget': 500}).json()['token']
    h = {'Authorization': f'Bearer {token}'}
    ok = client.get('/api/restaurants?query=paneer&lat=28.53&lng=77.29',
                    headers=h)
    assert ok.status_code == 200
    assert ok.json()['restaurants'][0]['distance_km'] >= 0
    assert client.get('/api/restaurants?lat=28.53',
                      headers=h).status_code == 422
    assert client.get('/api/restaurants?lat=999&lng=77',
                      headers=h).status_code == 422
    rid = ok.json()['restaurants'][0]['id']
    menu = client.get(f'/api/restaurants/{rid}/menu?lat=28.53&lng=77.29',
                      headers=h)
    assert menu.status_code == 200
    assert 'travel_minutes' in menu.json()['restaurant']


def test_address_coordinates_drive_order_eta():
    u = user()
    saved = service.store.create_address(u, ADDRESS)
    assert saved['lat'] == ADDRESS['lat']
    bad = service.store.create_address(u, {**ADDRESS, 'lng': None})
    assert bad['error'] == 'invalid_address'
    dish = next(d for d in service.store.dishes
                if d['name'].startswith('Pav Bhaji')
                and service.store.r_by_id[d['restaurant_id']]['city'] == 'Delhi'
                and service.store.r_by_id[d['restaurant_id']]['is_open'])
    assert 'error' not in service.add_to_cart(u, dish['id'])
    preview = service.preview_order(u)
    assert preview['distance_km'] >= 0 and preview['eta_min'] > 0
    assert validate_output('preview_order', preview) == preview
    service.store.confirm_address(u, saved['id'])
    placed = service.place_order(u, preview['confirmation_id'],
                                 address_id=saved['id'],
                                 require_address=True)
    assert validate_output('place_order', placed) == placed
    restaurant = service.store.r_by_id[dish['restaurant_id']]
    expected = round(service.haversine_km(
        ADDRESS['lat'], ADDRESS['lng'],
        restaurant['lat'], restaurant['lng']), 2)
    assert placed['distance_km'] == expected
    assert placed['eta_min'] == service.eta_minutes(
        expected, dish['prep_minutes'])
    assert placed['remaining_eta_min'] <= placed['eta_min']
    status = service.order_status(u, placed['order_id'])
    assert status['distance_km'] == expected
    assert validate_output('order_status', status) == status
    latest = service.latest_order(u)['order']
    assert latest['estimated_delivery_at'] > latest['placed_at']


def test_ui_has_geolocation_and_distance_display():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'Use my location' in html
    assert 'navigator.geolocation' in html
    assert 'km away' in html or 'distance_km' in html
    assert 'city centre' in html  # graceful fallback wording
