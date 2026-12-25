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


def test_health():
    r = client.get("/health")
    assert r.json()["restaurants"] == 120
