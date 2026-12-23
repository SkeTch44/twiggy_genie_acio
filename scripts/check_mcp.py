"""Real MCP client check against the single live process (REST + /mcp).
Usage: start the API, then: python scripts/check_mcp.py [base_url]"""
import asyncio, sys
import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

async def main():
    token = httpx.post(f"{BASE}/api/eval/token", json={
        "diet": "veg", "allergens": ["peanut"], "city": "Delhi", "budget": 500}).json()["token"]
    async with Client(StreamableHttpTransport(f"{BASE}/mcp",
            headers={"Authorization": f"Bearer {token}"})) as c:
        tools = await c.list_tools()
        print("tools:", sorted(t.name for t in tools))
        rs = (await c.call_tool("search_restaurants", {})).structured_content
        menu = (await c.call_tool("get_menu", {"restaurant_id": rs["restaurants"][0]["id"]})).structured_content
        dish = next(d for d in menu["menu"] if d["eligible"])
        print("dish:", dish["id"], dish["name"], dish["price"])
        print("cart:", (await c.call_tool("add_to_cart", {"dish_id": dish["id"]})).structured_content["total"])
        fake = (await c.call_tool("place_order", {"confirmation_id": "fake"})).structured_content
        print("fake confirmation rejected:", fake.get("error"))
        preview = (await c.call_tool("preview_order", {})).structured_content
        order = (await c.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]})).structured_content
        print("order:", order)
        print("status:", (await c.call_tool("order_status", {"order_id": order["order_id"]})).structured_content)

asyncio.run(main())
