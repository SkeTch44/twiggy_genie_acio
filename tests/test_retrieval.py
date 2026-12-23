import logging
from types import SimpleNamespace

import pytest
from backend.app import service, retrieval, db, guardrails
from backend.app.mcp_contract import validate_output


def user(**changes):
    profile = dict(diet='veg', allergens=['peanut'], city='Delhi', budget=350)
    return service.store.user_for_token(service.store.create_user({**profile, **changes}))


def test_keyword_and_fusion():
    d = {'name': 'Paneer Tikka', 'search_text': 'Paneer Tikka. North Indian. veg.'}
    r = {'name': 'Tandoori Hub', 'cuisine': 'North Indian'}
    candidates = {'A': (d, r), 'B': ({'name': 'Dal', 'search_text': 'Dal. North Indian. veg.'}, r)}
    assert retrieval.keyword_rank('paneer', candidates) == ['A']
    assert retrieval.keyword_rank('zzzzzz', candidates) == []
    assert retrieval.reciprocal_rank_fusion(['A', 'B'], ['C', 'B']) == {
        'B': 2/62, 'A': 1/61, 'C': 1/61}
    assert retrieval.reciprocal_rank_fusion(['A', 'A']) == {'A': 1/61}


@pytest.mark.parametrize('diet', ['veg', 'jain', 'eggetarian', 'nonveg'])
def test_recommendations_obey_all_constraints(diet):
    u = user(diet=diet)
    result = service.search_restaurants(u, max_price=300, min_rating=4, max_eta_min=35, limit=120)
    assert validate_output('search_restaurants', result) == result
    assert result['restaurants']
    for r in result['restaurants']:
        assert r['city'] == 'Delhi' and r['is_open'] and r['rating'] >= 4
        assert 1 <= len(r['recommended_dishes']) <= 3
        for d in r['recommended_dishes']:
            assert d['restaurant_id'] == r['id'] and d['price'] <= 300 and d['eta_min'] <= 35
            assert guardrails.check_dish_for_user(u, r, d)[0]
            assert d['eligible'] and 'search_text' not in d and 'description' not in d


def test_exact_dish_search_preserves_variants():
    u = user(budget=1000)
    result = service.search_restaurants(u, query='paneer tikka salad', limit=120)
    assert result['restaurants']
    assert all(d['name'].casefold().split(' (')[0] == 'paneer tikka salad'
               for r in result['restaurants'] for d in r['recommended_dishes'])


def test_closed_exact_restaurant_does_not_substitute(monkeypatch):
    u = user()
    r = next(r for r in service.store.restaurants if r['city'] == 'Delhi' and not r['is_open']) if any(r['city'] == 'Delhi' and not r['is_open'] for r in service.store.restaurants) else next(r for r in service.store.restaurants if not r['is_open'])
    u = user(city=r['city'])
    monkeypatch.setattr(retrieval, 'rank', lambda *a: pytest.fail('exact lookup must not use similarity'))
    assert service.search_restaurants(u, query=r['name']) == {'restaurants': []}
    assert service.search_restaurants(u, query=r['id']) == {'restaurants': []}


def test_exact_ineligible_dish_cannot_substitute(monkeypatch):
    u = user()
    d = next(d for d in service.store.dishes if d['veg_type'] == 'nonveg' and service.store.r_by_id[d['restaurant_id']]['city'] == 'Delhi')
    monkeypatch.setattr(retrieval, 'rank', lambda *a: pytest.fail('exact lookup must not use similarity'))
    assert service.search_restaurants(u, query=d['id']) == {'restaurants': []}


def test_rank_cannot_reintroduce_ineligible_candidates(monkeypatch):
    u = user(diet='jain')
    def rank(q, candidates, engine):
        assert candidates
        assert all(guardrails.check_dish_for_user(u, r, d)[0] for d, r in candidates.values())
        assert all(d['price'] <= 350 and r['city'] == 'Delhi' for d, r in candidates.values())
        bad = next(d['id'] for d in service.store.dishes if d['veg_type'] == 'nonveg')
        return {bad: 999, **{i: 1 for i in candidates}}
    monkeypatch.setattr(retrieval, 'rank', rank)
    result = service.search_restaurants(u, query='something comforting')
    assert result['restaurants']
    assert all(d['jain_friendly'] for r in result['restaurants'] for d in r['recommended_dishes'])
    assert service.view_cart(u)['total'] == 0


def test_no_query_and_unknown_query(monkeypatch, caplog):
    u = user()
    monkeypatch.setenv('RAG_MODE', 'hybrid')
    with caplog.at_level(logging.WARNING):
        assert service.search_restaurants(u, query='zzzzzzzz') == {'restaurants': []}
    assert 'requires PostgreSQL' in caplog.text
    assert service.search_restaurants(u)['restaurants']


def test_vector_ranking_skips_stale_and_low_similarity(monkeypatch):
    d = {'name': 'Paneer', 'search_text': 'Paneer. veg.'}
    r = {'name': 'Hub', 'cuisine': 'North Indian'}
    candidates = {i: (d,r) for i in ('A','B','C')}
    h = retrieval.fingerprint(retrieval.document(d,r))
    rows = [{'dish_id':'A','text_hash':'stale','similarity':.99},
            {'dish_id':'B','text_hash':h,'similarity':.8},
            {'dish_id':'C','text_hash':h,'similarity':.1}]
    monkeypatch.setattr(retrieval, 'encode', lambda texts: [[1.0]+[0.0]*383])
    monkeypatch.setenv('RAG_MIN_SIMILARITY', '.45')
    class Connection:
        def execute(self, sql, params):
            assert set(params['ids']) == set(candidates)
            return SimpleNamespace(mappings=lambda: rows)
    assert retrieval.postgres_vector_rank(Connection(), 'paneer', candidates) == ['B']
    with pytest.raises(ValueError):
        retrieval.vector_literal([float('nan')]*384)
    with pytest.raises(ValueError):
        retrieval.vector_literal([0.0]*384)


def test_untrusted_description_excluded():
    r = next(r for r in service.store.restaurants if 'instruction' in r['description'].lower())
    d = next(d for d in service.store.dishes if d['restaurant_id'] == r['id'])
    assert r['description'] not in retrieval.document(d,r)
