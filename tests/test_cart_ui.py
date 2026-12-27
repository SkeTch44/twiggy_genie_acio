from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app import service
import pathlib
def test_cart_ui_and_mcp_sync():
    s=pathlib.Path('genie-web/index.html').read_text()
    for x in ['id="cartBtn"','id="cartBadge"','id="navCart"','Your cart','There is nothing in the cart','data-remove','Review and order','refreshCart']:
        assert x in s,x
    c=TestClient(app)
    r=c.post('/api/auth/signup',json={'name':'Cart','email':'cart@test.in','password':'password123'})
    if r.status_code!=200:r=c.post('/api/auth/login',json={'email':'cart@test.in','password':'password123'})
    tok=r.json()['token'];h={'Authorization':'Bearer '+tok}
    mt=c.post('/api/mcp-token',headers=h).json()['token']
    user=service.store.user_for_token(mt)
    r0=service.search_restaurants(user,query='pav bhaji',city='Delhi')['restaurants'][0]
    dish=next(d for d in service.get_menu(user,r0['id'])['menu'] if d['eligible'])
    # simulate Claude MCP add (same service path MCP tool uses)
    out=service.add_to_cart(user,dish['id'],2)
    assert not out.get('error'),out
    cart=c.get('/api/cart',headers=h).json()
    assert cart['items'][0]['qty']==2 and cart['total']>0 and cart['restaurant_name']

def test_cart_review_never_fails_silently():
    s=pathlib.Path('genie-web/index.html').read_text()
    # Preview errors are caught and shown in chat (was: unhandled
    # rejection, drawer closed, "Here is your review:" then nothing).
    assert 'Your cart is unchanged — tap Review and order to try again.' in s
    assert "rb.textContent='Opening review…'" in s
    assert 'Review did not open' in s
    assert "el?.scrollIntoView({behavior:'smooth',block:'end'})" in s
