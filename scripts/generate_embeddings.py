"""Build a pgvector index from the existing catalog. Run from repo root as module."""
from sqlalchemy import select, text
from backend.app import db, retrieval
from backend.app.seed import build_seed


def main():
    engine = db.make_engine()
    if engine.dialect.name != 'postgresql':
        raise SystemExit('Set DATABASE_URL to a PostgreSQL database with pgvector support.')
    db.initialize(engine, *build_seed())
    with engine.connect() as conn:
        restaurants = {r['id']: r for r in conn.execute(select(db.restaurants)).mappings()}
        docs = [(d['id'], retrieval.document(d, restaurants[d['restaurant_id']]))
                for d in conn.execute(select(db.dishes).order_by(db.dishes.c.id)).mappings()]
    # Identical documents share one encoder call; preserve each original dish ID.
    unique = list(dict.fromkeys(value for _, value in docs))
    vectors = dict(zip(unique, retrieval.encode(unique), strict=True))
    rows = [{'id': i, 'model': retrieval.MODEL, 'hash': retrieval.fingerprint(value),
             'vec': retrieval.vector_literal(vectors[value])} for i, value in docs]
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE EXTENSION IF NOT EXISTS vector')
        conn.exec_driver_sql('''CREATE TABLE IF NOT EXISTS twiggy_dish_embeddings (
          dish_id varchar PRIMARY KEY REFERENCES dishes(id) ON DELETE CASCADE,
          model text NOT NULL, text_hash varchar(64) NOT NULL, embedding vector(384) NOT NULL
        )''')
        conn.execute(text('''INSERT INTO twiggy_dish_embeddings (dish_id, model, text_hash, embedding)
          VALUES (:id, :model, :hash, CAST(:vec AS vector)) ON CONFLICT (dish_id) DO UPDATE
          SET model=excluded.model, text_hash=excluded.text_hash, embedding=excluded.embedding'''), rows)
    print(f'Indexed {len(rows)} dishes using {len(unique)} distinct documents; model={retrieval.MODEL}')


if __name__ == '__main__':
    main()
