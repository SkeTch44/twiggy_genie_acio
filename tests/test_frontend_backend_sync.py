"""Frontend duplicate router must defer to the backend router.

Live bug (27 Dec 2026, verified commit 25d836f): backend fixes
passed locally but the live replies still said "Nahi chahiye
spicy is not on the menu here. Closest available: ..." because
genie-web/index.html specificAsk() intercepted negation and
protein/calorie sentences as absent dish names before the
backend ever saw them. These cases keep the two routers in sync:
backend-owned intents return specificAsk=null + backendOwned=true
in JS (handleUserText streams them to the backend), while clear
named-dish/category asks stay frontend-owned.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app import service

# Backend-owned: negation (both orders), nutrition/calorie,
# correction, order-in-city, recipient, cheapest, city aliases.
BACKEND_OWNED = [
    'nahi chahiye spicy',
    'spicy nahi chahiye',
    'no spicy food',
    'no sweet',
    'bina onion kuch hai',
    'onion bilkul nahi chalega',
    'no peanut, sweet dikhao',
    'protein wala khana chahiye, 500 calorie ke andar',
    'low calorie khana chahiye',
    'high protein',
    'i said banglore',
    'arre banglur bola tha',
    'i want to irder in delhi',
    'i want to order in pune',
    'delhi me order karna hai',
    'I want to order for my friend she live in Bangalore',
    'sabse sasta khana dikhao',
    'jain food, gluten free',
]

# Frontend-owned clear asks: specificAsk/query behaviour unchanged.
FRONTEND_OWNED = [
    'pizza milega?',
    'paneer butter masala',
    'methai',
    'spiecy under 100',
    'south indian',
]


def test_backend_detector_agrees_on_live_cases():
    # The backend detector already refused these; the frontend
    # must not resurrect them as absent dishes.
    assert service.dish_availability('nahi chahiye spicy') is None
    assert service.dish_availability(
        'protein wala khana chahiye, 500 calorie ke andar') is None
    assert service.dish_availability('pizza milega?')['available'] \
        is False
    assert service.dish_availability(
        'paneer butter masala')['available'] is True


@pytest.mark.skipif(not shutil.which('node'),
                    reason='node not available')
def test_frontend_defers_backend_owned_asks():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    start = html.index('const CATALOG_BASES=')
    end = html.index('function renderSuggestionGallery')
    # handleUserText must actually stream backend-owned asks and
    # session-budget follow-ups to the backend, not suggestFor().
    assert 'rawAsk.backendOwned' in html
    assert 'state.lastAsk?.budget&&!rawAsk.budget' in html
    script = """
const state={lastAsk:null,lastSuggestions:[],profile:{city:'Delhi'}};
%s
const assert=(c,m)=>{if(!c)throw new Error(m)};
for(const m of %s){
  const a=parseAsk(m);
  assert(a.backendOwned===true,'backendOwned: '+m);
  assert(a.specific===null,'specific must defer: '+m
    +' got '+JSON.stringify(a.specific));}
for(const m of %s){
  const a=parseAsk(m);
  assert(a.backendOwned===false,'frontend-owned: '+m);}
assert(parseAsk('pizza milega?').specific.available===false,
  'pizza still absent-dish');
assert(parseAsk('paneer butter masala').specific.available===true,
  'paneer still available');
assert(parseAsk('methai').query==='sweet','methai still sweet');
console.log('frontend/backend sync ok');
""" % (html[start:end], json.dumps(BACKEND_OWNED),
       json.dumps(FRONTEND_OWNED))
    out = subprocess.run(['node', '-e', script], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert 'frontend/backend sync ok' in out.stdout
