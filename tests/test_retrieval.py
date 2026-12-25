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
    monkeypatch.setattr(retrieval, 'encode',
                        lambda texts, **kw: [[1.0]+[0.0]*(retrieval.DIMENSIONS-1)])
    monkeypatch.setenv('RAG_MIN_SIMILARITY', '.45')
    class Connection:
        def execute(self, sql, params):
            assert set(params['ids']) == set(candidates)
            assert params['model'] == 'gemini-embedding-001'
            return SimpleNamespace(mappings=lambda: rows)
    assert retrieval.postgres_vector_rank(Connection(), 'paneer', candidates) == ['B']
    with pytest.raises(ValueError):
        retrieval.vector_literal([float('nan')]*retrieval.DIMENSIONS)
    with pytest.raises(ValueError):
        retrieval.vector_literal([0.0]*retrieval.DIMENSIONS)
    with pytest.raises(ValueError):  # old MiniLM dimension is rejected
        retrieval.vector_literal([1.0]+[0.0]*383)


def test_untrusted_description_excluded():
    r = next(r for r in service.store.restaurants if 'instruction' in r['description'].lower())
    d = next(d for d in service.store.dishes if d['restaurant_id'] == r['id'])
    assert r['description'] not in retrieval.document(d,r)


class FakeEmbeddingClient:
    """Stands in for google.genai.Client; records the embed_content call."""
    def __init__(self, dimensions=None):
        self.calls = []
        self.dimensions = dimensions or retrieval.DIMENSIONS
        self.models = SimpleNamespace(embed_content=self._embed)

    def _embed(self, model, contents, config):
        self.calls.append((model, list(contents), config))
        return SimpleNamespace(embeddings=[
            SimpleNamespace(values=[3.0] + [4.0] * (self.dimensions - 1))
            for _ in contents])


def test_gemini_embed_texts_contract():
    client = FakeEmbeddingClient()
    vectors = retrieval.embed_texts(['paneer tikka'], 'RETRIEVAL_QUERY', client=client)
    model, contents, config = client.calls[0]
    assert model == 'gemini-embedding-001' and contents == ['paneer tikka']
    assert config.task_type == 'RETRIEVAL_QUERY'
    assert config.output_dimensionality == 768 == retrieval.DIMENSIONS
    assert len(vectors[0]) == 768
    assert abs(sum(x * x for x in vectors[0]) - 1.0) < 1e-9  # unit normalised
    retrieval.embed_texts(['dish doc'], 'RETRIEVAL_DOCUMENT', client=client)
    assert client.calls[1][2].task_type == 'RETRIEVAL_DOCUMENT'
    with pytest.raises(ValueError):  # wrong dimension from the API is rejected
        retrieval.embed_texts(['x'], 'RETRIEVAL_QUERY',
                              client=FakeEmbeddingClient(dimensions=384))


class _FakeConnection:
    def __enter__(self):
        return object()

    def __exit__(self, *args):
        return False


class FakePgEngine:
    dialect = SimpleNamespace(name='postgresql')

    def connect(self):
        return _FakeConnection()


def _candidates():
    d = {'name': 'Paneer Tikka', 'search_text': 'Paneer Tikka. North Indian. veg.'}
    r = {'name': 'Tandoori Hub', 'cuisine': 'North Indian'}
    return {'A': (d, r)}


def test_hybrid_falls_back_when_embedding_fails(monkeypatch):
    monkeypatch.setenv('RAG_MODE', 'hybrid')
    monkeypatch.setenv('GOOGLE_API_KEY', 'test-key')
    monkeypatch.setattr(retrieval, 'postgres_keyword_rank', lambda *a: ['A'])
    def boom(*a):
        raise RuntimeError('embedding API down')
    monkeypatch.setattr(retrieval, 'postgres_vector_rank', boom)
    assert retrieval.rank('paneer', _candidates(), FakePgEngine()) == {'A': 1/61}


def test_hybrid_without_key_uses_keyword(monkeypatch):
    monkeypatch.setenv('RAG_MODE', 'hybrid')
    monkeypatch.delenv('GOOGLE_API_KEY', raising=False)
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.setattr(retrieval, 'postgres_keyword_rank', lambda *a: ['A'])
    monkeypatch.setattr(retrieval, 'postgres_vector_rank',
                        lambda *a: pytest.fail('no key must not embed'))
    assert retrieval.rank('paneer', _candidates(), FakePgEngine()) == {'A': 1/61}


def test_hybrid_vector_results_cannot_break_hard_filters(monkeypatch):
    # Candidates arrive pre-filtered (diet/allergen/budget/open/city in the
    # service layer); even if vector search returned an ineligible dish id,
    # rank() intersects with eligible IDs, so it can never surface.
    monkeypatch.setenv('RAG_MODE', 'hybrid')
    monkeypatch.setenv('GOOGLE_API_KEY', 'test-key')
    monkeypatch.setattr(retrieval, 'postgres_keyword_rank', lambda *a: [])
    monkeypatch.setattr(retrieval, 'postgres_vector_rank',
                        lambda *a: ['INELIGIBLE', 'A'])
    result = retrieval.rank('something comforting', _candidates(), FakePgEngine())
    assert set(result) == {'A'}


