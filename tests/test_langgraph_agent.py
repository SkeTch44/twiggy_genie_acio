import asyncio
import pytest
from backend.app.langgraph_agent import (
    connection_settings, build_graph, route_after_agent, DISCOVERY_TOOLS,
    ORDER_TOOL, REQUIRED_TOOLS, INSTRUCTIONS, MAX_AGENT_STEPS,
)


def test_contract_and_configuration(monkeypatch):
    monkeypatch.setenv('MCP_URL', 'http://127.0.0.1:8001/mcp')
    monkeypatch.setenv('GENIE_MODEL', 'test-model')
    url, model, headers = connection_settings('secret-user-a')
    assert url.endswith('/mcp') and model == 'test-model'
    assert headers == {'Authorization': 'Bearer secret-user-a'}
    assert connection_settings('secret-user-b')[2] != headers
    assert 'secret-user-a' not in INSTRUCTIONS
    assert len(REQUIRED_TOOLS) == 7 and ORDER_TOOL not in DISCOVERY_TOOLS
    assert len(DISCOVERY_TOOLS) == 6


@pytest.mark.parametrize('url', ['http://remote.example/mcp', 'file:///tmp/a',
                               'https://alice:password@example.org/mcp'])
def test_rejects_insecure_connection(monkeypatch, url):
    monkeypatch.setenv('MCP_URL', url)
    with pytest.raises(ValueError):
        connection_settings('token')


def test_rejects_empty_token():
    with pytest.raises(ValueError):
        connection_settings('')


def test_build_model_missing_api_key_is_clear_config_error(monkeypatch):
    # Regression: local run without GOOGLE_API_KEY in the server process
    # surfaced as bare pydantic ValidationError -> "Agent unavailable"
    # for every chat message, including "who are you".
    from backend.app.langgraph_agent import build_model, AgentConfigError
    monkeypatch.delenv('GOOGLE_API_KEY', raising=False)
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    with pytest.raises(AgentConfigError, match='GOOGLE_API_KEY is not set'):
        build_model('gemini-3.5-flash-lite')
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    with pytest.raises(AgentConfigError, match='GROQ_API_KEY is not set'):
        build_model('openai/gpt-oss-120b', provider='groq')


def test_agent_error_message_and_redacted_log_detail():
    from backend.app.langgraph_agent import AgentConfigError
    from backend.app.main import _agent_error
    detail, message = _agent_error(
        AgentConfigError('GOOGLE_API_KEY is not set in the server environment.'))
    assert 'GOOGLE_API_KEY' in message and 'not configured' in message
    detail, message = _agent_error(
        RuntimeError('boom Bearer secret-token-123 hsurr:abc'))
    assert message.startswith('Agent unavailable')
    assert 'secret-token-123' not in detail and 'hsurr:abc' not in detail


def test_fallback_model_requires_groq_key(monkeypatch):
    from backend.app.langgraph_agent import fallback_model
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    assert fallback_model() is None
    monkeypatch.setenv('GROQ_API_KEY', 'test-key')
    monkeypatch.delenv('GENIE_FALLBACK_MODEL', raising=False)
    assert fallback_model() == 'openai/gpt-oss-120b'
    monkeypatch.setenv('GENIE_FALLBACK_MODEL', 'groq/openai/gpt-oss-20b')
    assert fallback_model() == 'openai/gpt-oss-20b'


def test_routing_tool_calls_vs_final_and_step_guard():
    from types import SimpleNamespace as NS
    with_calls = NS(tool_calls=[{'name': 'view_cart'}])
    final = NS(tool_calls=[])
    assert route_after_agent({'messages': [with_calls], 'steps': 1}) == 'tools'
    assert route_after_agent({'messages': [final], 'steps': 1}) == 'end'
    assert route_after_agent(
        {'messages': [with_calls], 'steps': MAX_AGENT_STEPS}) == 'end'


