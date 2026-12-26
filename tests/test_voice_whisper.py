import pathlib

import pytest
from fastapi.testclient import TestClient

from backend.app import main

client = TestClient(main.app)


def _token():
    r = client.post('/api/auth/signup', json={
        'email': 'voice@test.in', 'password': 'voice-test-pass'})
    if r.status_code == 409:
        r = client.post('/api/auth/login', json={
            'email': 'voice@test.in', 'password': 'voice-test-pass'})
    return r.json()['token']


def test_voice_requires_auth():
    r = client.post('/api/voice/transcribe', content=b'x',
                    headers={'Content-Type': 'audio/webm'})
    assert r.status_code == 401


def test_voice_mock_transcript(monkeypatch):
    async def fake(audio, ctype):
        assert audio == b'fake-audio' and ctype.startswith('audio/')
        return {'text': 'methai under 100', 'language': 'hi'}
    monkeypatch.setattr(main, '_groq_transcribe', fake)
    r = client.post('/api/voice/transcribe', content=b'fake-audio',
                    headers={'Content-Type': 'audio/webm',
                             'X-Duration-Ms': '3000',
                             'Authorization': 'Bearer ' + _token()})
    assert r.status_code == 200
    assert r.json()['text'] == 'methai under 100'


def test_voice_limits(monkeypatch):
    async def fake(audio, ctype):
        return {'text': 'hi', 'language': None}
    monkeypatch.setattr(main, '_groq_transcribe', fake)
    h = {'Content-Type': 'audio/webm', 'Authorization': 'Bearer ' + _token()}
    assert client.post('/api/voice/transcribe', content=b'x',
                       headers={**h, 'X-Duration-Ms': '61000'}).status_code == 413
    assert client.post('/api/voice/transcribe', content=b'',
                       headers=h).status_code == 400
    assert client.post('/api/voice/transcribe', content=b'x',
                       headers={**h, 'Content-Type': 'text/plain'}).status_code == 415
    big = b'x' * (main.VOICE_MAX_BYTES + 1)
    assert client.post('/api/voice/transcribe', content=big,
                       headers=h).status_code == 413


def test_voice_no_key_honest(monkeypatch):
    monkeypatch.delenv('GROQ_WHISPER_API_KEY', raising=False)
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    with pytest.raises(main.HTTPException) as e:
        import asyncio
        asyncio.run(main._groq_transcribe(b'x', 'audio/webm'))
    assert e.value.status_code == 503


def test_voice_rate_limit(monkeypatch):
    async def fake(audio, ctype):
        return {'text': 'hi', 'language': None}
    monkeypatch.setattr(main, '_groq_transcribe', fake)
    h = {'Content-Type': 'audio/webm', 'Authorization': 'Bearer ' + _token()}
    codes = [client.post('/api/voice/transcribe', content=b'x',
                         headers=h).status_code for _ in range(12)]
    assert 429 in codes


def test_ui_never_auto_sends_voice():
    html = pathlib.Path('genie-web/index.html').read_text()
    assert 'MediaRecorder' in html and '/api/voice/transcribe' in html
    assert 'Check the text, then tap send' in html
    voice = html[html.index('/* Voice:'):html.index('/* ---------- login gate')]
    assert 'handleUserText' not in voice  # review/edit first, always
    assert 'SpeechRecognition' in voice  # fallback kept