def test_embeddings_table_recreated_on_dimension_change():
    for existing, recreated in [('vector(384)', True), ('vector(768)', False),
                                (None, False)]:
        statements = []
        conn = SimpleNamespace(
            exec_driver_sql=statements.append,
            execute=lambda sql, e=existing: SimpleNamespace(scalar=lambda: e))
        assert retrieval.ensure_embeddings_table(conn) is recreated
        assert any('vector(768)' in s for s in statements)
        assert any(s.startswith('DROP TABLE') for s in statements) is recreated


def test_synonym_ranking_chicken_biryani_and_dessert():
    r = {'name': 'Hub', 'cuisine': 'North Indian'}
    def dish(name):
        return {'name': name, 'search_text': f'{name}. North Indian. nonveg.'}
    candidates = {
        'A': (dish('Butter Chicken'), r),
        'B': (dish('Hyderabadi Chicken Biryani'), r),
        'C': (dish('Gulab Jamun'), r),
        'D': (dish('Dal Makhani'), r),
    }
    assert retrieval.keyword_rank('chicken biryani', candidates)[0] == 'B'
    assert retrieval.keyword_rank('a dessert', candidates) == ['C']
    assert retrieval.keyword_rank('kuch meetha', candidates) == ['C']


def test_search_surfaces_blocked_allergen_reason():
    u = user(diet='veg', allergens=['soy'], city='Delhi', budget=1000)
    result = service.search_restaurants(u, query='chinese food', limit=10)
    assert validate_output('search_restaurants', result) == result
    blocked = result.get('blocked_matches') or []
    assert blocked and any('contains your allergen: soy' in b['reason']
                           for b in blocked)
    # Blocked dishes are explained, never recommended.
    recommended = {d['name'] for r in result['restaurants']
                   for d in r['recommended_dishes']}
    assert not ({b['name'] for b in blocked} & recommended)


def test_search_dessert_and_chicken_biryani_synonyms_live_catalog():
    u = user(diet='veg', allergens=['tree_nut'], city='Delhi', budget=150)
    result = service.search_restaurants(u, query='dessert', max_price=150)
    names = [d['name'] for r in result['restaurants']
             for d in r['recommended_dishes']]
    assert names and all(n.split(' (')[0] in {
        'Gulab Jamun', 'Fruit Custard', 'Peanut Chikki'} for n in names)
    u2 = user(diet='nonveg', allergens=[], city='Hyderabad', budget=1000)
    result2 = service.search_restaurants(u2, query='chicken biryani')
    names2 = [d['name'] for r in result2['restaurants']
              for d in r['recommended_dishes']]
    assert names2 and names2[0].startswith('Hyderabadi Chicken Biryani')


def test_tasty_browsing_returns_diverse_options_under_200():
    # Regression: "tasty" is not a menu term, so it matched zero dishes and
    # the user got a text list of repeated Pani Puri variants, no cards.
    u = user(diet='veg', allergens=['peanut'], city='Delhi', budget=500)
    result = service.search_restaurants(
        u, query='something tasty', max_price=200, limit=12)
    assert validate_output('search_restaurants', result) == result
    dishes = [d for r in result['restaurants']
              for d in r['recommended_dishes']]
    assert len(dishes) >= 6
    assert all(d['price'] <= 200 for d in dishes)
    bases = [d['name'].split(' (')[0] for d in dishes]
    assert len(set(bases)) >= 5
    # No restaurant recommends the same base dish twice.
    for r in result['restaurants']:
        names = [d['name'].split(' (')[0]
                 for d in r['recommended_dishes']]
        assert len(names) == len(set(names))


def test_protein_and_jain_search_return_real_variety():
    u = user(diet='veg', allergens=['peanut', 'dairy'], city='Delhi',
             budget=500)
    protein = service.search_restaurants(u, query='protein', limit=30)
    dishes = [d for r in protein['restaurants']
              for d in r['recommended_dishes']]
    bases = {}
    for d in dishes:
        bases.setdefault(d['name'].split(' (')[0], d)
    top = sorted(bases.values(), key=lambda d: -d['protein_g'])[:6]
    assert top[0]['protein_g'] >= 20
    assert all(d['protein_g'] >= 12 for d in top)

    jain = service.search_restaurants(u, query='jain', limit=30)
    jain_bases = {d['name'].split(' (')[0]
                  for r in jain['restaurants']
                  for d in r['recommended_dishes'] if d['jain_friendly']}
    assert {'Quinoa Salad', 'Millet Khichdi', 'Sprouts Chaat',
            'Jeera Rice'} <= jain_bases
