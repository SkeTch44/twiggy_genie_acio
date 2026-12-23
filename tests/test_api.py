import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from backend.app.main import app

client = TestClient(app)


def test_eval_token_contract():
    r = client.post("/api/eval/token", json={
        "diet": "veg", "allergens": ["peanut"], "city": "Delhi", "budget": 500})
    assert r.status_code == 200 and r.json()["token"]


def test_genie_full_flow(monkeypatch):
    monkeypatch.setenv("ENABLE_LEGACY_GENIE", "1")
    token = client.post("/api/eval/token", json={
        "diet": "veg", "allergens": [], "city": "Delhi", "budget": 500}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    out = client.post("/api/dev/legacy-chat", json={"message": "1 veg manchurian"}, headers=h).json()
    assert "Added" in out["reply"] or "Which one" in out["reply"]
    if "Added" in out["reply"]:
        out = client.post("/api/dev/legacy-chat", json={"message": "checkout"}, headers=h).json()
        assert "Preview" in out["reply"]
        out = client.post("/api/dev/legacy-chat", json={"message": "confirm"}, headers=h).json()
        assert "Order placed" in out["reply"]


def test_health():
    r = client.get("/health")
    assert r.json()["restaurants"] == 120


def test_legacy_chat_disabled_by_default(monkeypatch):
    monkeypatch.delenv('ENABLE_LEGACY_GENIE', raising=False)
    token = client.post('/api/eval/token', json={'diet': 'veg', 'city': 'Delhi'}).json()['token']
    response = client.post('/api/dev/legacy-chat', json={'message': 'checkout'}, headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 503
