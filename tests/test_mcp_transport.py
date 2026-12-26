"""Real Streamable HTTP tests; require installed SDKs, not mocked transports."""
import asyncio
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.langgraph_agent import REQUIRED_TOOLS


@pytest.fixture(scope='module')
def mcp_url():
    pytest.importorskip('fastmcp')
    root = Path(__file__).resolve().parents[1]
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = {**os.environ, 'MCP_PORT': str(port), 'MCP_HOST': '127.0.0.1'}
    proc = subprocess.Popen([sys.executable, str(root / 'mcp-server/server.py')], cwd=root, env=env)
    url = f'http://127.0.0.1:{port}/mcp'
    try:
        for _ in range(100):
            if proc.poll() is not None:
                pytest.fail(f'MCP subprocess exited with code {proc.returncode}')
            try:
                httpx.get(url, timeout=1)
                break
            except httpx.TransportError:
                time.sleep(.1)
        else:
            pytest.fail('MCP did not start')
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def new_token(**profile):
    with TestClient(app) as api:
        response = api.post('/api/eval/token', json={**{'diet': 'veg', 'allergens': ['peanut'], 'city': 'Delhi', 'budget': 500}, **profile})
        assert response.status_code == 200
        return response.json()['token']


def test_mcp_rejects_unauthenticated_requests(mcp_url):
    for headers in ({}, {'Authorization': 'Bearer invalid'}):
        response = httpx.post(mcp_url, headers={**headers, 'Accept': 'application/json, text/event-stream'}, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}})
        assert response.status_code == 401


def test_real_mcp_order_and_isolation(mcp_url):
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport
    a, b = new_token(), new_token()

    async def run():
        async with Client(StreamableHttpTransport(mcp_url, headers={'Authorization': f'Bearer {a}'})) as ca, \
                   Client(StreamableHttpTransport(mcp_url, headers={'Authorization': f'Bearer {b}'})) as cb:
            tools = await ca.list_tools()
            assert len(tools) == 7 and {t.name for t in tools} == REQUIRED_TOOLS
            assert all(t.outputSchema and t.outputSchema['type'] == 'object' for t in tools)
            async def call(client, name, **args):
                result = await client.call_tool(name, args)
                assert result.structured_content is not None
                return result.structured_content
            rs = await call(ca, 'search_restaurants')
            menu = await call(ca, 'get_menu', restaurant_id=rs['restaurants'][0]['id'])
            dish = next(d for d in menu['menu'] if d['eligible'])
            assert (await call(ca, 'view_cart'))['total'] == 0
            # The MCP input validator must reject quantities before service execution.
            bad = await ca.call_tool('add_to_cart', {'dish_id': dish['id'], 'quantity': -1}, raise_on_error=False)
            assert bad.is_error
            assert (await call(ca, 'view_cart'))['total'] == 0
            assert (await call(ca, 'add_to_cart', dish_id=dish['id']))['total'] == dish['price']
            assert (await call(cb, 'view_cart'))['total'] == 0
            assert (await call(ca, 'place_order', confirmation_id='missing'))['error'] == 'confirmation_required'
            preview = await call(
                ca, 'preview_order', recipient_name='Test User',
                phone='9999999999', address_line='1 Test Street, Delhi',
                city='Delhi', payment_method='cod')
            cid = preview['confirmation_id']
            assert (await call(cb, 'place_order', confirmation_id=cid))['error'] == 'confirmation_required'
            order = await call(ca, 'place_order', confirmation_id=cid)
            assert (await call(ca, 'order_status', order_id=order['order_id']))['status'] == 'placed'
            assert (await call(cb, 'order_status', order_id=order['order_id']))['error'] == 'order_not_found'
            assert (await call(ca, 'place_order', confirmation_id=cid))['error'] == 'confirmation_required'
    asyncio.run(run())


def test_langgraph_discovers_real_mcp_tools(mcp_url, monkeypatch):
    pytest.importorskip('langchain_mcp_adapters')
    from backend.app.langgraph_agent import discover_tools
    monkeypatch.setenv('MCP_URL', mcp_url)
    assert set(asyncio.run(discover_tools(new_token()))) == REQUIRED_TOOLS


def test_live_langgraph_chat_smoke(mcp_url, monkeypatch):
    """Opt-in model call against disposable test data; never places an order."""
    if os.getenv('RUN_LIVE_AGENT_TESTS') != '1':
        pytest.skip('Set RUN_LIVE_AGENT_TESTS=1 to enable the paid model smoke test')
    pytest.importorskip('langchain_mcp_adapters')
    if not (os.getenv('GOOGLE_API_KEY') or os.getenv('GEMINI_API_KEY')):
        pytest.skip('Gemini credentials not configured')
    from backend.app.langgraph_runtime import GenieRuntime
    from backend.app import service
    monkeypatch.setenv('MCP_URL', mcp_url)
    token = new_token()
    user = service.store.user_for_token(token)
    async def run():
        rt = GenieRuntime()
        out = await rt.chat(token, user['id'], 'Use view_cart to show my current cart. Do not add or order anything.')
        assert out['cart']['total'] == 0
        assert any(t['tool'] == 'view_cart' and t.get('ok') for t in out['trace'])
        assert out['preview'] is None
    asyncio.run(run())
