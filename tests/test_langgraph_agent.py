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
