"""Rank eligible catalog rows; this module cannot mutate carts or orders.

SQLite: deterministic keyword baseline. PostgreSQL: native FTS, plus optional
pgvector exact cosine search over the same eligible IDs. Hybrid is explicit
opt-in (RAG_MODE=hybrid) and uses the hosted Gemini embedding API, so no
embedding model is loaded in this process (Render free tier is 512 MB).
Any embedding failure degrades to keyword/FTS; search never breaks.
"""
import hashlib
import logging
import math
import os
import re
from functools import lru_cache
from collections import defaultdict
from sqlalchemy import text, bindparam

MODEL = 'gemini-embedding-001'
DIMENSIONS = 768
RRF_K = 60
STOP = frozenset('a an and are for i in is it me of on or please some something the to want with'.split())
# Obvious catalog synonyms: trigger phrase -> base dish names it means.
# Hard filters run before ranking, so a synonym can never surface a dish
# the user's diet/allergens/budget already excluded.
SYNONYMS = {
    'chicken biryani': ('Hyderabadi Chicken Biryani',),
    'dessert': ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
                'Fruit Custard', 'Peanut Chikki'),
    'sweet': ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
              'Fruit Custard', 'Peanut Chikki'),
    'meetha': ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
               'Fruit Custard', 'Peanut Chikki'),
    'mithaas': ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
                'Fruit Custard', 'Peanut Chikki'),
    'mithai': ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
               'Fruit Custard', 'Peanut Chikki'),
    'methai': ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
               'Fruit Custard', 'Peanut Chikki'),
    'meethai': ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
                'Fruit Custard', 'Peanut Chikki'),
    'chinese': ('Chilli Paneer', 'Veg Hakka Noodles', 'Veg Manchurian',
                'Schezwan Fried Rice', 'Kung Pao Chicken',
                'Egg Fried Rice'),
    'spicy': ('Pav Bhaji', 'Vada Pav', 'Pani Puri', 'Bhel Puri',
              'Chicken Kathi Roll', 'Dabeli', 'Schezwan Fried Rice',
              'Chilli Paneer', 'Chettinad Chicken', 'Kadai Paneer',
              'Mysore Masala Dosa', 'Kung Pao Chicken', 'Veg Manchurian',
              'Sprouts Chaat', 'Chole Bhature'),
    'spiecy': ('Pav Bhaji', 'Vada Pav', 'Pani Puri', 'Bhel Puri',
               'Chicken Kathi Roll', 'Dabeli', 'Schezwan Fried Rice',
               'Chilli Paneer', 'Veg Manchurian', 'Sprouts Chaat'),
    'spicey': ('Pav Bhaji', 'Vada Pav', 'Pani Puri', 'Bhel Puri',
               'Chicken Kathi Roll', 'Dabeli', 'Schezwan Fried Rice',
               'Chilli Paneer', 'Veg Manchurian', 'Sprouts Chaat'),
    'teekha': ('Pav Bhaji', 'Vada Pav', 'Pani Puri', 'Bhel Puri',
               'Chicken Kathi Roll', 'Dabeli', 'Schezwan Fried Rice',
               'Chilli Paneer', 'Veg Manchurian', 'Sprouts Chaat'),
    'masaledar': ('Pav Bhaji', 'Vada Pav', 'Pani Puri', 'Bhel Puri',
                  'Chicken Kathi Roll', 'Dabeli', 'Schezwan Fried Rice',
                  'Chilli Paneer', 'Veg Manchurian', 'Sprouts Chaat'),
    'chatpata': ('Pani Puri', 'Bhel Puri', 'Sprouts Chaat', 'Vada Pav',
                 'Pav Bhaji', 'Dabeli'),
    'breakfast': ('Idli Sambar', 'Masala Dosa', 'Rava Upma',
                  'Aloo Paratha', 'Medu Vada'),
    'healthy': ('Quinoa Salad', 'Sprouts Chaat', 'Millet Khichdi',
                'Grilled Chicken Bowl', 'Paneer Tikka Salad'),
    'light': ('Quinoa Salad', 'Sprouts Chaat', 'Millet Khichdi',
              'Idli Sambar', 'Paneer Tikka Salad'),
    # Browsing words mean "show popular variety", not a literal menu term.
    # Without these, "something tasty" matched zero dishes and the agent
    # either clarified or fell back to one repeated chaat dish.
    'tasty': ('Pav Bhaji', 'Pani Puri', 'Chole Bhature',
              'Paneer Butter Masala', 'Masala Dosa', 'Bhel Puri',
              'Vada Pav', 'Dal Makhani', 'Gulab Jamun', 'Jeera Rice',
              'Schezwan Fried Rice', 'Veg Hakka Noodles', 'Veg Manchurian',
              'Sprouts Chaat', 'Millet Khichdi', 'Quinoa Salad',
              'Idli Sambar', 'Medu Vada', 'Rava Upma', 'Lemon Rice',
              'Dabeli', 'Fruit Custard', 'Rasmalai'),
    'yummy': ('Pav Bhaji', 'Pani Puri', 'Chole Bhature',
              'Paneer Butter Masala', 'Masala Dosa', 'Bhel Puri',
              'Vada Pav', 'Dal Makhani', 'Gulab Jamun', 'Jeera Rice',
              'Schezwan Fried Rice', 'Veg Hakka Noodles', 'Veg Manchurian',
              'Sprouts Chaat', 'Millet Khichdi', 'Quinoa Salad',
              'Idli Sambar', 'Medu Vada', 'Rava Upma', 'Lemon Rice',
              'Dabeli', 'Fruit Custard', 'Rasmalai'),
    'popular': ('Pav Bhaji', 'Pani Puri', 'Chole Bhature',
                'Paneer Butter Masala', 'Masala Dosa', 'Bhel Puri',
                'Vada Pav', 'Dal Makhani', 'Gulab Jamun', 'Jeera Rice',
                'Schezwan Fried Rice', 'Veg Hakka Noodles',
                'Veg Manchurian', 'Sprouts Chaat', 'Millet Khichdi',
                'Quinoa Salad', 'Idli Sambar', 'Medu Vada', 'Rava Upma',
                'Lemon Rice', 'Dabeli', 'Fruit Custard', 'Rasmalai'),
    'best': ('Pav Bhaji', 'Pani Puri', 'Chole Bhature',
             'Paneer Butter Masala', 'Masala Dosa', 'Bhel Puri',
             'Vada Pav', 'Dal Makhani', 'Gulab Jamun', 'Jeera Rice',
             'Schezwan Fried Rice', 'Veg Hakka Noodles', 'Veg Manchurian',
             'Sprouts Chaat', 'Millet Khichdi', 'Quinoa Salad',
             'Idli Sambar', 'Medu Vada', 'Rava Upma', 'Lemon Rice',
             'Dabeli', 'Fruit Custard', 'Rasmalai'),
    'protein': ('Grilled Chicken Bowl', 'Chettinad Chicken',
                'Butter Chicken', 'Kung Pao Chicken', 'Rogan Josh',
                'Hyderabadi Chicken Biryani', 'Fish Fry', 'Crab Masala',
                'Prawn Curry', 'Mutton Biryani', 'Chicken Kathi Roll',
                'Veg Thali', 'Paneer Tikka Salad', 'Kadai Paneer',
                'Chilli Paneer', 'Paneer Butter Masala', 'Egg Biryani',
                'Paneer Biryani', 'Chole Bhature'),
    'low calorie': ('Sprouts Chaat', 'Pani Puri', 'Idli Sambar',
                    'Aloo Paratha', 'Bhel Puri', 'Medu Vada',
                    'Paneer Tikka Salad', 'Rava Upma', 'Dabeli',
                    'Quinoa Salad', 'Lemon Rice', 'Vada Pav',
                    'Jeera Rice', 'Crab Masala', 'Prawn Curry',
                    'Millet Khichdi', 'Dal Makhani', 'Fish Fry'),
    'south indian': ('Idli Sambar', 'Masala Dosa', 'Mysore Masala Dosa',
                     'Rava Upma', 'Medu Vada', 'Lemon Rice',
                     'Chettinad Chicken'),
    'north indian': ('Paneer Butter Masala', 'Dal Makhani',
                     'Chole Bhature', 'Aloo Paratha', 'Jeera Rice',
                     'Butter Chicken', 'Kadai Paneer', 'Rogan Josh'),
    'continental': ('Grilled Chicken Bowl', 'Quinoa Salad',
                    'Paneer Tikka Salad'),
    'jain': ('Quinoa Salad', 'Millet Khichdi', 'Sprouts Chaat',
             'Jeera Rice', 'Fruit Custard', 'Rasmalai',
             'Paneer Butter Masala', 'Peanut Chikki'),
}

