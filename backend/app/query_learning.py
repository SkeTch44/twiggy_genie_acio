"""Self-improving query understanding: learn from unclear queries so
the light LLM is called less over time (Rohan, 27 Dec).

Three layers, all scoped to how queries are phrased — never user
behaviour profiling, never PII, never address/payment turns:

1. Persistent improvement cache: normalized unclear query -> validated
   improved query. A repeat (or same normalized form) re-runs the
   deterministic router with ZERO LLM calls. Entries carry a version
   key; bump CACHE_VERSION when router/catalog changes materially and
   old entries simply stop matching. Bad entries can be invalidated.
2. Learning log: every LLM improvement recorded PII-stripped (no user
   id, no phone/pincode/email/name/address) with provider, latency and
   outcome (cards / reply / clarify / corrected / order_placed). This
   is the training signal and the metrics source.
3. Pattern mining -> promotion: token corrections mined from
   original->improved diffs (paneeer->paneer, banglur->bengaluru).
   A candidate auto-promotes into the deterministic dictionary ONLY
   when every gate passes: >= PROMOTION_MIN_SUCCESSES successful
   outcomes, success rate >= PROMOTION_MIN_SUCCESS_RATE, canonical form
   exists in catalog/city/category vocabulary, typo collides with no
   real word/dish, and neither side is a negation/allergen/diet token.
   Everything else stays a candidate. Promoted mappings are applied as
   token substitution before routing and can be removed again.
"""
import difflib
import hashlib
import logging
import re
import time
import uuid

from sqlalchemy import delete, func, select, update

from . import db, service

log = logging.getLogger(__name__)

CACHE_VERSION = 'v1'
PROMOTION_MIN_SUCCESSES = 3
PROMOTION_MIN_SUCCESS_RATE = 0.8

# Words a learned mapping may never touch: guardrail vocabulary stays
# owned by deterministic code, learning can never override it.
_UNTOUCHABLE = (
    set(service._NEGATION_TOKENS) | set(service._ALLERGEN_WORDS)
    | {'veg', 'jain', 'eggetarian', 'nonveg', 'vegetarian',
       'address', 'phone', 'payment', 'order', 'confirm', 'cancel'})
# Ingredient words (paneer, onion) are learnable canonicals — learning
# onoin->onion only makes exclusion detection stronger. Allergens and
# negations above are never learnable on either side.
# Common real words a typo candidate must not collide with.
_COMMON_WORDS = frozenset(
    'the and for with without want need give show tell please food '
    'khana chahiye mujhe kuch accha hai nahi dost friend she her '
    'this that what when where under above below tasty yummy '
    'something anything order ordering eat eating hungry craving '
    'options option dish dishes restaurant menu today tomorrow'.split())


def strip_pii(message, profile_name=None):
    """Remove anything personal before a query is stored/learned.

    Phone/pincode/email/house-number patterns and the user's own name
    never enter the learning store. Budget numbers stay — they are
    query signal, not identity."""
    text = ' ' + (message or '') + ' '
    text = re.sub(r'[\w.+-]+@[\w-]+\.[\w.]+', ' ', text)
    text = re.sub(r'\+?\d[\d\s-]{8,}\d', ' ', text)  # phone-like runs
    text = re.sub(r'\b\d{6}\b', ' ', text)             # pincode
    text = re.sub(r'\b\d{1,4}\s*/\s*\d{1,4}\b', ' ', text)  # house no.
    text = re.sub(r'\b(?:mera naam|my name is|name is|naam)\s+\w+',
                  ' ', text, flags=re.I)
    if profile_name:
        for part in str(profile_name).split():
            if len(part) > 2:
                text = re.sub(rf'\b{re.escape(part)}\b', ' ', text,
                              flags=re.I)
    return ' '.join(text.split())


def normalize_query(message, profile_name=None):
    """Cache key form: PII-stripped, casefolded, punctuation-free,
    known misspellings/city aliases canonicalized, so surface variants
    of the same unclear query share one cache entry."""
    text = strip_pii(message, profile_name).casefold()
    text = text.replace("don't", 'dont')
    tokens = re.findall(r'[a-z0-9]+', text)
    normalized = []
    for token in tokens:
        token = service._DISH_MISSPELLINGS.get(token, token)
        token = service._CITY_ALIASES.get(token, token).casefold()
        normalized.append(token)
    return ' '.join(normalized)


def _cache_key(normalized):
    return hashlib.sha256(
        f'{CACHE_VERSION}:{normalized}'.encode()).hexdigest()


