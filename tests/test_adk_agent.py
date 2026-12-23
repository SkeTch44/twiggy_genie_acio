import pytest
from backend.app.adk_agent import (
    connection_settings, create_genie_agent, DISCOVERY_TOOLS, ORDER_TOOL,
    REQUIRED_TOOLS, INSTRUCTIONS,
)


def test_adk_contract_and_configuration(monkeypatch):
    monkeypatch.setenv('MCP_URL', 'http://127.0.0.1:8001/mcp')
    monkeypatch.setenv('GENIE_MODEL', 'test-model')
    url, model, headers = connection_settings('secret-user-a')
    assert url.endswith('/mcp') and model == 'test-model'
    assert headers == {'Authorization': 'Bearer secret-user-a'}
    assert connection_settings('secret-user-b')[2] != headers
    assert 'secret-user-a' not in INSTRUCTIONS
    assert len(REQUIRED_TOOLS) == 7 and ORDER_TOOL not in DISCOVERY_TOOLS


@pytest.mark.parametrize('url', ['http://remote.example/mcp', 'file:///tmp/a',
                               'https://alice:password@example.org/mcp'])
def test_adk_rejects_insecure_connection(monkeypatch, url):
    monkeypatch.setenv('MCP_URL', url)
    with pytest.raises(ValueError):
        connection_settings('token')


def test_adk_rejects_empty_token():
    with pytest.raises(ValueError):
        connection_settings('')


def test_adk_factory_with_real_sdk(monkeypatch):
    pytest.importorskip('google.adk')
    monkeypatch.setenv('MCP_URL', 'http://127.0.0.1:8001/mcp')
    monkeypatch.setenv('GENIE_MODEL', 'gemini-flash-latest')
    agent, toolsets = create_genie_agent('test-token')
    assert agent.name == 'twiggy_genie'
    assert len(toolsets) == 2
    assert 'test-token' not in agent.instruction


def test_fallback_model_requires_groq_key(monkeypatch):
    from backend.app.adk_agent import fallback_model
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    assert fallback_model() is None
    monkeypatch.setenv('GROQ_API_KEY', 'test-key')
    monkeypatch.delenv('GENIE_FALLBACK_MODEL', raising=False)
    assert fallback_model() == 'groq/openai/gpt-oss-120b'
    monkeypatch.setenv('GENIE_FALLBACK_MODEL', 'groq/openai/gpt-oss-20b')
    assert fallback_model() == 'groq/openai/gpt-oss-20b'