# Hinglish/typo spellings mean the canonical category, nothing else.
for _alias, _canonical in (
        ('helthy', 'healthy'), ('sehatmand', 'healthy'),
        ('lite', 'light'), ('halka', 'light'), ('halki', 'light'),
        ('brekfast', 'breakfast'), ('nashta', 'breakfast'),
        ('naashta', 'breakfast'), ('chainese', 'chinese'),
        ('chines', 'chinese'), ('protien', 'protein'),
        ('low calori', 'low calorie'), ('kam calorie', 'low calorie'),
        ('methaa', 'sweet'), ('meethaa', 'sweet'), ('mitha', 'sweet'),
        ('southindian', 'south indian'),
        ('northindian', 'north indian'),
        ('contimental', 'continental')):
    SYNONYMS[_alias] = SYNONYMS[_canonical]


def synonym_targets(query):
    q = query.casefold()
    return {name.casefold() for trigger, names in SYNONYMS.items()
            if trigger in q for name in names}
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
    targets = synonym_targets(q)
    scores = []
    for i, (d, r) in candidates.items():
        name, rest = d['name'].casefold(), r['name'].casefold()
        exact = q in (name, rest, r['cuisine'].casefold())
        phrase = q in name or q in rest or q in r['cuisine'].casefold()
        synonym = name.split(' (')[0] in targets
        overlap = len(words & tokens(document(d, r)))
        if phrase or overlap or synonym:
            scores.append((i, (int(exact), int(synonym), int(phrase),
                               overlap / len(words))))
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