def _ensure_tables(engine):
    db.metadata.create_all(engine, tables=[
        db.query_improvements, db.query_learning_log,
        db.learned_mappings, db.query_counters])


def bump_counter(engine, name, amount=1):
    try:
        _ensure_tables(engine)
        with engine.begin() as conn:
            row = conn.execute(select(db.query_counters.c.value).where(
                db.query_counters.c.name == name)).scalar()
            if row is None:
                conn.execute(db.query_counters.insert().values(
                    name=name, value=amount))
            else:
                conn.execute(update(db.query_counters).where(
                    db.query_counters.c.name == name).values(
                    value=row + amount))
    except Exception:
        log.warning('Query counter bump failed', exc_info=True)


def cache_lookup(engine, message, profile_name=None):
    """Validated improved query for a repeat unclear query, or None.
    Re-validated on every hit, so a stale/bad entry can never act."""
    try:
        _ensure_tables(engine)
        normalized = normalize_query(message, profile_name)
        if not normalized:
            return None
        with engine.begin() as conn:
            row = conn.execute(select(db.query_improvements).where(
                db.query_improvements.c.cache_key
                == _cache_key(normalized))).mappings().first()
            if not row or row['version'] != CACHE_VERSION:
                return None
            improved = service.validate_rewrite(
                message, row['improved_query'])
            if not improved:
                # Entry no longer validates (router/catalog moved):
                # drop it instead of acting on it.
                conn.execute(delete(db.query_improvements).where(
                    db.query_improvements.c.cache_key
                    == row['cache_key']))
                return None
            conn.execute(update(db.query_improvements).where(
                db.query_improvements.c.cache_key
                == row['cache_key']).values(
                hits=row['hits'] + 1, updated_at=time.time()))
        bump_counter(engine, 'cache_hits')
        return {'improved_query': improved,
                'route_intent': row['route_intent'],
                'route_kind': row['route_kind']}
    except Exception:
        log.warning('Query cache lookup failed', exc_info=True)
        return None


def invalidate_cache(engine, message=None, profile_name=None):
    """Remove one bad entry, or the whole cache when message is None."""
    _ensure_tables(engine)
    with engine.begin() as conn:
        if message is None:
            result = conn.execute(delete(db.query_improvements))
        else:
            result = conn.execute(delete(db.query_improvements).where(
                db.query_improvements.c.cache_key == _cache_key(
                    normalize_query(message, profile_name))))
        return result.rowcount


def _vocabulary():
    """Canonical forms a learned mapping may point at, by kind."""
    dish_words = {word for dish in service.store.dishes
                  for word in service._base_name(
                      dish['name']).casefold().split()}
    city_words = {city.casefold() for city in service._CITIES}
    category_words = {word for name, _ in service._CATEGORIES
                      for word in name.split()} | {'tasty'}
    return {'dish': dish_words, 'city': city_words,
            'category': category_words}


