"""Photo cards persist with chat history for 10 minutes: reopening
a chat or logging back in restores the images until the order is
done or the 10 minutes pass, then history is text only.
"""
import asyncio
import time
from pathlib import Path

from backend.app import langgraph_runtime, service

CARD = {'id': 'D0001', 'name': 'Masala Dosa (Regular)', 'price': 149,
        'calories_kcal': 450, 'protein_g': 9, 'rating': 4.5,
        'restaurant_name': 'Dosa Cafe 21', 'cuisine': 'South Indian',
        'veg_type': 'veg', 'secret_field': 'must not persist'}


def _user():
    token = service.store.create_user(
        dict(diet='veg', allergens=[], city='Delhi', budget=500))
    return token, service.store.user_for_token(token)


def test_save_chat_keeps_sanitised_cards():
    _, user = _user()
    saved = service.store.save_chat(user, 'chat-cards', 'dosha under 200', [
        {'role': 'user', 'text': 'dosha under 200'},
        {'role': 'assistant', 'text': 'Here are options',
         'suggestions': [CARD] * 9},
    ])
    assistant = saved['messages'][1]
    assert len(assistant['suggestions']) == 6
    card = assistant['suggestions'][0]
    assert card['name'] == 'Masala Dosa (Regular)'
    assert card['price'] == 149
    assert 'secret_field' not in card
    assert assistant['suggestions_expires_at'] > time.time()
    assert assistant['suggestions_expires_at'] <= time.time() + 600
    listed = service.store.list_chats(user)
    assert listed[0]['messages'][1]['suggestions'][0]['id'] == 'D0001'


def test_expired_cards_are_removed():
    _, user = _user()
    service.store.save_chat(user, 'chat-old', 'dosha', [
        {'role': 'user', 'text': 'dosha under 200'},
        {'role': 'assistant', 'text': 'Here are options',
         'suggestions': [CARD],
         'suggestions_expires_at': time.time() - 1},
    ])
    listed = service.store.list_chats(user)
    assistant = listed[0]['messages'][1]
    assert 'suggestions' not in assistant


def test_runtime_chat_saves_cards_with_assistant_message():
    token, user = _user()

    async def model_turn(*args, **kwargs):
        return {'reply': 'unused', 'suggestions': [], 'preview': None}

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        out = await runtime.chat(
            token, user['id'], 'methai', chat_id='chat-methai')
        assert out['suggestions']
        chats = service.store.list_chats(user)
        assistant = chats[0]['messages'][-1]
        assert assistant['role'] == 'assistant'
        assert assistant['suggestions']
        assert assistant['suggestions'][0]['name']

    asyncio.run(scenario())


def test_ui_restores_and_saves_galleries():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'renderSuggestionGallery(m.suggestions,{}' in html
    assert 'wrap.dataset.suggestions' in html
    assert 'suggestions_expires_at' in html
    assert "el.classList.contains('gallery-wrap')" in html