def _api_key():
    return os.getenv('GOOGLE_API_KEY', '').strip() or os.getenv('GEMINI_API_KEY', '').strip()


@lru_cache(maxsize=1)
def embedding_client():
    key = _api_key()
    if not key:
        raise RuntimeError('GOOGLE_API_KEY is not set; embeddings unavailable')
    from google import genai
    return genai.Client(api_key=key)


def embed_texts(texts, task_type, client=None):
    """Embed texts with the Gemini API; returns unit-normalised vectors.

    task_type is RETRIEVAL_DOCUMENT for catalog dishes and RETRIEVAL_QUERY
    for the user's search words, same model and dimensionality both sides.
    Truncated dimensions are not unit length, hence the normalisation.
    """
    from google.genai import types
    client = client or embedding_client()
    result = client.models.embed_content(
        model=MODEL, contents=list(texts),
        config=types.EmbedContentConfig(
            task_type=task_type, output_dimensionality=DIMENSIONS))
    vectors = []
    for embedding in result.embeddings:
        values = [float(x) for x in embedding.values]
        if len(values) != DIMENSIONS or not all(math.isfinite(x) for x in values):
            raise ValueError(f'Embedding dimension {len(values)} != {DIMENSIONS}')
        norm = math.sqrt(sum(x * x for x in values))
        if not norm:
            raise ValueError('Empty embedding')
        vectors.append([x / norm for x in values])
    if len(vectors) != len(texts):
        raise ValueError('Embedding count does not match input count')
    return vectors


def encode(texts, task_type='RETRIEVAL_QUERY', client=None):
    return embed_texts(texts, task_type, client=client)


def ensure_embeddings_table(conn):
    """Create the pgvector table; recreate it if an old dimension remains.

    Migration-safe for the MiniLM 384 -> Gemini 768 swap: embeddings are a
    rebuildable index, so a dimension mismatch drops and recreates the table
    rather than failing every insert. Returns True if it recreated.
    """
    conn.exec_driver_sql('CREATE EXTENSION IF NOT EXISTS vector')
    existing = conn.execute(text("""
        SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        WHERE c.relname = 'twiggy_dish_embeddings' AND a.attname = 'embedding'
          AND NOT a.attisdropped""")).scalar()
    recreated = bool(existing) and existing != f'vector({DIMENSIONS})'
    if recreated:
        logger.warning('Embeddings table is %s, recreating as vector(%d)',
                       existing, DIMENSIONS)
        conn.exec_driver_sql('DROP TABLE twiggy_dish_embeddings')
    conn.exec_driver_sql(
        'CREATE TABLE IF NOT EXISTS twiggy_dish_embeddings ('
        'dish_id varchar PRIMARY KEY REFERENCES dishes(id) ON DELETE CASCADE, '
        'model text NOT NULL, text_hash varchar(64) NOT NULL, '
        f'embedding vector({DIMENSIONS}) NOT NULL)')
    return recreated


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
    if (engine.dialect.name == 'postgresql'
            and os.getenv('RAG_MODE', 'keyword') in ('fts', 'hybrid')):
        try:
            with engine.connect() as conn:
                fts = postgres_keyword_rank(conn, query, candidates)
        except Exception:
            if os.getenv('RAG_STRICT') == '1':
                raise
            logger.warning('Postgres FTS unavailable; using keyword ranking', exc_info=True)
            fts = []
        # Native FTS plus stable exact/phrase priority from structured fields.
        # Keep exact phrase matches first, then use native FTS ordering.
        q = query.casefold().strip()
        phrase = [i for i in lexical if any(q in v.casefold() for v in (
            candidates[i][0]['name'], candidates[i][1]['name'], candidates[i][1]['cuisine']))]
        lexical = list(dict.fromkeys(phrase + fts + lexical))
    dense = []
    if (os.getenv('RAG_MODE', 'keyword') == 'hybrid'
            and engine.dialect.name == 'postgresql' and not _api_key()):
        logger.warning('Hybrid mode needs GOOGLE_API_KEY; using keyword retrieval')
    elif os.getenv('RAG_MODE', 'keyword') == 'hybrid' and engine.dialect.name == 'postgresql':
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
