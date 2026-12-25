"""Build the pgvector index with the Gemini embedding API.

Run from repo root as a module against PostgreSQL (Supabase) with
GOOGLE_API_KEY set. Dishes are embedded as RETRIEVAL_DOCUMENT with
gemini-embedding-001 at 768 dimensions; identical documents share one
embedding. Work is committed batch by batch and already-indexed documents
(same model + text hash) are skipped, so an interrupted or quota-limited
run resumes where it stopped instead of starting over.

Free-tier pacing (100 RPM / 30k TPM / 1,000 RPD): batches are throttled by
estimated tokens and request rate, and 429s retry with backoff. A full
catalogue is ~2.5k unique documents, so expect quota to stretch a first
build across more than one window; resume makes that safe.
"""
import argparse
import os
import time

from sqlalchemy import select, text

from backend.app import db, retrieval
from backend.app.seed import build_seed

BATCH = int(os.getenv('EMBED_BATCH', '20'))
MAX_RETRIES = int(os.getenv('EMBED_MAX_RETRIES', '5'))
# Stay under the free-tier ceilings with headroom.
MAX_RPM = 90
MAX_TPM = 27_000


def _est_tokens(texts):
    return sum(max(1, len(t) // 4) for t in texts)


def embed_batch(texts, client=None):
    """Embed one batch, retrying 429/5xx with exponential backoff."""
    delay = 5.0
    for attempt in range(MAX_RETRIES + 1):
        try:
            return retrieval.embed_texts(texts, 'RETRIEVAL_DOCUMENT', client=client)
        except Exception as exc:
            status = getattr(exc, 'code', None) or getattr(exc, 'status_code', None)
            retryable = status in (429, 500, 502, 503) or '429' in str(exc)
            if not retryable or attempt == MAX_RETRIES:
                raise
            wait = delay
            headers = getattr(getattr(exc, 'response', None), 'headers', {}) or {}
            retry_after = headers.get('retry-after') or headers.get('Retry-After')
            if retry_after:
                try:
                    wait = max(wait, float(retry_after))
                except ValueError:
                    pass
            print(f'Embedding batch rate-limited/unavailable; retry '
                  f'{attempt + 1}/{MAX_RETRIES} in {wait:.0f}s')
            time.sleep(wait)
            delay = min(delay * 2, 120.0)


def pace(texts, started):
    """Sleep so batch starts respect RPM and TPM ceilings."""
    elapsed = time.monotonic() - started
    by_rate = 60.0 / MAX_RPM
    by_tokens = _est_tokens(texts) / MAX_TPM * 60.0
    wait = max(by_rate, by_tokens) - elapsed
    if wait > 0:
        time.sleep(wait)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int, default=None,
                        help='only embed this many unique documents (smoke run)')
    args = parser.parse_args()

    if not retrieval._api_key():
        raise SystemExit('Set GOOGLE_API_KEY to embed with the Gemini API.')
    engine = db.make_engine()
    if engine.dialect.name != 'postgresql':
        raise SystemExit('Set DATABASE_URL to a PostgreSQL database with pgvector support.')
    db.initialize(engine, *build_seed())
    with engine.connect() as conn:
        restaurants = {r['id']: r for r in conn.execute(select(db.restaurants)).mappings()}
        docs = [(d['id'], retrieval.document(d, restaurants[d['restaurant_id']]))
                for d in conn.execute(select(db.dishes).order_by(db.dishes.c.id)).mappings()]

    with engine.begin() as conn:
        recreated = retrieval.ensure_embeddings_table(conn)
        existing = {} if recreated else {
            row['dish_id']: row['text_hash'] for row in conn.execute(text(
                'SELECT dish_id, text_hash FROM twiggy_dish_embeddings '
                'WHERE model = :model'), {'model': retrieval.MODEL}).mappings()}

    # Resume: skip dishes already indexed for the current document text.
    pending = [(i, doc) for i, doc in docs
               if existing.get(i) != retrieval.fingerprint(doc)]
    unique = list(dict.fromkeys(doc for _, doc in pending))
    if args.limit:
        unique = unique[:args.limit]
        keep = set(unique)
        pending = [(i, doc) for i, doc in pending if doc in keep]
    print(f'{len(docs)} dishes, {len(docs) - len(pending)} already indexed, '
          f'{len(unique)} unique documents to embed '
          f'({retrieval.MODEL}, {retrieval.DIMENSIONS} dims)')

    by_doc = {}
    for dish_id, doc in pending:
        by_doc.setdefault(doc, []).append(dish_id)

    done = 0
    for start in range(0, len(unique), BATCH):
        batch = unique[start:start + BATCH]
        began = time.monotonic()
        vectors = embed_batch(batch)
        rows = [{'id': dish_id, 'model': retrieval.MODEL,
                 'hash': retrieval.fingerprint(doc),
                 'vec': retrieval.vector_literal(vector)}
                for doc, vector in zip(batch, vectors, strict=True)
                for dish_id in by_doc[doc]]
        # Commit per batch: progress survives interruption and quota stops.
        with engine.begin() as conn:
            conn.execute(text(
                'INSERT INTO twiggy_dish_embeddings (dish_id, model, text_hash, embedding) '
                'VALUES (:id, :model, :hash, CAST(:vec AS vector)) '
                'ON CONFLICT (dish_id) DO UPDATE SET model=excluded.model, '
                'text_hash=excluded.text_hash, embedding=excluded.embedding'), rows)
        done += len(batch)
        print(f'Embedded {done}/{len(unique)} documents '
              f'({sum(len(by_doc[d]) for d in batch)} dish rows this batch)')
        if start + BATCH < len(unique):
            pace(batch, began)
    print(f'Done. Indexed dishes for {done} documents; model={retrieval.MODEL}')


if __name__ == '__main__':
    main()