class FakeModel:
    """Scripted chat model: first reply calls a tool, then answers."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.bound_tool_names = None

    def bind_tools(self, tools):
        self.bound_tool_names = [t.name for t in tools]
        return self

    async def ainvoke(self, messages):
        return self.replies.pop(0)


def test_graph_loop_tools_then_final_place_order_absent():
    pytest.importorskip('langgraph')
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.tools import tool

    @tool
    def view_cart() -> str:
        """Show the cart."""
        return '{"restaurant_id":null,"items":[],"total":0,"total_calories_kcal":0}'

    model = FakeModel([
        AIMessage(content='', tool_calls=[
            {'name': 'view_cart', 'args': {}, 'id': 'call_1'}]),
        AIMessage(content='Your cart is empty.'),
    ])
    graph = build_graph(model, [view_cart])
    assert model.bound_tool_names == ['view_cart']
    assert ORDER_TOOL not in model.bound_tool_names
    out = asyncio.run(graph.ainvoke(
        {'messages': [HumanMessage(content='show cart')], 'steps': 0}))
    kinds = [m.type for m in out['messages']]
    assert kinds == ['human', 'ai', 'tool', 'ai']
    assert out['messages'][-1].content == 'Your cart is empty.'
    assert out['steps'] == 2


def test_graph_checkpointer_keeps_history_per_thread():
    pytest.importorskip('langgraph')
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.memory import MemorySaver

    model = FakeModel([AIMessage(content='one'), AIMessage(content='two')])
    graph = build_graph(model, [], checkpointer=MemorySaver())
    cfg = {'configurable': {'thread_id': 'user-a'}}
    asyncio.run(graph.ainvoke(
        {'messages': [HumanMessage(content='first')], 'steps': 0}, config=cfg))
    out = asyncio.run(graph.ainvoke(
        {'messages': [HumanMessage(content='second')], 'steps': 0}, config=cfg))
    texts = [m.content for m in out['messages']]
    assert texts == ['first', 'one', 'second', 'two']


def _fake_search_tool(calls):
    from langchain_core.tools import StructuredTool
    from pydantic import BaseModel

    class Args(BaseModel):
        query: str = ''
        limit: int = 10

    payload = {'restaurants': [
        {'id': f'R{i}', 'name': f'Place {i}', 'cuisine': 'North Indian',
         'recommended_dishes': [
             {'id': f'D{i}{j}', 'restaurant_id': f'R{i}', 'name': f'Dish {i}{j}',
              'price': 100 + j, 'calories_kcal': 300, 'protein_g': 10,
              'rating': 4.2, 'eta_min': 25, 'veg_type': 'veg',
              'jain_friendly': False, 'eligible': True,
              'ineligible_reason': '', 'allergens': [], 'description': 'x' * 500}
             for j in range(3)]} for i in range(4)]}

    async def run(query='', limit=10):
        calls.append(query)
        return [{'type': 'text', 'text': __import__('json').dumps(payload)}]

    return StructuredTool.from_function(
        coroutine=run, name='search_restaurants', description='search',
        args_schema=Args)


def test_search_cap_cache_and_trim():
    pytest.importorskip('langchain_core')
    import json as _json
    from backend.app.langgraph_agent import wrap_agent_tools, _search_cache
    _search_cache.clear()
    calls = []
    tool = wrap_agent_tools([_fake_search_tool(calls)], 'scope-a')[0]

    def call(q, i):
        return {'name': 'search_restaurants', 'args': {'query': q},
                'id': f'c{i}', 'type': 'tool_call'}

    async def go():
        first = await tool.ainvoke(call('paneer', 1))
        second = await tool.ainvoke(call('paneer', 2))  # cache hit
        third = await tool.ainvoke(call('dosa', 3))     # over cap
        return first, second, third

    first, second, third = asyncio.run(go())
    # langchain returns ToolMessage-like or (content, artifact) via ainvoke
    def parts(out):
        if isinstance(out, tuple):
            return out
        return out.content, getattr(out, 'artifact', None)
    c1, a1 = parts(first); c3, a3 = parts(third)
    assert calls == ['paneer']  # second served from cache, third capped
    trimmed = _json.loads(c1)
    assert len(trimmed['top_dishes']) == 5
    assert trimmed['restaurants_found'] == 4
    assert 'description' not in c1 and len(c1) < len(_json.dumps(a1)) // 2
    assert a1['restaurants'][0]['recommended_dishes']  # full payload kept
    assert 'Search limit' in c3 and a3 == {'restaurants': []}


def test_search_cache_not_shared_across_scopes():
    pytest.importorskip('langchain_core')
    from backend.app.langgraph_agent import wrap_agent_tools, _search_cache
    _search_cache.clear()
    calls = []
    a = wrap_agent_tools([_fake_search_tool(calls)], 'scope-a')[0]
    b = wrap_agent_tools([_fake_search_tool(calls)], 'scope-b')[0]
    asyncio.run(a.ainvoke({'query': 'paneer'}))
    asyncio.run(b.ainvoke({'query': 'paneer'}))
    assert calls == ['paneer', 'paneer']


def test_instructions_shorter_and_search_cap_stated():
    assert 'at most 2 search_restaurants' in INSTRUCTIONS
    assert len(INSTRUCTIONS.split()) < 260
