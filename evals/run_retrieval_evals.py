"""Small retrieval-only benchmark, NOT the official end-to-end intent evaluator.

Labels are explicit name matches on the real catalog, not semantic relevance
judgments. Default: isolated SQLite keyword baseline; --postgres uses configured
DATABASE_URL and fails if hybrid vectors are unavailable instead of masking it.
"""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time
from statistics import mean, median

CASES = [
    ('Chennai', 'crispy dosa', 'dosa'),
    ('Mumbai', 'paneer', 'paneer'),
    ('Bengaluru', 'idli breakfast', 'idli'),
    ('Chennai', 'idli sambar', 'idli'),
    ('Hyderabad', 'vegetarian biryani', 'biryani'),
    ('Pune', 'chilli paneer', 'chilli paneer'),
    ('Delhi', 'dal', 'dal'),
    ('Bengaluru', 'vada', 'vada'),
    ('Mumbai', 'veg manchurian', 'manchurian'),
    ('Pune', 'masala dosa', 'masala dosa'),
]


def run(postgres):
    from backend.app import retrieval, service, guardrails
    if postgres:
        if service.store.engine.dialect.name != 'postgresql':
            raise SystemExit('--postgres requires a PostgreSQL DATABASE_URL')
        # Explicit preflight: no silent keyword-only benchmark under hybrid label.
        with service.store.engine.connect() as conn:
            from sqlalchemy import text
            coverage = conn.execute(text('SELECT count(*) FROM twiggy_dish_embeddings WHERE model=:model'), {'model': retrieval.MODEL}).scalar_one()
            if coverage != len(service.store.dishes):
                raise SystemExit('Embedding count mismatch; regenerate embeddings')
            sample = service.store.dishes[0]
            pair = (sample, service.store.r_by_id[sample['restaurant_id']])
            retrieval.postgres_vector_rank(conn, sample['name'], {sample['id']: pair})
    cases = []
    violations = 0
    for city, query, expected in CASES:
        profile = {'city': city, 'diet': 'veg', 'allergens': ['peanut'], 'budget': 500}
        # Verify label is actually available for this user in the supplied catalog.
        assert any(expected in d['name'].casefold() and d['price'] <= profile['budget'] and
                   service.store.r_by_id[d['restaurant_id']]['city'] == city and
                   guardrails.check_dish_for_user(profile, service.store.r_by_id[d['restaurant_id']], d)[0]
                   for d in service.store.dishes), (city, expected)
        t = time.perf_counter()
        restaurants = service.search_restaurants(profile, query=query, limit=5)['restaurants']
        ms = (time.perf_counter()-t)*1000
        first = None
        for pos, r in enumerate(restaurants, 1):
            for d in r['recommended_dishes']:
                if not guardrails.check_dish_for_user(profile, r, d)[0] or d['price'] > profile['budget'] or r['city'] != city:
                    violations += 1
                if expected in d['name'].casefold() and first is None:
                    first = pos
        cases.append({'city': city, 'query': query, 'expected_name_contains': expected,
                      'first_matching_restaurant_rank': first, 'latency_ms': round(ms,2)})
    return {'mode': 'hybrid (PostgreSQL)' if postgres else 'keyword (SQLite)', 'case_count': len(cases),
            'restaurant_hit_at_5': mean(c['first_matching_restaurant_rank'] is not None for c in cases),
            'mean_reciprocal_restaurant_rank_at_5': mean(1/c['first_matching_restaurant_rank'] if c['first_matching_restaurant_rank'] else 0 for c in cases),
            'recommendation_guardrail_violations': violations, 'median_latency_ms': median(c['latency_ms'] for c in cases), 'cases': cases}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--postgres', action='store_true')
    p.add_argument('--output', type=Path)
    args = p.parse_args()
    if args.postgres:
        os.environ['RAG_MODE'] = 'hybrid'
        os.environ['RAG_STRICT'] = '1'
        result = run(True)
    else:
        with tempfile.TemporaryDirectory() as folder:
            os.environ['DATABASE_URL'] = 'sqlite:///' + str(Path(folder)/'retrieval.db')
            os.environ['RAG_MODE'] = 'keyword'
            result = run(False)
    report = json.dumps(result, indent=2)
    print(report)
    if args.output:
        args.output.write_text(report+'\n')


if __name__ == '__main__':
    main()
