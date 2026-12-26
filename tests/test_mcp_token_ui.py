from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app import service
import pathlib
def test_mcp_token_flow():
    c=TestClient(app)
    r=c.post('/api/auth/signup',json={'name':'T','email':'mcp@test.in','password':'password123'})
    if r.status_code!=200:
        r=c.post('/api/auth/login',json={'email':'mcp@test.in','password':'password123'})
    tok=r.json()['token']; h={'Authorization':'Bearer '+tok}
    assert c.get('/api/mcp-token').status_code==401
    out=c.post('/api/mcp-token',headers=h).json(); mt=out['token']
    assert mt.startswith('twiggy_mcp_')
    assert service.store.user_for_token(mt)['id']==service.store.user_for_token(tok)['id']
    assert c.get('/api/mcp-token',headers=h).json()['exists']
    mt2=c.post('/api/mcp-token',headers=h).json()['token']
    assert service.store.user_for_token(mt) is None
    assert c.delete('/api/mcp-token',headers=h).json()['revoked']
    assert service.store.user_for_token(mt2) is None
    assert service.store.user_for_token(tok)  # session untouched
def test_ui_has_token_option():
    s=pathlib.Path('genie-web/index.html').read_text()
    for x in ['Create MCP token','Copy token','Copy command','Revoke MCP token','claude mcp add','shown once']:
        assert x in s
def test_connection_page():
    s=pathlib.Path('genie-web/index.html').read_text()
    for x in ['id="connBtn"','>Connection</button>','id="connectionPage"','Create MCP token',
              'claude mcp add','codex mcp add','--bearer-token-env-var','hermes mcp add',
              'mcp_servers:','MCP documentation','search_restaurants','get_menu','add_to_cart',
              'view_cart','preview_order','place_order','order_status','Safety, enforced in code',
              '/api/eval/token','Copy command']:
        assert x in s, x
    assert 'Connect Claude (MCP)' not in s  # moved out of My taste
