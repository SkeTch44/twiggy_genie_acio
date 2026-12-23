"""Rank eligible catalog rows; this module cannot mutate carts or orders.

SQLite: deterministic keyword baseline. PostgreSQL: native FTS, plus optional
pgvector exact cosine search over the same eligible IDs. Hybrid is explicit opt-in.
"""
import hashlib
import logging
import math
import os
import re
from functools import lru_cache
from collections import defaultdict
from sqlalchemy import text, bindparam

MODEL = 'sentence-transformers/all-MiniLM-L6-v2'
DIMENSIONS = 384
RRF_K = 60
STOP = frozenset('a an and are for i in is it me of on or please some something the to want with'.split())
logger = logging.getLogger(__name__)


def tokens(value):
    return set(re.findall(r'[^\W_]+', value.casefold())) - STOP


def document(dish, restaurant):
    # Only structured catalog fields, not restaurant descriptions or user content.
    return f"{dish['search_text']} Restaurant: {restaurant['name']}."


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def keyword_rank(query, candidates):
    q = query.casefold().strip()
    words = tokens(q)
    if not words:
        return []
    scores = []
    for i, (d, r) in candidates.items():
        name, rest = d['name'].casefold(), r['name'].casefold()
        exact = q in (name, rest, r['cuisine'].casefold())
        phrase = q in name or q in rest or q in r['cuisine'].casefold()
        overlap = len(words & tokens(document(d, r)))
        if phrase or overlap:
            scores.append((i, (int(exact), int(phrase), overlap / len(words))))
    return [i for i, _ in sorted(scores, key=lambda x: (*(-n for n in x[1]), x[0]))]


def reciprocal_rank_fusion(*rankings):
    scores = defaultdict(float)
    for ranking in rankings:
        for rank, item in enumerate(dict.fromkeys(ranking), 1):
            scores[item] += 1 / (RRF_K + rank)
    return dict(sorted(scores.items(), key=lambda x: (-x[1], x[0])))


def _ids_query(sql):
    return text(sql).bindparams(bindparam('ids', expanding=True))


def postgres_keyword_rank(conn, query, candidates):
    # Search names and curated text, never descriptions. Plain query input is
    # parsed by Postgres, not interpreted as SQL or tsquery operators.
    words = sorted(tokens(query))
    if not words:
        return []
    sql = _ids_query("""
        WITH docs AS (
          SELECT d.id, to_tsvector('simple', d.search_text || ' ' || r.name) AS doc
          FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
          WHERE d.id IN :ids
        ), q AS (SELECT to_tsquery('simple', :query) AS term)
        SELECT id FROM docs CROSS JOIN q WHERE doc @@ term
        ORDER BY ts_rank_cd(doc, term) DESC, id
    """)
    # tokens() strips punctuation including tsquery operators; bound parameter.
    return list(conn.execute(sql, {'ids': list(candidates), 'query': ' | '.join(words)}).scalars())


@lru_cache(maxsize=1)
def embedding_model():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(MODEL, device='cpu')


def encode(texts):
    return embedding_model().encode(texts, normalize_embeddings=True, show_progress_bar=False)


def vector_literal(values):
    values = [float(x) for x in values]
    if len(values) != DIMENSIONS or not all(math.isfinite(x) for x in values) or not any(values):
        raise ValueError('Invalid embedding')
    return '[' + ','.join(str(x) for x in values) + ']'


def postgres_vector_rank(conn, query, candidates):
    vec = vector_literal(encode([query])[0])
    sql = _ids_query("""
        SELECT dish_id, text_hash, 1 - (embedding <=> CAST(:vector AS vector)) AS similarity
        FROM twiggy_dish_embeddings WHERE dish_id IN :ids AND model = :model
        ORDER BY similarity DESC, dish_id
    """)
    threshold = float(os.getenv('RAG_MIN_SIMILARITY', '0.45'))
    if not 0 <= threshold <= 1:
        raise ValueError('RAG_MIN_SIMILARITY must be in [0,1]')
    out = []
    current = 0
    for row in conn.execute(sql, {'ids': list(candidates), 'model': MODEL, 'vector': vec}).mappings():
        i = row['dish_id']
        # Never use vectors built for outdated catalog text.
        if row['text_hash'] == fingerprint(document(*candidates[i])):
            current += 1
            if row['similarity'] >= threshold:
                out.append(i)
    if current < len(candidates):
        if os.getenv('RAG_STRICT') == '1':
            raise RuntimeError('Stale or missing embeddings; rebuild the index')
        logger.warning('Embedding coverage %d/%d; rebuild stale or missing vectors', current, len(candidates))
    return out


def rank(query, candidates, engine):
    """Return dish ID -> RRF score. Explicit hybrid failure degrades to keyword.

    The caller owns hard filters. Rankings are intersected with eligible IDs again.
    """
    if not candidates or not tokens(query):
        return {}
    lexical = keyword_rank(query, candidates)
    if engine.dialect.name == 'postgresql':
        with engine.connect() as conn:
            fts = postgres_keyword_rank(conn, query, candidates)
        # Native FTS plus stable exact/phrase priority from structured fields.
        # Keep exact phrase matches first, then use native FTS ordering.
        q = query.casefold().strip()
        phrase = [i for i in lexical if any(q in v.casefold() for v in (
            candidates[i][0]['name'], candidates[i][1]['name'], candidates[i][1]['cuisine']))]
        lexical = list(dict.fromkeys(phrase + fts + lexical))
    dense = []
    if os.getenv('RAG_MODE', 'keyword') == 'hybrid' and engine.dialect.name == 'postgresql':
        try:
            with engine.connect() as conn:
                dense = postgres_vector_rank(conn, query, candidates)
        except Exception:
            if os.getenv('RAG_STRICT') == '1':
                raise
            logger.warning('Hybrid vector retrieval unavailable; using keyword retrieval', exc_info=True)
    elif os.getenv('RAG_MODE', 'keyword') == 'hybrid':
        if os.getenv('RAG_STRICT') == '1':
            raise RuntimeError('Hybrid mode requires PostgreSQL')
        logger.warning('Hybrid mode requires PostgreSQL with pgvector; using keyword retrieval')
    return reciprocal_rank_fusion([i for i in lexical if i in candidates], [i for i in dense if i in candidates])