def mine_pairs(original, improved):
    """Token-level corrections from an original->improved diff that
    pass every safety gate. Returns [(typo, canonical, kind)]."""
    orig = service._tokens(original)
    new = service._tokens(improved)
    vocab = _vocabulary()
    all_vocab = set().union(*vocab.values())
    pairs = []
    matcher = difflib.SequenceMatcher(a=orig, b=new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != 'replace' or (i2 - i1) != 1 or (j2 - j1) != 1:
            continue
        typo, canonical = orig[i1], new[j1]
        kind = next((k for k, words in vocab.items()
                     if canonical in words), None)
        if not kind:
            continue  # canonical must exist in catalog/city/category
        if typo in all_vocab or typo in _COMMON_WORDS:
            continue  # collides with a real word/dish: never learn
        if typo in _UNTOUCHABLE or canonical in _UNTOUCHABLE:
            continue  # guardrail vocabulary is not learnable
        if len(typo) < 4 or typo.isdigit() or canonical.isdigit():
            continue
        if not 1 <= service._edit_distance(typo, canonical) <= 3:
            continue  # not a typo-fix, a different word entirely
        if service._DISH_MISSPELLINGS.get(typo) not in (None, canonical):
            continue  # dictionary already says otherwise
        pairs.append((typo, canonical, kind))
    return pairs


def record_improvement(engine, original, improved, provider,
                       latency_ms, route=None, profile_name=None):
    """Cache a validated improvement + log it + mine candidates.
    Returns the log id (for outcome updates) or None. Never raises
    into the chat path."""
    try:
        _ensure_tables(engine)
        normalized = normalize_query(original, profile_name)
        pairs = mine_pairs(original, improved) if improved else []
        log_id = uuid.uuid4().hex
        now = time.time()
        with engine.begin() as conn:
            if improved:
                key = _cache_key(normalized)
                existing = conn.execute(
                    select(db.query_improvements.c.cache_key).where(
                        db.query_improvements.c.cache_key
                        == key)).scalar()
                values = {
                    'normalized_query': normalized,
                    'improved_query': improved,
                    'route_intent': (route or {}).get('intent', ''),
                    'route_kind': (route or {}).get('kind', ''),
                    'provider': provider, 'version': CACHE_VERSION,
                    'updated_at': now}
                if existing:
                    conn.execute(update(db.query_improvements).where(
                        db.query_improvements.c.cache_key == key
                    ).values(**values))
                else:
                    conn.execute(db.query_improvements.insert().values(
                        cache_key=key, hits=0, created_at=now,
                        **values))
            conn.execute(db.query_learning_log.insert().values(
                id=log_id, created_at=now,
                normalized_original=normalized,
                improved_query=improved, provider=provider,
                latency_ms=int(latency_ms or 0), outcome='pending',
                route_kind=(route or {}).get('kind'),
                mined_pairs=[list(p) for p in pairs]))
            for typo, canonical, kind in pairs:
                row = conn.execute(select(db.learned_mappings).where(
                    db.learned_mappings.c.typo == typo)
                ).mappings().first()
                if row is None:
                    conn.execute(db.learned_mappings.insert().values(
                        typo=typo, canonical=canonical, kind=kind,
                        evidence_count=1, success_count=0,
                        failure_count=0, status='candidate',
                        created_at=now, updated_at=now))
                elif row['canonical'] == canonical \
                        and row['status'] != 'rejected':
                    conn.execute(update(db.learned_mappings).where(
                        db.learned_mappings.c.typo == typo).values(
                        evidence_count=row['evidence_count'] + 1,
                        updated_at=now))
                elif row['canonical'] != canonical:
                    # Conflicting corrections: unsafe, stop learning it.
                    conn.execute(update(db.learned_mappings).where(
                        db.learned_mappings.c.typo == typo).values(
                        status='rejected', updated_at=now))
        bump_counter(engine, 'llm_calls')
        if improved:
            bump_counter(engine, 'rewrite_success')
        return log_id
    except Exception:
        log.warning('Query learning record failed', exc_info=True)
        return None


def record_outcome(engine, log_id, outcome):
    """Attach the outcome signal; successful outcomes count toward
    promotion of the pairs mined from that improvement."""
    if not log_id:
        return
    try:
        _ensure_tables(engine)
        promoted = []
        with engine.begin() as conn:
            row = conn.execute(select(db.query_learning_log).where(
                db.query_learning_log.c.id == log_id)
            ).mappings().first()
            if not row:
                return
            # A correction next turn outranks an earlier cards signal.
            if row['outcome'] not in ('pending', 'cards', 'reply') \
                    and outcome != 'order_placed':
                return
            conn.execute(update(db.query_learning_log).where(
                db.query_learning_log.c.id == log_id).values(
                outcome=outcome))
            success = outcome in ('cards', 'reply', 'order_placed')
            failure = outcome in ('clarify', 'corrected')
            if not (success or failure):
                return
            for typo, canonical, _kind in row['mined_pairs'] or []:
                mapping = conn.execute(
                    select(db.learned_mappings).where(
                        db.learned_mappings.c.typo == typo)
                ).mappings().first()
                if not mapping or mapping['status'] == 'rejected':
                    continue
                successes = mapping['success_count'] + (1 if success
                                                        else 0)
                failures = mapping['failure_count'] + (1 if failure
                                                       else 0)
                status = mapping['status']
                total = successes + failures
                if status == 'candidate' \
                        and successes >= PROMOTION_MIN_SUCCESSES \
                        and total and successes / total \
                        >= PROMOTION_MIN_SUCCESS_RATE:
                    status = 'promoted'
                    promoted.append((typo, canonical, mapping['kind']))
                conn.execute(update(db.learned_mappings).where(
                    db.learned_mappings.c.typo == typo).values(
                    success_count=successes, failure_count=failures,
                    status=status, updated_at=time.time()))
        for typo, canonical, kind in promoted:
            _apply_promoted(typo, canonical, kind)
            bump_counter(engine, 'promotions')
    except Exception:
        log.warning('Query learning outcome failed', exc_info=True)


def _apply_promoted(typo, canonical, kind):
    """Make a promoted mapping live in the deterministic dictionary
    for this process (runtime substitution also reads the DB, so it
    survives restarts)."""
    if kind == 'city':
        service._CITY_ALIASES[typo] = canonical.title()
        service._CITY_PATTERN = '|'.join(
            sorted(service._CITY_ALIASES, key=len, reverse=True))
    else:
        service._DISH_MISSPELLINGS[typo] = canonical


def promoted_mappings(engine):
    try:
        _ensure_tables(engine)
        with engine.connect() as conn:
            rows = conn.execute(select(db.learned_mappings).where(
                db.learned_mappings.c.status == 'promoted')
            ).mappings().all()
        return {row['typo']: row['canonical'] for row in rows}
    except Exception:
        log.warning('Promoted mappings read failed', exc_info=True)
        return {}


def apply_mappings(engine, message):
    """Substitute promoted typo mappings; returns the improved query
    or None when no promoted typo is present. Caller re-validates."""
    mappings = promoted_mappings(engine)
    if not mappings:
        return None
    tokens = re.findall(r'[A-Za-z0-9]+|[^A-Za-z0-9]+', message or '')
    changed = False
    out = []
    for token in tokens:
        canonical = mappings.get(token.casefold())
        if canonical and token.isalnum():
            out.append(canonical)
            changed = True
        else:
            out.append(token)
    return ''.join(out) if changed else None


def remove_mapping(engine, typo):
    """Remove a bad learned entry everywhere (DB + live dictionary)."""
    _ensure_tables(engine)
    typo = typo.casefold()
    with engine.begin() as conn:
        result = conn.execute(delete(db.learned_mappings).where(
            db.learned_mappings.c.typo == typo))
    if service._DISH_MISSPELLINGS.get(typo) is not None:
        service._DISH_MISSPELLINGS.pop(typo, None)
    if typo in service._CITY_ALIASES and typo not in (
            'delhi', 'new delhi', 'mumbai', 'bombay', 'bengaluru',
            'bangalore', 'banglore', 'bangaluru', 'hyderabad',
            'chennai', 'madras', 'pune'):
        service._CITY_ALIASES.pop(typo, None)
        service._CITY_PATTERN = '|'.join(
            sorted(service._CITY_ALIASES, key=len, reverse=True))
    return result.rowcount


def metrics(engine):
    """Evidence that LLM load drops: call/cache/clarify rates and how
    much the deterministic dictionary has learned."""
    try:
        _ensure_tables(engine)
        with engine.connect() as conn:
            counters = dict(conn.execute(select(
                db.query_counters.c.name,
                db.query_counters.c.value)).all())
            cache_entries = conn.execute(select(func.count())
                .select_from(db.query_improvements)).scalar() or 0
            cache_hits = conn.execute(select(func.sum(
                db.query_improvements.c.hits))).scalar() or 0
            outcomes = dict(conn.execute(select(
                db.query_learning_log.c.outcome, func.count())
                .group_by(db.query_learning_log.c.outcome)).all())
            learned = conn.execute(select(func.count()).select_from(
                db.learned_mappings).where(
                db.learned_mappings.c.status == 'promoted')
            ).scalar() or 0
            candidates = conn.execute(select(func.count()).select_from(
                db.learned_mappings).where(
                db.learned_mappings.c.status == 'candidate')
            ).scalar() or 0
        unclear = counters.get('unclear_turns', 0)
        llm_calls = counters.get('llm_calls', 0)
        return {
            'unclear_turns': unclear,
            'llm_calls': llm_calls,
            'llm_call_rate': round(llm_calls / unclear, 3)
            if unclear else 0,
            'cache_entries': cache_entries,
            'cache_hits': int(cache_hits),
            'cache_hit_rate': round(
                int(cache_hits) / unclear, 3) if unclear else 0,
            'rewrite_success': counters.get('rewrite_success', 0),
            'clarifies': counters.get('clarifies', 0),
            'clarify_rate': round(
                counters.get('clarifies', 0) / unclear, 3)
            if unclear else 0,
            'learned_mappings': learned,
            'promotion_candidates': candidates,
            'outcomes': outcomes,
            'cache_version': CACHE_VERSION,
            'promotion_gates': {
                'min_successes': PROMOTION_MIN_SUCCESSES,
                'min_success_rate': PROMOTION_MIN_SUCCESS_RATE},
        }
    except Exception:
        log.warning('Query learning metrics failed', exc_info=True)
        return {}
