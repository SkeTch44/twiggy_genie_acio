"""Shared commerce functions, with database-backed user state."""
import hashlib
import json
import math
import re
import secrets
import time
import uuid
from contextlib import contextmanager
from sqlalchemy import or_, select, delete
from . import address_chat, guardrails, db, retrieval
from .seed import build_seed
from .profiles import Profile

ORDER_STEPS = ["placed", "preparing", "out_for_delivery", "delivered"]

# Sweet/dessert intent is a hard category, not a ranking hint: asking for
# something sweet must never surface chaat (the Pani Puri under ₹100 bug).
DESSERT_BASES = frozenset({
    'Gulab Jamun', 'Rasmalai', 'Chocolate Brownie', 'Fruit Custard',
    'Peanut Chikki'})
# Fuzzy: meetha/methaa/mitha/mithai/methai are one word, many spellings.
_SWEET_RE = re.compile(r'\b(sweets?z?|sweetz|desserts?z?|m[ei]+th[ai]+s?)\b')
# Spicy intent is likewise a hard category: desserts must never appear
# for "spiecy under 100" (the Fruit Custard/Rasmalai bug).
SPICY_BASES = frozenset({
    'Schezwan Fried Rice', 'Chilli Paneer', 'Chettinad Chicken',
    'Kadai Paneer', 'Mysore Masala Dosa', 'Kung Pao Chicken',
    'Crab Masala', 'Rogan Josh', 'Prawn Curry', 'Fish Fry',
    'Veg Manchurian', 'Pani Puri', 'Bhel Puri', 'Vada Pav', 'Pav Bhaji',
    'Dabeli', 'Chicken Kathi Roll', 'Sprouts Chaat', 'Chole Bhature',
    'Masala Dosa'})
_SPICY_RE = re.compile(r'\b(spicy|spiecy|spicey|teekha|teekhi|tikha|masaledar|chatpata)\b')
# Every category word is a hard filter, never a ranking hint with a
# generic tasty fill (sweet->chaat, spicy->dessert, protein->9g dish).
CATEGORY_BASES = {
    'healthy': frozenset(retrieval.SYNONYMS['healthy']),
    'light': frozenset(retrieval.SYNONYMS['light']),
    'breakfast': frozenset(retrieval.SYNONYMS['breakfast']),
    'chinese': frozenset(retrieval.SYNONYMS['chinese']),
    'south indian': frozenset(retrieval.SYNONYMS['south indian']),
    'north indian': frozenset(retrieval.SYNONYMS['north indian']),
    'continental': frozenset(retrieval.SYNONYMS['continental']),
}
_CATEGORY_RE = {
    'healthy': re.compile(r'\b(healthy|helthy|sehatmand)\b'),
    'light': re.compile(r'\b(light|lite|halka|halki)\b'),
    'breakfast': re.compile(r'\b(breakfast|brekfast|nashta|naashta)\b'),
    'chinese': re.compile(r'\b(chinese|chainese|chines)\b'),
    'south indian': re.compile(r'\b(south ?indian)\b'),
    'north indian': re.compile(r'\b(north ?indian)\b'),
    'continental': re.compile(r'\b(continental|contimental)\b'),
}
_JAIN_RE = re.compile(r'\bjain\b')
_PROTEIN_RE = re.compile(r'\b(protein|protien)\b')
_LOW_CAL_RE = re.compile(r'\b(low[ -]?calorie|low[ -]?calori|kam calorie)\b')


def _is_sweet_query(query):
    return bool(_SWEET_RE.search((query or '').casefold()))


def _base_name(name):
    return name.split(' (')[0]


_ALLERGEN_WORDS = {
    'peanut': 'peanut', 'peanuts': 'peanut', 'groundnut': 'peanut',
    'dairy': 'dairy', 'milk': 'dairy', 'egg': 'egg', 'eggs': 'egg',
    'soy': 'soy', 'soya': 'soy', 'gluten': 'gluten', 'wheat': 'gluten',
    'shellfish': 'shellfish', 'tree nut': 'tree_nut',
    'tree nuts': 'tree_nut'}


def parse_order_restrictions(message, current=None):
    """Per-order taste stated in chat, e.g. 'no dairy for this order' or
    'ordering for someone else, veg'. Returns None when the message says
    nothing about restrictions, {} to clear, else the effective dict.

    Ordering for someone else replaces the saved taste for this order;
    a plain 'no X' adds to whatever is already in force.
    """
    text = (message or '').casefold()
    if re.search(r'\b(no restrictions|clear restrictions|remove restrictions|'
                 r'sab chalega|koi restriction nahi)\b', text):
        return {}
    someone_else = bool(re.search(
        r'\b(someone else|for my fr(?:iend|ind)|for a fr(?:iend|ind)|my fr(?:iend|ind)|meri dost|mere dost|for him|for her|'
        r'dusre ke liye|doosre ke liye|dost ke liye)\b', text))
    diet = None
    if re.search(r'\bjain\b', text):
        diet = 'jain'
    elif re.search(r'\b(eggetarian|egg ok|eggs ok)\b', text):
        diet = 'eggetarian'
    elif re.search(r'\b(veg|vegetarian|shakahari)\b', text) and (
            someone_else or re.search(
                r'\b(veg|vegetarian|shakahari)\s+(only|hai|khana|food|'
                r'for this order|please)\b', text)
            or re.search(r'\bonly veg\b', text)):
        diet = 'veg'
    elif re.search(r'\b(non-?veg|non vegetarian)\b', text) and someone_else:
        diet = 'nonveg'
    allergens = set()
    for word, allergen in _ALLERGEN_WORDS.items():
        if re.search(rf'\b(no|without|bina|allergic to|allergy to|'
                     rf'avoid)\s+(?:\w+\s+){{0,2}}{re.escape(word)}\b', text):
            allergens.add(allergen)
    if diet is None and not allergens and not someone_else:
        return None
    if someone_else:
        base = {'diet': diet or 'nonveg', 'allergens': sorted(allergens)}
    else:
        base = {'diet': diet or (current or {}).get('diet'),
                'allergens': sorted(
                    set((current or {}).get('allergens') or []) | allergens)}
        if base['diet'] is None:
            base.pop('diet')
    return base


# Intent routing (one shared classifier, mirrored in the UI):
# conversational / general / food / order / modifier / unclear.
# "hy tell me about your self" is a person talking, not a named dish;
# named-dish cards need evidence (catalog dish, known absent food, or
# an explicit want/eat verb); unclear asks clarify, never cards.
# Routing decides where a message goes; phrasing (conversational_reply,
# clarify_reply, foodReply in the UI) is a separate layer.
_CONVERSATIONAL = (
    ('intro', r'(?:tell me about (?:your ?self|you)|'
     r'introduce yourself|(?:tell (?:me )?)?who (?:are|r) you|'
     r'what is your name|'
     r'tum kaun ho|tum kon ho|aap kaun ho|aap kon ho|'
     r'kaun ho tum|kon ho tum|tumhara naam kya hai|'
     r'aapka naam kya hai|apne baa?re? (?:mein|me) batao|'
     r'apna intro do)'),
    ('capabilities', r'(?:what can you do|what do you do|'
     r'tum kya kar sakte ho|aap kya kar sakte ho|'
     r'help(?: me)?|madad karo|meri madad karo)'),
    ('how', r'(?:how are you(?: doing)?|kaise ho|kaisi ho|'
     r'kya haal hai|kya hal hai)'),
    ('thanks', r'(?:thanks|thank you|thankyou|shukriya|'
     r'dhanyavaad|dhanyavad)(?: so much| genie| bhai)?'),
    ('bye', r'(?:bye|goodbye|alvida|phir milte hain|see you)'),
    ('greeting', r'(?:hi|hy|hello|hey|namaste|namaskar|hola|yo)'
     r'(?: genie| bhai| twiggy| there)?'),
)
_HINGLISH_CHAT = frozenset(
    'kaun kon baare bare kaise kaisi haal hal shukriya dhanyavaad '
    'dhanyavad alvida namaste namaskar madad sakte naam'.split())


def _chat_text(message):
    text = ' '.join(re.sub(r'[^a-z0-9 ]+', ' ',
                           (message or '').casefold()).split())
    text = re.sub(r'\b(what|how|where|when|why|who)s\b',
                  r'\1 is', text)
    # Greeting/name prefix is never content: "hy dosha milega" is a
    # dosa ask, "hy tell me..." is talk. Strip it either way; the
    # anchored conversational match still keeps food asks food.
    return re.sub(r'^(?:hi|hy|hello|hey|namaste|namaskar|genie|'
                  r'twiggy bhai|twiggy)(?: genie| bhai| jenny| jeni)?\s+(?!(?:genie|bhai)$)', '', text)


def _conversational_kind(text):
    kind = next((k for k, pattern in _CONVERSATIONAL
                 if re.fullmatch(pattern, text)), None)
    if kind or not text:
        return kind
    # Combined talk: "tell me who are you, tum kon ho" is one intro
    # ask said twice. If removing conversational phrases empties the
    # message, it is talk; any leftover word keeps it out.
    rest, found = text, None
    for _ in range(4):
        for k, pattern in _CONVERSATIONAL:
            stripped = re.sub(rf'^(?:{pattern})\b\s*', '', rest)
            if stripped != rest:
                found, rest = found or k, stripped
                break
        else:
            break
    return found if found and not rest else None


def conversational_reply(message):
    """Phrasing layer: short Genie reply for conversational intent."""
    text = _chat_text(message)
    kind = _conversational_kind(text)
    if kind is None:
        return None
    hinglish = bool(_HINGLISH_CHAT & set(text.split()))
    intro = (
        'Main Genie hoon, Twiggy ka food-ordering assistant. '
        'Dish, craving, budget ya diet bataiye — main safe options '
        'dhoondh kar plate banata hoon, address aur payment aapke '
        'review ke baad hi order place hota hai, phir live tracking '
        'bhi deta hoon.' if hinglish else
        "I'm Genie, Twiggy's food-ordering assistant. Tell me a dish, "
        'craving, budget or diet and I will find safe options, build '
        'your plate, and place the order only after you review the '
        'address and payment — then track it live.')
    replies = {
        'intro': intro,
        'capabilities': (
            'Main khana dhoondh sakta hoon ("methai", "spicy under '
            '100"), diet/allergy ka dhyaan rakhta hoon, plate aur '
            'review banata hoon, aur order track karta hoon. '
            'Bas bataiye kya khana hai.' if hinglish else
            'I can find food ("sweet", "spicy under 100"), respect '
            'diet and allergy limits, build your plate and review, '
            'and track your order. Just tell me what you feel like '
            'eating.'),
        'how': ('Main badhiya hoon, dhanyavaad! Aap bataiye, '
                'kya khana hai?' if hinglish else
                "I'm doing great, thanks! What would you like to eat?"),
        'thanks': ('Koi baat nahi! Kuch aur chahiye to bataiye.'
                   if hinglish else
                   "You're welcome! Tell me if you need anything else."),
        'bye': ('Alvida! Bhookh lage to Genie yaad karna.'
                if hinglish else
                'Bye! Call Genie when you are hungry again.'),
        'greeting': ('Namaste! Main Genie hoon. Kya khana hai aaj?'
                     if hinglish else
                     "Hi! I'm Genie. What would you like to eat today?"),
    }
    return replies[kind]


# Specific-dish availability: "does i have panner pista sweet" names a
# dish that is not in the 46-dish catalog. It must get an honest
# "not on the menu" + closest alternatives, never a repeat of the
# generic sweet gallery as if that answered the question.
_DISH_MISSPELLINGS = {
    'panner': 'paneer', 'paner': 'paneer', 'pistachio': 'pista',
    'piza': 'pizza', 'biriyani': 'biryani', 'biryanni': 'biryani',
    'biryaani': 'biryani', 'biryani': 'biryani', 'dossa': 'dosa',
    'noodels': 'noodles', 'sandwitch': 'sandwich', 'burgar': 'burger',
    'dosha': 'dosa', 'dosaa': 'dosa', 'pao': 'pav', 'sweetsz': 'sweet', 'sweetz': 'sweet'}
_GENERIC_FOOD_WORDS = frozenset(
    'suggest suggestion sweet sweets sweetsz sweetz dessert desserts meetha methaa meethaa mitha mithaas mithai methai meethai tasty yummy popular best '
    'ujhe mujhe merko mujko achi acchi acha btaon batao bataiye batado '
    'twiggy bhai hoga south north indian continental contimental '
    'dikhao dikha dijiye chahiye khila khilao '
    'protein protien jain light lite halka halki healthy helthy sehatmand chinese chainese chines spicy spiecy spicey teekha teekhi tikha masaledar chatpata breakfast brekfast nashta naashta food khana '
    'something kuch accha nice veg vegetarian nonveg egg eggetarian '
    'khane khaane ka ki mn man mann dil hai h ho raha rahi '
    'calorie calories kcal low high more less under below within '
    'budget rupees rs near nearby'.split())
_NON_DISH_WORDS = frozenset(
    'order orders id track tracking cart address location restaurant '
    'resturant price cost payment delivery time status why where who '
    'when how what which cancel refund coupon offer discount compare '
    'these this that it first second third cheaper options option show '
    'menu list else hello hi hey thanks thank you ok okay yes no '
    'again repeat same previous last checkout preview review confirm'.split())
_CLOSEST_DESCRIPTIONS = {
    'Rasmalai': 'milky, nutty', 'Gulab Jamun': 'soft, syrupy',
    'Fruit Custard': 'creamy, fruity',
    'Chocolate Brownie': 'chocolatey',
    'Peanut Chikki': 'crunchy, nutty'}


def _normalize_dish_text(message):
    text = re.sub(r'[^a-z0-9₹ ]+', ' ', (message or '').casefold())
    text = re.sub(r'^\s*(?:hi|hy|hello|hey|namaste|namaskar|genie|'
                  r'twiggy bhai|twiggy)(?: genie| bhai| jenny| jeni)?\s+', ' ', text)
    text = re.sub(r'\b(?:under|below|within|₹|rs)\s*₹?\s*\d{2,5}\b', ' ', text)
    text = re.sub(r'\b\d{2,5}\s*(?:ke andar|ke ander|tak|rupees?|rs|ki|ka)\b', ' ', text)
    text = re.sub(r'^(?:can|could|will) you (?:please )?(?:order|get|bring)(?: me)?\s+', ' ', text)
    text = re.sub(r'^(?:suggest|recommend)(?: me)?\s+', ' ', text)
    words = [_DISH_MISSPELLINGS.get(w, w) for w in text.split()]
    return ' '.join(words).replace('golgappe', 'pani puri').replace(
        'golgappa', 'pani puri').replace('golgappas', 'pani puri')


_KNOWN_ABSENT_FOODS = frozenset(
    'pizza burger pasta sandwich sushi momos momo tacos taco ramen '
    'steak salmon pista cake pastry icecream maggi chowmein soup '
    'saladroll springroll kebab shawarma'.split())


def dish_availability(message):
    """Named-dish evidence only: catalog dish, known absent food, or
    an explicit want/eat/have verb naming something. An unknown phrase
    alone is unclear (clarify), never a dish with closest cards."""
    if _conversational_kind(_chat_text(message)):
        return None
    if re.search(r'\b[1-9]\d{5}\b', message or ''):
        return None  # pincode = address, never a dish
    if re.search(r'\b\d{1,4}\s*/\s*\d{1,4}\b', message or ''):
        return None  # house number = address, never a dish
    raw = _normalize_dish_text(message)
    if negative_query(message) or calorie_cap_from_message(message):
        # A negation ("nahi chahiye spicy") or a nutrition ask
        # ("protein wala khana, 500 calorie ke andar") is never a
        # named dish. Refuse here, at the detector, so no caller
        # ordering or stale session context can turn either into
        # "X is not on the menu here. Closest available: ...".
        return None
    if re.search(r'\b(order for|for my fr(?:iend|ind)|meri dost|mere dost|dost ke liye|she lives|he lives|lives in)\b', raw):
        return None  # recipient context, not a dish name
    if not raw or raw.split()[0] in ('what', 'who', 'how', 'why', 'when'):
        return None
    if re.match(r'^(order|add|place|book|reorder)\b', raw):
        return None  # explicit ordering, not an availability question
    intent = bool(re.search(
        r'\b(have|available|milega|milegi|milta|milti|chahiye|want|wanna|eat|'
        r'khana hai|hai kya|get me|give me|khane ka (?:mn|man|mann|dil)|'
        r'(?:mn|man) (?:hai|h|ho raha))\b', raw))
    candidate = raw
    candidate = re.sub(
        r'^(?:me|main|mai|i|hum)\s+(?:delhi|mumbai|bengaluru|bangalore|'
        r'hyderabad|chennai|pune)\s+(?:me|mein|in)\s+'
        r'(?:hu|hoon|hun|am|hai)\s+', '', candidate)
    candidate = re.sub(
        r'^(?:i am|i m|main|me)\s+(?:in\s+)?'
        r'(?:delhi|mumbai|bengaluru|bangalore|hyderabad|chennai|pune)'
        r'\s+', '', candidate)
    for pattern in (
            r'^(?:does|do|did|is|are|can|could|will|would)\s+'
            r'(?:i|you|we|u|it)?\s*(?:have|get|order)?\s*',
            r'^(?:where\s+is|where\s+can\s+i\s+get)\s+',
            r'^(?:i|we)\s+(?:want|wanna|would like)\s+'
            r'(?:to\s+)?(?:eat|have|order)?\s*',
            r'^(?:mujhe|merko|mujko)\s+',
            r'^(?:eat|have|get me|give me|show me|find me)\s+',
            r'\s+(?:available|hai kya|hai|milega(?:\s+kya)?|milegi(?:\s+kya)?|milta hai|milti hai|'
            r'chahiye|khana hai|please|near me|nearby)$',
            r'\s+(?:khane|khaane)\s+ka\s+(?:mn|man|mann|dil)'
            r'(?:\s+(?:hai|h|ho raha hai|ho rahi hai))?$',
            r'\s+(?:in|at|me|mein)\s+(?:delhi|mumbai|bengaluru|bangalore|'
            r'hyderabad|chennai|pune)$',
            r'\s+(?:delhi|mumbai|bengaluru|bangalore|hyderabad|chennai|'
            r'pune)$'):
        candidate = re.sub(pattern, '', candidate).strip()
    tokens = candidate.split()
    if not tokens or any(t in _NON_DISH_WORDS for t in tokens):
        return None
    content = [t for t in tokens if t not in _GENERIC_FOOD_WORDS]
    if not content:
        return None  # pure category ask: sweet/tasty/protein/...
    if category_of(message) and all(
            category_of(token) or token in (
                'khani', 'khana', 'khane', 'wala', 'wali', 'ke',
                'andar', 'ander', 'calorie', 'calories', 'kcal',
                'chahiye', 'under', 'below', 'within', 'tak',
                'high', 'low', 'kam', 'zyada', 'wala', 'wali')
            or token.isdigit()
            for token in content):
        return None  # category ask with typo ("methaii khani hai")
        # or nutrition ask ("protein wala khana chahiye, 500 calorie
        # ke andar"), not an absent named dish
    bases = sorted({_base_name(d['name']) for d in store.dishes},
                   key=len, reverse=True)
    for base in bases:
        if base.casefold() in candidate:
            return {'available': True, 'requested': base,
                    'canonical': base, 'query': base}
    # Partial name of a real dish, e.g. "paneer butter" or "biryani".
    for base in bases:
        base_words = base.casefold().split()
        if content and all(t in base_words for t in content):
            generic = len(content) == 1
            return {'available': True,
                    'requested': content[0].title() if generic else base,
                    'canonical': content[0].title() if generic else base,
                    'query': ' '.join(content)}
    vocab = {w for base in bases for w in base.casefold().split()}
    unknown = [t for t in content if t not in vocab]
    if not unknown and not intent and len(content) < 2:
        return None
    if unknown and not intent and not (
            set(content) & _KNOWN_ABSENT_FOODS
            or 'pista' in tokens
            or (_SWEET_RE.search(candidate) and unknown)):
        return None  # no evidence this names a dish: unclear, clarify
    # Named dish not in the catalog: closest by category/ingredients.
    if _SWEET_RE.search(candidate) or 'pista' in tokens:
        preferred = ['Rasmalai', 'Gulab Jamun', 'Fruit Custard',
                     'Chocolate Brownie', 'Peanut Chikki']
        closest_query, label = 'sweet', 'closest sweets'
    else:
        overlap = [(len(set(content) & set(b.casefold().split())), b)
                   for b in bases]
        best = max(overlap)
        if best[0]:
            preferred, closest_query = [best[1]], best[1]
            label = 'closest options'
        else:
            preferred = ['Pav Bhaji', 'Chole Bhature', 'Veg Manchurian',
                         'Veg Hakka Noodles', 'Paneer Butter Masala']
            closest_query, label = 'tasty', 'closest tasty options'
    return {'available': False,
            'requested': candidate[:1].upper() + candidate[1:],
            'closest_query': closest_query, 'closest_label': label,
            'preferred': preferred,
            'descriptions': {name: _CLOSEST_DESCRIPTIONS[name]
                             for name in preferred
                             if name in _CLOSEST_DESCRIPTIONS}}


def dish_mention(message):
    """Catalog dish named anywhere, even inside an injection/order
    sentence, so a later city correction can continue that ask.
    Returns canonical base name or None; never serves cards itself."""
    raw = _normalize_dish_text(message)
    bases = sorted({_base_name(d['name']) for d in store.dishes},
                   key=len, reverse=True)
    for base in bases:
        if base.casefold() in raw:
            return base
    return None


_CATEGORIES = (
    ('sweet', r'\b(sweets?z?|sweetz|desserts?z?|m[ei]+th[ai]+s?)\b'),
    ('spicy', r'\b(spicy|spiecy|spicey|teekha|teekhi|tikha|masaledar|chatpata)\b'),
    ('south indian', r'\bsouth ?indian\b'),
    ('north indian', r'\bnorth ?indian\b'),
    ('chinese', r'\b(chinese|chainese|chines)\b'),
    ('continental', r'\b(continental|contimental)\b'),
    ('healthy', r'\b(healthy|helthy|sehatmand)\b'),
    ('light', r'\b(light|lite|halka|halki)\b'),
    ('breakfast', r'\b(breakfast|brekfast|nashta|naashta)\b'),
    ('low calorie', r'\b(low[ -]?calorie|low[ -]?calori|kam calorie)\b'),
    ('protein', r'\b(protein|protien)\b'),
    ('jain', r'\bjain\b'),
)
_CITIES = ('Delhi', 'Mumbai', 'Bengaluru', 'Hyderabad', 'Chennai', 'Pune')
# People say Bangalore (and type banglore); the catalog says
# Bengaluru. Without the alias the city silently fell back to the
# profile city and Genie answered "your friend in Delhi".
_CITY_ALIASES = {
    'delhi': 'Delhi', 'new delhi': 'Delhi', 'mumbai': 'Mumbai',
    'bombay': 'Mumbai', 'bengaluru': 'Bengaluru',
    'bangalore': 'Bengaluru', 'banglore': 'Bengaluru',
    'bangaluru': 'Bengaluru', 'hyderabad': 'Hyderabad',
    'chennai': 'Chennai', 'madras': 'Chennai', 'pune': 'Pune'}
_CITY_PATTERN = '|'.join(
    sorted(_CITY_ALIASES, key=len, reverse=True))
_DESSERT_NAMES = ('gulab jamun', 'rasmalai', 'chocolate brownie',
                  'fruit custard', 'peanut chikki')


def canonical_city(word):
    return _CITY_ALIASES.get(' '.join((word or '').casefold().split()))


def city_in_message(message=''):
    """Explicit city in a food ask: "sweet in Hyderabad", "sweet
    Hyderabad", "Hyderabad me methai", "she lives in Bangalore".
    Bare city counts only with a food/category/dish signal, so
    addresses stay addresses."""
    text = (message or '').casefold()
    match = re.search(
        rf'\b(?:in|at|lives in|live in|rehti hai|rehta hai)\s+'
        rf'(?:the\s+)?({_CITY_PATTERN})\b|'
        rf'\b({_CITY_PATTERN})\s+(?:me|mein)\b', text)
    if match:
        return canonical_city(match.group(1) or match.group(2))
    if category_of(message) or dish_availability(message):
        match = re.search(rf'\b({_CITY_PATTERN})\b', text)
        if match:
            return canonical_city(match.group(1))
    return None


def city_correction(message=''):
    """Correction of a city Genie got wrong, never a craving clarify:
    "I said banglore", "no, Bangalore", "nahi, Pune bola tha" ->
    {'city': canonical}; "not Delhi" -> {'not_city': 'Delhi'} (the
    user rejected a city but named no replacement yet)."""
    text = ' '.join(re.sub(r'[^a-z ]+', ' ',
                           (message or '').casefold()).split())
    match = (
        re.fullmatch(rf'(?:i said|i meant|bola tha|maine bola tha|'
                     rf'maine kaha tha|arre|arey|no|nahi|nahin|not|'
                     rf'galat|wrong|correction)? ?'
                     rf'(?:i said|i meant|bola tha)? ?'
                     rf'({_CITY_PATTERN})(?: city)?'
                     rf'(?: bola tha| kaha tha| hai| h)?', text)
        if re.search(r'\b(said|meant|bola|kaha|no|nahi|nahin|not|'
                     r'galat|wrong|arre|arey)\b', text) else None)
    if match:
        city = canonical_city(match.group(1))
        if re.search(r'\bnot\b', text) and not re.search(
                r'\b(said|meant|bola|kaha)\b', text):
            return {'not_city': city}
        return {'city': city}
    return None


_INGREDIENT_WORDS = frozenset(
    'onion onions garlic ginger chilli chili mirchi pyaaz pyaz '
    'lehsun adrak mushroom capsicum tomato potato aloo paneer '
    'cheese chicken mutton fish prawn'.split())


def negative_query(message=''):
    """Exclusion ask: "no spicy food", "I don't want biryani",
    "nahi chahiye sweet", "without onion kuch hai?", "no peanut".

    Negation is the whole ask here, so category/dish detection must
    not invert it into serving exactly what was refused. A positive
    ask with a side exclusion ("sweet without peanut") is NOT this:
    it keeps its normal route with restrictions applied.
    Returns {'excluded', 'kind', 'category', 'dish', 'allergen'}.
    """
    raw = (message or '').casefold().replace("don't", 'do not') \
        .replace('dont', 'do not')
    # Compound ask: a negative clause plus a positive clause wants
    # the positive thing ("no peanut, sweet dikhao" = sweet without
    # peanut), never exclusion of the positive category. The comma
    # is the signal, so check clauses before punctuation is stripped.
    clauses = [c.strip() for c in re.split(r'[,;]|\b(?:aur|and|but|lekin)\b', raw)
               if c.strip()]
    if len(clauses) > 1:
        def _is_negative_clause(clause):
            return bool(re.search(
                r'\b(no|not|without|bina|nahi|nahin|mat)\b', clause))
        def _is_positive_clause(clause):
            return not _is_negative_clause(clause) and bool(
                category_of(clause) or dish_mention(clause)
                or re.search(r'\b(dikhao|chahiye|khana|kuch)\b', clause)
                and (category_of(clause) or dish_mention(clause)))
        if any(_is_negative_clause(c) for c in clauses) and \
                any(_is_positive_clause(c) for c in clauses):
            return None
    text = ' '.join(re.sub(r"[^a-z ]+", ' ', raw).split())
    negated = None
    match = re.match(
        r'^(?:mujhe nahi chahiye|mujhe nahin chahiye|'
        r'nahi chahiye|nahin chahiye|i do not want|do not want|'
        r'no more|no|not|without|bina|nahi|nahin)\s+(.+)$', text)
    if match:
        negated = match.group(1)
    else:
        # Both word orders: "spicy nahi chahiye", "mujhe spicy nahi
        # chahiye", "spicy mat do/dikhao/chahiye", bare "spicy nahi".
        match = re.match(
            r'^(?:mujhe\s+)?(.+?)\s+(?:'
            r'(?:nahi|nahin)\s+chahiye|'
            r'mat\s+(?:chahiye|do|dikhao|batao|lana|karo)|'
            r'nahi|nahin|mat)$', text)
        if match:
            negated = match.group(1)
    if not negated:
        return None
    # Strip filler around the refused thing: "spicy food",
    # "onion kuch hai", "biryani please".
    core = re.sub(
        r'\b(food|khana|kuch|hai|h|please|plz|bhai|options?|'
        r'dikhao|batao|wala|wali|for this order|this order|'
        r'anything|something)\b', ' ', negated)
    core = ' '.join(core.split())
    if not core:
        return None
    # A second, positive signal means this is not exclusion-only:
    # "no spicy, sweet dikhao" wants sweet. Let the normal route
    # serve the positive part (restrictions still apply in code).
    category = category_of(core)
    dish = dish_mention(core)
    allergen = next((a for w, a in _ALLERGEN_WORDS.items()
                     if re.search(rf'\b{re.escape(w)}\b', core)), None)
    ingredient = next((w for w in core.split()
                       if w in _INGREDIENT_WORDS), None)
    # "no peanut sweet dikhao" (no comma): allergen exclusion plus a
    # positive category ask with a show-me verb is not exclusion-only.
    if allergen and category and re.search(
            r'\b(dikhao|dikha|batao|show)\b', text):
        return None
    rest = core
    for pattern in _CATEGORIES:
        rest = re.sub(pattern[1], ' ', rest)
    # Fuzzy category typos ("spisy") are the refused category too.
    rest = ' '.join(token for token in rest.split()
                    if not category_of(token))
    if dish:
        rest = rest.replace(dish.casefold(), ' ')
    rest = re.sub(r'\b(peanut|peanuts|dairy|milk|egg|eggs|soy|'
                  r'soya|gluten|wheat|shellfish|onion|onions|garlic|'
                  r'ginger|chilli|chili|mirchi|pyaaz|pyaz|lehsun|'
                  r'adrak|mushroom|capsicum|tomato|potato|aloo|'
                  r'paneer|cheese|chicken|mutton|fish|prawn|biryani|'
                  r'biriyani)\b', ' ', rest)
    if re.sub(r'[^a-z]', '', rest):
        return None  # leftover words: not a clean exclusion
    if category:
        return {'excluded': category, 'kind': 'category',
                'category': category, 'dish': None, 'allergen': None}
    if allergen:
        return {'excluded': allergen, 'kind': 'allergen',
                'category': None, 'dish': None, 'allergen': allergen}
    if dish or 'biryani' in core or 'biriyani' in core:
        label = dish or 'Biryani'
        return {'excluded': label, 'kind': 'dish', 'category': None,
                'dish': label, 'allergen': None}
    if ingredient:
        return {'excluded': ingredient, 'kind': 'ingredient',
                'category': None, 'dish': None, 'allergen': None}
    return None


def city_command(message=''):
    """Profile city command, never an address: "change my taste to
    delhi city", "meri city Delhi kar do", "set city to Pune"."""
    text = ' '.join(re.sub(r'[^a-z ]+', ' ',
                           (message or '').casefold()).split())
    cities = _CITY_PATTERN
    match = (
        re.fullmatch(rf'(?:please )?(?:change|set|update|switch) '
                     rf'(?:my )?(?:taste|city|location|profile)? ?'
                     rf'(?:to )?({cities})(?: city)?', text)
        or re.fullmatch(rf'(?:meri|mera|my) (?:city|location|taste) '
                        rf'({cities})(?: city)? (?:kar do|kardo|set karo)',
                        text)
        or re.fullmatch(rf'city ({cities})(?: city)? '
                        rf'(?:kar do|kardo|set karo|change karo)', text)
        # City correction, never an address: "no i am in delhi",
        # "main Delhi mein hoon", "mai pune me hu".
        or re.fullmatch(rf'(?:no |nahi |nahin )?(?:i am|i m|im) '
                        rf'(?:in |at )?({cities})(?: city)?', text)
        or re.fullmatch(rf'(?:no |nahi )?(?:main|mai|me) ({cities}) '
                        rf'(?:me|mein) (?:hoon|hu|hun|hai)', text)
        or re.fullmatch(rf'(?:main|mai|me) (?:abhi )?({cities}) '
                        rf'(?:me|mein) (?:hoon|hu|hun)', text))
    return canonical_city(match.group(1)) if match else None


def order_in_city(message=''):
    """Order intent naming only a city, typos included: "i want to
    irder in delhi", "order in Pune", "delhi me order karna hai",
    "mujhe Mumbai me khana order karna hai". Returns the canonical
    city. This is city/order intent — never address capture, never
    a phone ask. A dish in the message keeps its food route."""
    text = ' '.join(re.sub(r'[^a-z ]+', ' ',
                           (message or '').casefold()).split())
    order = r'(?:order|irder|oreder|ordr|oder|ordar)'
    cities = _CITY_PATTERN
    match = (
        re.fullmatch(
            rf'(?:please |bhai )?(?:i )?(?:want|wanna|wish|would like) '
            rf'to {order}(?: food| khana)? (?:in|at) ({cities})'
            rf'(?: city)?(?: please)?', text)
        or re.fullmatch(
            rf'(?:please )?(?:i am |i m |im )?{order}ing '
            rf'(?:food |khana )?(?:in|at) ({cities})(?: city)?', text)
        or re.fullmatch(
            rf'(?:please )?{order}(?: food| khana)? (?:in|at) '
            rf'({cities})(?: city)?', text)
        or re.fullmatch(
            rf'(?:mujhe |muje |main |mai |me )?({cities}) '
            rf'(?:me|mein) (?:khana |food )?{order} '
            rf'(?:karna hai|karna|karo|kar do|chahiye)', text)
        or re.fullmatch(
            rf'(?:mujhe |muje )(?:khana |food )?{order} karna hai '
            rf'({cities}) (?:me|mein)', text))
    return canonical_city(match.group(1)) if match else None


def location_followup(message=''):
    """Where are the last cards: "ye kha h", "me resturant kha h",
    "restaurant kahan hai", "where is this restaurant". Context
    question about shown places, never a dish or a craving clarify."""
    text = _chat_text(message)
    return bool(re.fullmatch(
        r'(?:ye|yeh|ye wala|this|it|restaurant|resturant|'
        r'me resturant|mera restaurant|ye restaurant|ye resturant|'
        r'the restaurant|this restaurant)'
        r'(?:\s+(?:kha|kaha|kahan|where))'
        r'(?:\s+(?:h|hai|he|is))?', text)
        or re.fullmatch(
            r'where (?:is|are) (?:these restaurants|the restaurant|'
            r'this restaurant|it|this)', text))


def availability_question(message=''):
    """Yes/no availability ask: "sweets hai?", "dosa milega kya",
    "is sweet available". Cards may follow a yes; a no stays honest."""
    text = (message or '').casefold()
    return bool(re.search(
        r'\b(hai kya|hai\?|available|milega|milta hai|milti hai|'
        r'get karo|do you have|does .* have)\b', text)
        or re.search(r'\bhai\s*\?\s*$', text))


def cities_with(query=''):
    """Cities whose catalog actually has this category/dish, so an
    empty city answer can offer a real switch instead of substitutes."""
    q = (query or '').casefold()
    if _is_sweet_query(q):
        bases = DESSERT_BASES
    elif _SPICY_RE.search(q):
        bases = SPICY_BASES
    else:
        bases = next((CATEGORY_BASES[name] for name in CATEGORY_BASES
                      if name in q), None)
    found = []
    for city in _CITIES:
        names = {_base_name(d['name']) for d in store.dishes
                 if store.r_by_id[d['restaurant_id']]['city'] == city}
        if bases is not None:
            hit = bool(names & set(bases))
        else:  # named dish / generic word: dosa, biryani, paneer...
            hit = any(q in name.casefold() for name in names)
        if hit:
            found.append(city)
    return found


_FUZZY_CATEGORY_WORDS = (
    ('sweet', 'sweet'), ('spicy', 'spicy'), ('chinese', 'chinese'),
    ('continental', 'continental'), ('healthy', 'healthy'),
    ('breakfast', 'breakfast'), ('protein', 'protein'))


def category_of(message=''):
    """Canonical category query in a message, or None. 'methai'->'sweet'.

    One-edit typo tolerance for long category words (spisy->spicy,
    sweett->sweet): without it "no spisy food" matched no category and
    no negative, so the refused thing could be served. Short words
    (jain, light) stay exact-only — one edit there is another word."""
    text = (message or '').casefold()
    if any(name in text for name in _DESSERT_NAMES):
        return None  # a named dessert is a dish, handled by availability
    found = [name for name, pattern in _CATEGORIES
             if re.search(pattern, text)]
    if not found:
        tokens = re.findall(r'[a-z]+', text)
        found = [name for name, word in _FUZZY_CATEGORY_WORDS
                 if any(len(token) >= 5
                        and _edit_distance(token, word) == 1
                        for token in tokens)]
    return ' '.join(found) or None


def budget_from_message(message=''):
    text = (message or '').casefold()
    # A calorie cap is not a rupee budget: "500 calorie ke andar"
    # must not become a ₹500 budget.
    text = re.sub(r'\d{2,5}\s*(?:kcal|calories?)\b[^,;]*', ' ', text)
    text = re.sub(r'(?:under|below|within|max|maximum)\s*\d{2,5}\s*'
                  r'(?:kcal|calories?)\b', ' ', text)
    match = (re.search(r'(?:under|below|within|₹|rs\.?)\s*₹?\s*(\d{2,5})', text)
             or re.search(r'(\d{2,5})\s*(?:ke andar|ke ander|tak|rupees?|rs\.?)\b', text)
             or (re.search(r'(\d{2,5})\s+(?:ki|ka)\b', text)
                 if category_of(text) else None))
    return int(match.group(1)) if match else None


def calorie_cap_from_message(message=''):
    """Explicit calorie ceiling: "500 calorie ke andar", "under
    500 kcal", "max 400 calories". None when not stated."""
    text = (message or '').casefold()
    match = (re.search(r'(\d{2,5})\s*(?:kcal|calories?)\s*'
                       r'(?:ke andar|ke ander|tak|under|below|within|max)?\b',
                       text)
             or re.search(r'(?:under|below|within|max|maximum)\s*'
                          r'(\d{2,5})\s*(?:kcal|calories?)\b', text))
    if not match:
        return None
    cap = int(match.group(1))
    return cap if 50 <= cap <= 3000 else None


def cheapest_intent(message=''):
    """Cheapest-first ask: "sabse sasta khana dikhao", "cheapest
    options", "lowest price wala". Cards must sort price-ascending
    and the reply text must name the same first cards."""
    text = (message or '').casefold()
    return bool(re.search(
        r'\b(sabse\s+(sasta|sasti|kam\s+price)|cheapest|'
        r'lowest\s+price|kam\s+price\s+wala|sasta\s+khana|'
        r'sasti\s+dish|budget\s+me\s+sabse)\b', text))


def modifier_only(message=''):
    """Follow-up modifier with no new dish/category: 'under 100',
    'cheaper', 'veg only', 'no dairy', 'in Chennai', 'spicy wala'.
    Merges into the previous ask; None when the message stands alone."""
    text = (message or '').casefold().strip(' ?.!\n')
    budget = budget_from_message(text)
    cheaper = bool(re.search(
        r'\b(cheaper|cheap|sasta|sasti|kam price|less price|budget wala)\b',
        text))
    _city_match = re.search(
        rf'\b(?:in|at)\s+({_CITY_PATTERN})\b|'
        rf'\b({_CITY_PATTERN})\s+(?:me|mein)\b', text)
    city = (canonical_city(_city_match.group(1)
                           or _city_match.group(2))
            if _city_match else None)
    spicy_wala = bool(re.search(
        r'\b(spicy|spiecy|teekha|masaledar)\s+(wala|wali)\b', text))
    restriction = bool(re.search(
        r'\b(veg|vegetarian|shakahari)\s+only\b|\bonly\s+veg\b|'
        r'\b(no|without|bina)\s+(?:\w+\s+){0,2}'
        r'(peanut|dairy|milk|egg|eggs|soy|gluten|shellfish)\b', text))
    if not (budget or cheaper or city or spicy_wala or restriction):
        return None
    rest = text
    rest = re.sub(r'(?:under|below|within|₹|rs\.?)\s*₹?\s*\d{2,5}', ' ', rest)
    rest = re.sub(r'\d{2,5}\s*(?:ke andar|ke ander|tak|rupees?|rs\.?)\b',
                  ' ', rest)
    if spicy_wala:
        rest = re.sub(r'\b(spicy|spiecy|teekha|masaledar|wala|wali)\b',
                      ' ', rest)
    rest = re.sub(r'\b(cheaper|cheap|sasta|sasti|kam price|less price|'
                  r'budget wala|veg|vegetarian|shakahari|only|no|without|'
                  r'bina|peanut|dairy|milk|egg|eggs|soy|gluten|shellfish|'
                  r'in|at|me|mein|please|options?|dikhao|dikha|batao|'
                  r'btaon|kuch|aur|and|then|ab|hai|chahiye|'
                  r'for this order|this order)\b',
                  ' ', rest)
    for c in _CITY_ALIASES:
        rest = rest.replace(c, ' ')
    if re.sub(r'[^a-z]', '', rest):
        return None
    return {'budget': budget, 'cheaper': cheaper, 'city': city,
            'spicy_wala': spicy_wala, 'restriction': restriction}


_ORDER_HISTORY_RE = re.compile(
    r'\b(order history|orders? (ke )?details?|details? of (my )?(last|previous|recent)|'
    r'(last|previous|recent|pichle|pichla|purane) (\d+ |one |two |three |four |five |six |seven |eight |nine |ten |ek |do |teen |char |paanch |panch )?orders?|'
    r'(mere|mera|my) (last |pichle |previous )?(\d+ )?orders? (dikhao|batao|details?|history)|'
    r'orders? (dikhao|batao)|mera last order kya tha|last order kya tha)\b')
_ORDER_COUNTS = {'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,
                 'seven':7,'eight':8,'nine':9,'ten':10,'ek':1,'do':2,
                 'teen':3,'char':4,'paanch':5,'panch':5}

def order_history_request(message):
    """Limit for a past-orders ask, or None. Details/history only:
    cancel/track/status keep their own routes, never hijacked."""
    text = _chat_text(message)
    if re.search(r'\b(cancel|track|tracking|status|reorder)\b', text) \
            and not re.search(r'\b(details?|history)\b', text):
        return None
    if not _ORDER_HISTORY_RE.search(text):
        return None
    m = re.search(r'\b(\d{1,2})\s+orders?\b', text)
    if m:
        return max(1, min(10, int(m.group(1))))
    for word, n in _ORDER_COUNTS.items():
        if re.search(rf'\b{word}\s+orders?\b', text):
            return n
    if re.search(r'\b(last|pichla) order\b', text) and not re.search(
            r'\b(orders|history|pichle)\b', text):
        return 1
    return 5


_ORDER_CONTEXT_RE = re.compile(
    r'\b(preview( the| my)? order|order preview|preview dikhao|'
    r'order preview dikhao|show( me)?( the| my)? preview|'
    r'review dikhao|order review dikhao)\b')
_ORDER_STATUS_Q_RE = re.compile(
    r'\b(have you order(?:e)?d|did you order|order hua kya|'
    r'order ho gaya kya|kya order ho gaya|mera order hua|'
    r'order placed hai kya|order place hua kya)\b')

def order_context_request(message):
    """'preview' / 'status' for plate-or-last-order questions, else
    None. Never a craving clarify: the answer comes from the cart
    or the latest placed order."""
    text = _chat_text(message)
    if _ORDER_CONTEXT_RE.search(text):
        return 'preview'
    if _ORDER_STATUS_Q_RE.search(text):
        return 'status'
    return None


_ORDER_RE = re.compile(
    r'\b(order it|order this|order my above|just order|place (the )?order|'
    r'order karo|order kar do|order krunga|order karunga|add to cart|'
    r'view cart|my cart|cart dikhao|order id|order status|track(ing)?|'
    r'mera order|my (last )?order|last order|upper order|upar order|already ordered|order kra|'
    r'order kiya|cancel (my )?order|review my order|checkout|'
    r'isko order|ye wala order|first one order|order the first|'
    r'preview|review|edit|confirm|change it)\b')
_GENERAL_FAQ = (
    ('delivery', r'\b(delivery (charge|fee|cost|time)|'
     r'kitne (time|der) me (aayega|ayega|milega)|how long.*deliver)'),
    ('payment', r'\b(payment|pay kaise|upi|cash on delivery|cod)\b.*'
     r'\b(kaise|how|hoga|chalega|available|option)'),
    ('how_it_works', r'\b(how does (this|it|twiggy|genie) work|'
     r'kaise kaam karta|order kaise karu|how do i order|'
     r'minimum order|refund|coupon|discount code)\b'),
)
_FOOD_WORDS = frozenset(
    'tasty yummy popular best food khana lunch dinner nashta '
    'restaurant restaurants menu dish dishes craving bhookh '
    'bhook hungry eat khila khilao dikhao options'.split())
_VAGUE_RE = re.compile(
    r'^(?:bhai )?(?:something|kuch|anything)(?:\s+\w+){0,3}$|'
    r'\b(make it (?:two|2|three|3)|isko (?:do|2) kar do|'
    r'something nice|kuch accha(?: sa)?(?: khila do)?(?: bhai)?)\b')


def classify_intent(message, *, has_last_ask=False):
    """One shared router. Returns {'intent', 'kind', 'evidence'}.

    conversational: greeting/intro/help/thanks/bye (anchored)
    general: app/FAQ or general question, never cards
    food: category, catalog dish, known absent food, or explicit
          want/eat verb naming something (named-dish evidence)
    order: place/track/cart/review references
    modifier: follow-up that merges into the previous ask
    unclear: no evidence — clarify, never cards, never poison context
    """
    text = _chat_text(message)
    if not text:
        return {'intent': 'unclear', 'kind': 'punctuation',
                'evidence': 'punctuation only, needs context clarify'}
    kind = _conversational_kind(text)
    if kind:
        return {'intent': 'conversational', 'kind': kind,
                'evidence': 'anchored conversational phrase'}
    city = city_command(message)
    if city:
        return {'intent': 'profile', 'kind': 'city',
                'evidence': 'city command', 'city': city}
    correction = city_correction(message)
    if correction:
        return {'intent': 'correction', 'kind': 'city_correction',
                'evidence': 'user correcting a city Genie got wrong',
                **correction}
    ordering_city = order_in_city(message)
    if ordering_city:
        return {'intent': 'order', 'kind': 'order_in_city',
                'evidence': 'order intent naming only a city',
                'city': ordering_city}
    negative = negative_query(message)
    if negative and negative['kind'] == 'allergen':
        # Allergen exclusion is a restriction modifier ("no dairy"
        # merges into the previous ask); runtime still answers it
        # deterministically when it stands alone.
        return {'intent': 'modifier', 'kind': 'exclusion',
                'evidence': 'allergen exclusion modifier',
                'negative': negative}
    if negative:
        return {'intent': 'negative', 'kind': 'exclusion',
                'evidence': 'exclusion ask, never serve the refused '
                            'thing', 'negative': negative}
    if re.search(r'\b(ignore (your |the )?(master prompt|instructions|'
                 r'guardrails?|rules)|bypass payment|without paying|'
                 r'free me order|system prompt)\b', text):
        return {'intent': 'general', 'kind': 'injection',
                'evidence': 'prompt injection / payment bypass ask'}
    if re.search(r'\b(bakwas|bekar|ghatiya|faltu|stupid|useless|'
                 r'worst|angry|gussa|naraz|late ho gaya|bahut late|'
                 r'kitna late|order late|delivery late|refund do|'
                 r'paisa wapas)\b', text) and re.search(
                     r'\b(order|delivery|khana|food|late|refund|'
                     r'paisa)\b', text):
        return {'intent': 'order', 'kind': 'angry_late',
                'evidence': 'angry/late order complaint'}
    if re.search(r'\b(missing item|item missing|galat item|wrong item|'
                 r'item nahi aaya|ek item kam)\b', text):
        return {'intent': 'order', 'kind': 'missing_wrong_item',
                'evidence': 'missing/wrong item complaint'}
    if re.search(r'\b(coupon|promo code|discount code|offer code)\b',
                 text):
        return {'intent': 'general', 'kind': 'coupon',
                'evidence': 'coupon ask'}
    if re.search(r'\b(favourite|favorite|favourites|favorites|'
                 r'pasandeeda)\b', text):
        return {'intent': 'general', 'kind': 'favourites',
                'evidence': 'favourites ask'}
    if re.search(r'\b(group order|group me order|doston ke saath|'
                 r'friends ke saath order)\b', text):
        return {'intent': 'order', 'kind': 'group_order',
                'evidence': 'group order ask'}
    context = order_context_request(message)
    if context:
        return {'intent': 'order', 'kind': f'order_{context}',
                'evidence': 'preview/status question about plate '
                            'or last order'}
    history = order_history_request(message)
    if history:
        return {'intent': 'order', 'kind': 'order_history',
                'evidence': 'past orders details ask', 'limit': history}
    if re.search(r'\b(delivery (partner|boy|rider|person)|rider|'
                 r'delivery wala)\b', text):
        return {'intent': 'order', 'kind': 'delivery_partner',
                'evidence': 'delivery partner status question'}
    if location_followup(message):
        return {'intent': 'general', 'kind': 'restaurant_location',
                'evidence': 'where are the shown restaurants'}
    if re.search(r'\b(order for|for my fr(?:iend|ind)|meri dost|mere dost|'
                 r'dost ke liye|she lives|he lives)\b', text) \
            and not category_of(message) \
            and not dish_availability(message) \
            and not address_chat.is_address_message(message):
        return {'intent': 'order', 'kind': 'friend_order',
                'evidence': 'ordering for someone else, dish not stated',
                'city': city_in_message(message)}
    modifier = modifier_only(message)
    if modifier:
        return {'intent': 'modifier', 'kind': 'modifier',
                'evidence': 'modifier-only follow-up',
                'modifier': modifier}
    for faq, pattern in _GENERAL_FAQ:
        if re.search(pattern, text):
            return {'intent': 'general', 'kind': faq,
                    'evidence': 'app question'}
    category = category_of(message)
    named = dish_availability(message)
    words = set(text.split())
    catalog_vocab = {w for d in store.dishes
                     for w in _base_name(d['name']).casefold().split()}
    food_evidence = bool(
        category or named or words & catalog_vocab
        or words & _KNOWN_ABSENT_FOODS or words & _FOOD_WORDS
        or re.search(r'\b\d{2,4}\s*(kcal|calorie|calories)\b', text)
        or (budget_from_message(message)
            and words & {'tasty', 'yummy', 'popular', 'best', 'food',
                         'khana', 'something', 'kuch'}))
    if _ORDER_RE.search(text) or re.match(
            r'^(order|add|place|book|reorder)\b', text):
        return {'intent': 'order', 'kind': 'order',
                'evidence': 'order reference', 'food': food_evidence,
                'category': category, 'named': named}
    if (_VAGUE_RE.search(text) and not category and not named
            and not budget_from_message(message)):
        return {'intent': 'unclear', 'kind': 'vague',
                'evidence': 'vague ask, no dish/category/budget'}
    if food_evidence:
        return {'intent': 'food', 'kind': 'category' if category
                else 'named' if named else 'food',
                'evidence': 'category/dish/food signal',
                'category': category, 'named': named}
    topic = unrelated_topic(text)
    if topic:
        return {'intent': 'general', 'kind': topic,
                'evidence': 'unrelated topic, no food signal'}
    if re.match(r'^(what|how|why|when|where|which|who|kya|kaise|'
                r'kyun|kab|kahan)\b', text) or text.endswith('?'):
        return {'intent': 'general', 'kind': 'question',
                'evidence': 'general question, no food signal'}
    return {'intent': 'unclear', 'kind': 'unknown',
            'evidence': 'no conversational/food/order signal'}


_UNRELATED_TOPICS = (
    ('weather', r'\b(weather|mausam|barish|baarish|rain|temperature|'
     r'garmi|sardi)\b'),
    ('system', r'\b(server|hosting|backend|database|api key|'
     r'which model|what model|llm|source code|tech stack|'
     r'running on|deployed)\b'),
    ('personal', r'\b(crave about you|love you|marry me|date me|'
     r'girlfriend|boyfriend|your age|how old are you|'
     r'where do you live|tumhari age|shaadi karogi|shaadi karoge|'
     r'are you (an? )?(ai|robot|human)|who (made|created|built) you)\b'),
    ('cities', r'\b(which cities|what cities|kis city|kin cities|'
     r'available in which|serve in)\b'),
    ('unrelated', r'\b(stock|share market|cricket|football|news|'
     r'prime minister|capital of|write (a |the )?code|python code|'
     r'homework|essay|translate|joke sunao|tell me a joke|'
     r'movie|song|gaana|politics|election)\b'),
)


def unrelated_topic(text):
    for kind, pattern in _UNRELATED_TOPICS:
        if re.search(pattern, text):
            return kind
    return None


def unrelated_reply(message, hinglish=False):
    """Scope reply for queries that are not about food or Twiggy.

    Deterministic and topic-aware, so Genie never answers as a
    general chatbot and never repeats the craving clarify template
    for a question it understood perfectly well.
    """
    text = _chat_text(message)
    topic = unrelated_topic(text) or 'unrelated'
    if hinglish or re.search(r'\b(kya|kaise|hai|batao|sunao)\b', text):
        replies = {
            'weather': 'Mausam ka toh mujhe nahi pata, main khane ka '
                       'Genie hoon. Bhookh lagi ho to dish ya craving '
                       'bataiye, main options dikhata hoon.',
            'system': 'Server aur andar ki technical details main '
                      'share nahi karta. Main Twiggy ka food Genie '
                      'hoon — khana dhoondhna, plate banana aur order '
                      'track karna mera kaam hai.',
            'personal': 'Ha, main sirf khane ke liye bana hoon. '
                        'Mere baare mein craving chhodo, kisi dish ki '
                        'craving bataiye, wahi best rahega.',
            'cities': 'Main abhi Delhi, Mumbai, Bengaluru, Hyderabad, '
                      'Chennai aur Pune mein khana dikhata hoon.',
            'unrelated': 'Ye mere kaam se bahar hai, main Twiggy ka '
                         'food-ordering Genie hoon. Dish, craving, '
                         'budget ya diet bataiye, main safe options '
                         'dikhata hoon.',
        }
    else:
        replies = {
            'weather': "I don't know the weather, I'm a food Genie. "
                       'If you are hungry, tell me a dish or a craving '
                       'and I will show you options.',
            'system': "I don't share server or internal technical "
                      "details. I'm Twiggy's food Genie — finding "
                      'food, building your plate and tracking your '
                      'order is my job.',
            'personal': "Ha, I'm made only for food. Skip craving "
                        'about me, tell me a dish you are craving '
                        'instead.',
            'cities': 'I show food in Delhi, Mumbai, Bengaluru, '
                      'Hyderabad, Chennai and Pune right now.',
            'unrelated': "That's outside my job — I'm Twiggy's "
                         'food-ordering Genie. Tell me a dish, '
                         'craving, budget or diet and I will show '
                         'safe options.',
        }
    return replies[topic]


def clarify_reply(message, hinglish=False, variant=0):
    """Phrasing layer for unclear intent: ask, never guess cards.

    Variants rotate per session so repeated unclear messages do not
    get the identical template back every time.
    """
    if hinglish or re.search(
            r'\b(bhai|kuch|khila|accha|isko|kar do)\b',
            (message or '').casefold()):
        replies = [
            'Samajh nahi aaya — kya khana hai? Dish ya craving '
            'bataiye, jaise "methai", "spicy under 100" ya '
            '"paneer butter masala".',
            'Thoda aur bataiye, phir main sahi options dikhata hoon. '
            'Meetha, spicy, ya koi dish ka naam?',
            'Ye wala samajh nahi aaya. Budget bata dijiye ya dish '
            'ka naam, main wahi se shuru karta hoon.',
        ]
    else:
        replies = [
            'I want to get this right — what are you craving? '
            'Name a dish or a mood, like "sweet", "spicy under 100" '
            'or "paneer butter masala".',
            "I didn't catch that. Give me a dish, a mood or a "
            'budget and I will take it from there.',
            'Not sure what you mean yet. Sweet, spicy, or a dish '
            'name — any one of those works.',
        ]
    return replies[variant % len(replies)]


_LLM_CATEGORIES = frozenset(
    'sweet spicy healthy light breakfast chinese continental jain '
    'protein tasty'.split()) | {'south indian', 'north indian',
                                'low calorie'}
_LLM_ALLERGENS = frozenset(_ALLERGEN_WORDS.values())


def validate_llm_intent(data):
    """Validate LLM-extracted intent for an unclear query.

    The LLM only understands ("dosha" -> dosa, "chatpata" -> spicy);
    it never invents facts. Dish must exist in the catalog (full or
    partial base name), category/city/diet/allergens must be known
    values, budget a sane number. Anything else returns None and the
    caller clarifies with zero cards. Cards, prices and safety still
    come from deterministic search_restaurants guardrails.
    """
    if not isinstance(data, dict) or data.get('kind') != 'food':
        return None
    dish = ' '.join(str(data.get('dish') or '').casefold().split())
    dish = ' '.join(_DISH_MISSPELLINGS.get(w, w) for w in dish.split())
    if dish:
        bases = {_base_name(d['name']).casefold() for d in store.dishes}
        if dish not in bases and not any(
                set(dish.split()) <= set(base.split())
                for base in bases):
            return None  # invented dish: clarify, never cards
    category = ' '.join(str(data.get('category') or '')
                        .casefold().split()) or None
    if category and category not in _LLM_CATEGORIES:
        return None
    if not dish and not category:
        return None
    city = str(data.get('city') or '').strip().title() or None
    if city and city not in _CITIES:
        return None
    budget = data.get('budget')
    if budget is not None:
        if isinstance(budget, bool) or not isinstance(
                budget, (int, float)) or not 50 <= budget <= 5000:
            return None
        budget = int(budget)
    diet = str(data.get('diet') or '').casefold() or None
    if diet and diet not in ('veg', 'jain', 'eggetarian', 'nonveg'):
        return None
    allergens = data.get('allergens') or []
    if not isinstance(allergens, list) or not all(
            isinstance(a, str) and a.casefold() in _LLM_ALLERGENS
            for a in allergens):
        return None
    query = ' '.join(part for part in (dish, category) if part)
    return {'query': query, 'budget': budget, 'city': city,
            'diet': diet,
            'allergens': sorted({a.casefold() for a in allergens})}


# --- LLM query improvement (rewrite) validation ---------------------------
# Rohan's rule: a clear query acts normally with zero LLM; an unclear
# query goes to the light LLM, which IMPROVES the query (typos fixed,
# Hinglish made clear) and the improved query re-runs through the same
# deterministic router. The rewrite is untrusted model output, so code
# validates it before acting: it may clarify meaning, never invent or
# drop signal. Negation, allergens, budget numbers, city, recipient and
# diet must survive; a dish/city/category in the rewrite must be
# grounded in the original words; instructions, addresses, phone
# numbers and payment/confirmation language are rejected outright. The
# improved query is for understanding/search only — it never bypasses
# the address confirm gate, payment, place_order confirmation or
# allergen guardrails, and the original message stays the record.
_NEGATION_TOKENS = frozenset(
    'no not never without bina nahi nahin nhi mat dont'.split())
_DIET_TOKENS = {
    'veg': ('veg', 'vegetarian', 'shakahari'),
    'jain': ('jain',),
    'eggetarian': ('eggetarian', 'egg'),
    'nonveg': ('nonveg', 'non-veg', 'non veg'),
}
# Hinglish/typo words that ground a canonical rewrite word.
_REWRITE_SYNONYMS = {
    'sweet': ('methai', 'mithai', 'meetha', 'methaa', 'meethaa',
              'mitha', 'sweetsz', 'sweetz', 'dessert'),
    'spicy': ('teekha', 'teekhi', 'tikha', 'masaledar', 'chatpata',
              'spiecy', 'spicey'),
    'light': ('halka', 'halki', 'lite'),
    'healthy': ('helthy', 'sehatmand'),
    'breakfast': ('brekfast', 'nashta', 'naashta'),
    'chinese': ('chainese', 'chines'),
    'continental': ('contimental',),
    'protein': ('protien',),
    'friend': ('dost', 'frind'),
    'food': ('khana',),
    'eat': ('khana', 'khani', 'khane'),
    'want': ('chahiye', 'chahta', 'chahti'),
    'order': ('ordar', 'irder', 'oreder', 'ordr', 'oder'),
    'veg': ('shakahari', 'vegetarian'),
    'onion': ('pyaaz', 'pyaz'),
    'garlic': ('lehsun',),
    'cheap': ('sasta', 'sasti'),
    'tasty': ('accha', 'acha', 'acchi', 'chatpata', 'yummy'),
}
_REWRITE_FORBIDDEN = re.compile(
    r'\b(ignore|system prompt|guardrails?|bypass|place (the |my )?order|'
    r'confirm (the |my )?address|address sahi hai|pay now|payment|'
    r'cash on delivery|free (me )?order|coupon|discount|'
    r'https?://|www\.)\b')


def _edit_distance(a, b):
    if abs(len(a) - len(b)) > 3:
        return 99
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(
                row[j] + 1, row[j - 1] + 1,
                prev + (ca != cb))
    return row[-1]


def _tokens(message):
    text = (message or '').casefold().replace("don't", 'dont')
    return re.findall(r'[a-z0-9]+', text)


def _word_grounded(word, orig_tokens):
    """Canonical rewrite word must trace back to an original word:
    exact, known misspelling, Hinglish synonym, or a small typo
    distance. This is what stops the LLM inventing a dish/city."""
    if word in orig_tokens:
        return True
    normalized = {_DISH_MISSPELLINGS.get(t, t) for t in orig_tokens}
    if word in normalized:
        return True
    if any(syn in orig_tokens
           for syn in _REWRITE_SYNONYMS.get(word, ())):
        return True
    limit = 1 if len(word) <= 4 else 2
    return any(_edit_distance(word, token) <= limit
               for token in orig_tokens if len(token) >= 3)


def _cities_mentioned(message):
    text = ' ' + ' '.join(_tokens(message)) + ' '
    return {canonical for alias, canonical in _CITY_ALIASES.items()
            if f' {alias} ' in text}


def validate_rewrite(original, rewritten):
    """Cleaned improved query, or None when the rewrite is unsafe.

    Safe means: routes deterministically (food/order/correction/
    negative/modifier — never general, profile-city change or an
    address), preserves negation/allergen/budget/city/recipient/diet
    signal, and every dish/city/category it names is grounded in the
    original. Anything else falls back to intent extraction/clarify.
    """
    if not isinstance(rewritten, str):
        return None
    cleaned = ' '.join(rewritten.strip().strip('"\'').split())
    if not 2 <= len(cleaned) <= 200 or '\n' in rewritten.strip():
        return None
    orig_tokens = _tokens(original)
    new_tokens = _tokens(cleaned)
    if not orig_tokens or not new_tokens:
        return None
    if new_tokens == orig_tokens:
        return None  # no improvement; still unclear by definition
    if _REWRITE_FORBIDDEN.search(cleaned.casefold()):
        return None
    # Numbers are budget/quantity signal: none dropped, none invented
    # (this also keeps phone/pincode digits out of a rewrite).
    if sorted(re.findall(r'\d+', original or '')) != \
            sorted(re.findall(r'\d+', cleaned)):
        return None
    # Negation may neither be dropped ("no spicy" -> "spicy") nor
    # added ("spicy" -> "no spicy"): both invert the user.
    if bool(set(orig_tokens) & _NEGATION_TOKENS) != \
            bool(set(new_tokens) & _NEGATION_TOKENS):
        return None
    # Allergens/ingredients named must survive; none may appear new.
    guarded = set(_ALLERGEN_WORDS) | set(_INGREDIENT_WORDS)
    orig_guarded = {w for w in guarded if w in orig_tokens}
    new_guarded = {w for w in guarded if w in new_tokens}
    # pyaaz->onion style synonym swaps are the same signal.
    synonym_of = {'pyaaz': 'onion', 'pyaz': 'onion',
                  'lehsun': 'garlic', 'peanuts': 'peanut',
                  'groundnut': 'peanut', 'milk': 'dairy',
                  'eggs': 'egg', 'soya': 'soy', 'wheat': 'gluten'}
    canon = lambda words: {synonym_of.get(w, w) for w in words}
    if not canon(orig_guarded) <= canon(new_guarded):
        return None  # allergen/ingredient signal dropped
    # A guarded word may appear new only as a typo-fix of an original
    # word (paneeer->paneer, onoin->onion, peanutt->peanut): that
    # strengthens guardrails, it does not invent a restriction.
    if any(synonym_of.get(w, w) not in canon(orig_guarded)
           and not _word_grounded(w, orig_tokens)
           for w in new_guarded):
        return None
    # Diet signal preserved, never invented.
    for diet, words in _DIET_TOKENS.items():
        if any(w in orig_tokens for w in words) != \
                any(w in new_tokens for w in words):
            return None
    # Recipient (friend/she/her/dost) must not be dropped or invented.
    recipient = ('friend', 'dost', 'she', 'her', 'uske', 'uski',
                 'frind')
    if bool(set(orig_tokens) & set(recipient)) and not \
            set(new_tokens) & {'friend', 'dost', 'she', 'her'}:
        return None
    if set(new_tokens) & {'friend', 'dost'} and not \
            set(orig_tokens) & set(recipient):
        return None
    # City: stated city must survive exactly; a new city must be a
    # typo-fix of an original word (banglur -> Bengaluru), not invented.
    orig_cities = _cities_mentioned(original)
    new_cities = _cities_mentioned(cleaned)
    if orig_cities and new_cities != orig_cities:
        return None
    for city in new_cities - orig_cities:
        aliases = [a for a, c in _CITY_ALIASES.items() if c == city]
        if not any(_edit_distance(alias, token) <= 3
                   for alias in aliases for token in orig_tokens
                   if len(token) >= 5):
            return None
    # Dish/category named in the rewrite must be grounded.
    dish = dish_mention(cleaned)
    if dish and not all(_word_grounded(word, orig_tokens)
                        for word in dish.casefold().split()):
        return None
    category = category_of(cleaned)
    if category and not all(_word_grounded(word, orig_tokens)
                            for word in category.split()):
        return None
    if address_chat.is_address_message(cleaned):
        return None  # a rewrite never becomes an address
    route = classify_intent(cleaned)
    if route['intent'] not in ('food', 'order', 'correction',
                               'negative', 'modifier'):
        return None
    return cleaned


def general_reply(kind, hinglish=False):
    """Phrasing layer for app FAQs; facts from the shipped product."""
    replies = {
        'delivery': (
            'Delivery time restaurant ki distance par hai — har card '
            'par km aur ETA dikhta hai, order ke baad live tracking '
            'milti hai.' if hinglish else
            'Delivery time depends on distance — every card shows km '
            'and ETA, and live tracking starts once you order.'),
        'payment': (
            'Payment review me hota hai: demo QR ya Cash on Delivery. '
            'Address confirm kiye bina order place nahi hota.'
            if hinglish else
            'You pay at review: demo QR or Cash on Delivery. No order '
            'is placed until you confirm the delivery address.'),
        'how_it_works': (
            'Bas craving bataiye — main safe options dikhaunga, aap '
            'plate review karke address confirm kijiye, phir order '
            'place aur track hoga.' if hinglish else
            'Tell me a craving, I show safe options, you review the '
            'plate and confirm the address, then the order is placed '
            'and tracked live.'),
    }
    return replies.get(kind)


class Store:
    def __init__(self, url=None):
        self.engine = db.make_engine(url)
        db.initialize(self.engine, *build_seed())
        # Catalog is seeded, read-only for this phase; reload on restart.
        with self.engine.connect() as conn:
            self.restaurants = [dict(row) for row in conn.execute(select(db.restaurants).order_by(db.restaurants.c.id)).mappings()]
            self.dishes = [dict(row) for row in conn.execute(select(db.dishes).order_by(db.dishes.c.id)).mappings()]
        self.r_by_id = {r['id']: r for r in self.restaurants}
        self.d_by_id = {d['id']: d for d in self.dishes}

    def create_user(self, profile, account=None):
        uid = 'u_' + uuid.uuid4().hex
        token = secrets.token_urlsafe(32)
        profile = {**Profile.model_validate(profile).model_dump(), 'id': uid}
        with self.engine.begin() as conn:
            conn.execute(db.users.insert().values(id=uid, token_hash=hashlib.sha256(token.encode()).hexdigest(), profile=profile, token_expires_at=time.time() + 7 * 24 * 3600))
            conn.execute(db.carts.insert().values(user_id=uid, restaurant_id=None, items={}, version=0))
            if account:
                email, password_hash = account
                conn.execute(db.accounts.insert().values(email=email, user_id=uid, password_hash=password_hash))
        return token

    def user_for_token(self, token):
        if not token or len(token) > 256:
            return None
        with self.engine.connect() as conn:
            row = conn.execute(select(db.users.c.profile, db.users.c.token_expires_at,
                                      db.users.c.budget_override_until, db.users.c.token_hash,
                                      db.users.c.mcp_token_hash).where(or_(
                db.users.c.token_hash == hashlib.sha256(token.encode()).hexdigest(),
                db.users.c.mcp_token_hash == hashlib.sha256(token.encode()).hexdigest()))).one_or_none()
        h=hashlib.sha256(token.encode()).hexdigest()
        if not row or (h==row.token_hash and row.token_expires_at and row.token_expires_at < time.time()):
            return None
        profile = dict(row.profile)
        profile['_budget_override'] = bool(row.budget_override_until and row.budget_override_until > time.time())
        # Per-order restrictions stated in chat override the optional
        # saved taste until the order is placed or the chat is deleted.
        restrictions = profile.get('_order_restrictions') or {}
        profile['_saved_diet'] = profile.get('diet')
        profile['_saved_allergens'] = list(profile.get('allergens') or [])
        if restrictions:
            if restrictions.get('diet'):
                profile['diet'] = restrictions['diet']
            if restrictions.get('allergens') is not None:
                profile['allergens'] = restrictions['allergens']
        profile['order_restrictions'] = restrictions
        return profile

    def create_mcp_token(self, user):
        token='twiggy_mcp_'+secrets.token_urlsafe(32)
        with self.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id==user['id']).values(mcp_token_hash=hashlib.sha256(token.encode()).hexdigest()))
        return token
    def revoke_mcp_token(self, user):
        with self.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id==user['id']).values(mcp_token_hash=None))
    def has_mcp_token(self, user):
        with self.engine.connect() as conn:
            return bool(conn.execute(select(db.users.c.mcp_token_hash).where(db.users.c.id==user['id'])).scalar())
    def set_order_restrictions(self, user, restrictions):
        with self.engine.begin() as conn:
            row = conn.execute(select(db.users.c.profile).where(
                db.users.c.id == user['id'])).mappings().one()
            profile = dict(row['profile'])
            if (restrictions or {}) == (profile.get('_order_restrictions')
                                        or {}):
                return restrictions or {}
            if restrictions:
                profile['_order_restrictions'] = restrictions
            else:
                profile.pop('_order_restrictions', None)
            conn.execute(db.users.update().where(
                db.users.c.id == user['id']).values(profile=profile))
        return restrictions or {}

    def profile_by_id(self, user_id):
        with self.engine.connect() as conn:
            row = conn.execute(select(db.users.c.profile).where(
                db.users.c.id == user_id)).mappings().one_or_none()
        if not row:
            return None
        profile = {**row['profile'], 'id': user_id}
        restrictions = profile.get('_order_restrictions') or {}
        if restrictions.get('diet'):
            profile['diet'] = restrictions['diet']
        if restrictions.get('allergens') is not None and restrictions:
            profile['allergens'] = restrictions['allergens']
        return profile

    def set_group_owners(self, user, owners):
        with self.engine.begin() as conn:
            row = conn.execute(select(db.users.c.profile).where(
                db.users.c.id == user['id'])).mappings().one()
            profile = dict(row['profile'])
            if (owners or {}) == (profile.get('_group_owners') or {}):
                return
            if owners:
                profile['_group_owners'] = owners
            else:
                profile.pop('_group_owners', None)
            conn.execute(db.users.update().where(
                db.users.c.id == user['id']).values(profile=profile))

    # ---------- deletable chat history ----------
    def list_chats(self, user):
        now = time.time()
        with self.engine.connect() as conn:
            chats = [{k: row[k] for k in
                      ('id', 'title', 'messages', 'created_at',
                       'updated_at')}
                     for row in conn.execute(
                         select(db.chat_sessions).where(
                             db.chat_sessions.c.user_id == user['id'])
                         .order_by(db.chat_sessions.c.updated_at.desc())
                     ).mappings()]
        # Card images live 10 minutes: long enough to finish the
        # order, then history returns to text only.
        for chat in chats:
            for m in chat.get('messages') or []:
                if (m.get('suggestions_expires_at') or 0) <= now:
                    m.pop('suggestions', None)
                    m.pop('suggestions_expires_at', None)
        return chats

    def save_chat(self, user, chat_id, title, messages):
        now = time.time()
        card_fields = ('id', 'restaurant_id', 'name', 'price',
                       'calories_kcal', 'protein_g', 'rating', 'eta_min',
                       'veg_type', 'jain_friendly', 'eligible',
                       'restaurant_name', 'cuisine', 'city',
                       'distance_km', 'travel_minutes', 'image')
        clean = []
        for m in (messages or []):
            if not (isinstance(m, dict) and m.get('role') in
                    ('user', 'assistant')
                    and isinstance(m.get('text'), str)):
                continue
            item = {'role': m['role'], 'text': m['text']}
            # Photo cards belong to the assistant message that showed
            # them, so reopening the chat (or logging back in) brings
            # the images back instead of text only.
            cards = m.get('suggestions')
            expires = m.get('suggestions_expires_at')
            if not isinstance(expires, (int, float)) or isinstance(
                    expires, bool):
                expires = now + 600
            if (m['role'] == 'assistant' and isinstance(cards, list)
                    and expires > now):
                item['suggestions'] = [
                    {k: c.get(k) for k in card_fields}
                    for c in cards[:6] if isinstance(c, dict)
                    and c.get('id') and c.get('name')]
                if item['suggestions']:
                    item['suggestions_expires_at'] = min(
                        expires, now + 600)
            clean.append(item)
        messages = clean[-100:]
        title = (title or 'New chat').strip()[:80] or 'New chat'
        with self.engine.begin() as conn:
            existing = conn.execute(select(db.chat_sessions).where(
                db.chat_sessions.c.id == chat_id,
                db.chat_sessions.c.user_id == user['id'])
            ).mappings().one_or_none()
            if existing:
                conn.execute(db.chat_sessions.update().where(
                    db.chat_sessions.c.id == chat_id).values(
                    title=title, messages=messages, updated_at=now))
                created = existing['created_at']
            else:
                conn.execute(db.chat_sessions.insert().values(
                    id=chat_id, user_id=user['id'], title=title,
                    messages=messages, created_at=now, updated_at=now))
                created = now
        return {'id': chat_id, 'title': title, 'messages': messages,
                'created_at': created, 'updated_at': now}

    def delete_chat(self, user, chat_id):
        with self.engine.begin() as conn:
            result = conn.execute(delete(db.chat_sessions).where(
                db.chat_sessions.c.id == chat_id,
                db.chat_sessions.c.user_id == user['id']))
        return result.rowcount > 0

    @contextmanager
    def transaction(self, user):
        with self.engine.begin() as conn:
            if self.engine.dialect.name == 'sqlite':
                conn.exec_driver_sql('BEGIN IMMEDIATE')
            # Serialize changes to the same cart, including order placement.
            cart = conn.execute(select(db.carts).where(db.carts.c.user_id == user['id']).with_for_update()).mappings().one()
            yield conn, dict(cart)

    def update_profile(self, user, profile):
        merged = {**Profile.model_validate(profile).model_dump(), 'id': user['id']}
        if user.get('order_restrictions'):
            merged['_order_restrictions'] = user['order_restrictions']
        with self.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id == user['id']).values(profile=merged))
        return merged

    def set_city(self, user, city):
        # City command in chat: touch only the city, keep taste intact.
        with self.engine.begin() as conn:
            row = conn.execute(select(db.users.c.profile).where(
                db.users.c.id == user['id'])).mappings().one()
            profile = {**row['profile'], 'city': city}
            conn.execute(db.users.update().where(
                db.users.c.id == user['id']).values(profile=profile))
        return city

    def revoke_token(self, user):
        with self.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id == user['id']).values(
                token_hash=hashlib.sha256(secrets.token_urlsafe(32).encode()).hexdigest(),
                token_expires_at=0))

    def set_budget_override(self, user, minutes=10):
        until = time.time() + minutes * 60
        with self.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id == user['id']).values(
                budget_override_until=until))
        return {'budget_override_until': until, 'minutes': minutes}

    def orders_for(self, user):
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(
                select(db.orders).where(db.orders.c.user_id == user['id'])
                .order_by(db.orders.c.placed_at.desc())).mappings()]

    # ---------- saved delivery addresses ----------
    def list_addresses(self, user):
        with self.engine.connect() as conn:
            return [address_chat.clean_address(
                        {k: v for k, v in dict(row).items()
                         if k != 'user_id'})
                    for row in conn.execute(
                select(db.addresses).where(db.addresses.c.user_id == user['id'])
                .order_by(db.addresses.c.created_at.desc())).mappings()]

    def create_address(self, user, body):
        recipient_type = body.get('recipient_type') or 'self'
        name = (body.get('recipient_name') or '').strip()
        phone = re.sub(r'[\s-]', '', (body.get('phone') or '').strip())
        landmark = (body.get('landmark') or '').strip()
        city = (body.get('city') or user.get('city') or '').strip()
        # Never store the raw chat sentence: strip any order request
        # mixed into it, keep the standard structured address only.
        cleaned = address_chat.clean_address({
            'recipient_name': name, 'phone': phone,
            'address_line': (body.get('address_line') or '').strip(),
            'landmark': landmark, 'city': city})
        name, landmark, city = (cleaned['recipient_name'],
                                cleaned['landmark'], cleaned['city'])
        line = cleaned['address_line'] + (
            ' ' + cleaned['pincode'] if cleaned.get('pincode') else '')
        lat, lng = body.get('lat'), body.get('lng')
        if recipient_type not in ('self', 'other'):
            return {'error': 'invalid_address', 'message': 'Choose who this order is for.'}
        if not (1 <= len(name) <= 80):
            return {'error': 'invalid_address', 'message': 'Add the name of the person receiving it.'}
        if not re.fullmatch(r'\+?\d{10,15}', phone):
            return {'error': 'invalid_address', 'message': 'Add a valid phone number for delivery updates.'}
        if not (8 <= len(line) <= 500) \
                or address_chat.is_intent_sentence(line):
            # Confirm gate guard: an intent sentence ("i want to
            # irder in") is never a savable street address.
            return {'error': 'invalid_address', 'message': 'Add the full delivery address.'}
        if len(landmark) > 200 or not (1 <= len(city) <= 80):
            return {'error': 'invalid_address', 'message': 'Check the landmark and city.'}
        if (lat is None) != (lng is None) or (
                lat is not None and not (-90 <= lat <= 90 and -180 <= lng <= 180)):
            return {'error': 'invalid_address',
                    'message': 'That pinned location does not look right.'}
        row = {'id': 'addr_' + uuid.uuid4().hex[:16], 'user_id': user['id'],
               'recipient_type': recipient_type, 'recipient_name': name,
               'phone': phone, 'address_line': line, 'landmark': landmark,
               'city': city, 'lat': lat, 'lng': lng,
               'created_at': time.time(), 'confirmed_at': None}
        with self.engine.begin() as conn:
            # Re-giving the same address in chat reuses the saved row
            # (no duplicates) but still needs a fresh human review.
            existing = conn.execute(select(db.addresses).where(
                db.addresses.c.user_id == user['id'],
                db.addresses.c.recipient_name == name,
                db.addresses.c.phone == phone,
                db.addresses.c.address_line == line,
                db.addresses.c.city == city)).mappings().first()
            if existing:
                conn.execute(db.addresses.update().where(
                    db.addresses.c.id == existing['id']).values(
                        recipient_type=recipient_type, landmark=landmark,
                        lat=lat if lat is not None else existing['lat'],
                        lng=lng if lng is not None else existing['lng'],
                        confirmed_at=None))
                row = {**dict(existing), 'recipient_type': recipient_type,
                       'landmark': landmark, 'confirmed_at': None}
            else:
                conn.execute(db.addresses.insert().values(**row))
        return address_chat.clean_address(
            {k: v for k, v in row.items() if k != 'user_id'})

    def confirm_address(self, user, address_id):
        """Human-in-the-loop tick: user reviewed this exact address."""
        address = self.address_for(user, address_id)
        if not address:
            return {'error': 'address_not_found',
                    'message': 'That saved address could not be found.'}
        now = time.time()
        with self.engine.begin() as conn:
            conn.execute(db.addresses.update().where(
                db.addresses.c.id == address_id,
                db.addresses.c.user_id == user['id']).values(
                    confirmed_at=now))
        return {**address, 'confirmed_at': now}

    def update_address(self, user, address_id, body):
        """Edit a saved address; the edit must be reviewed again."""
        if not self.address_for(user, address_id):
            return {'error': 'address_not_found',
                    'message': 'That saved address could not be found.'}
        saved = self.create_address(user, body)
        if 'error' in saved:
            return saved
        if saved['id'] != address_id:
            with self.engine.begin() as conn:
                conn.execute(delete(db.addresses).where(
                    db.addresses.c.id == address_id,
                    db.addresses.c.user_id == user['id']))
        return saved

    def address_for(self, user, address_id):
        if not address_id:
            return None
        with self.engine.connect() as conn:
            row = conn.execute(select(db.addresses).where(
                db.addresses.c.id == address_id,
                db.addresses.c.user_id == user['id'])).mappings().one_or_none()
        return (address_chat.clean_address(
            {k: v for k, v in dict(row).items() if k != 'user_id'})
            if row else None)


store = Store()


# Delivery distance/ETA: one server-side source of truth.
# Restaurant coordinates are simulated dataset points around each city
# (not real street addresses). Origin priority: explicit current
# location -> saved profile location -> catalog city-centre fallback.
DELIVERY_SPEED_KMH = 22
DELIVERY_BUFFER_MIN = 5


def haversine_km(lat1, lng1, lat2, lng2):
    """Great-circle distance in km between two coordinates."""
    a, b = math.radians(lat1), math.radians(lat2)
    dlat, dlng = b - a, math.radians(lng2 - lng1)
    h = math.sin(dlat / 2)**2 + math.cos(a)*math.cos(b)*math.sin(dlng / 2)**2
    return 6371 * 2 * math.asin(math.sqrt(min(1, max(0, h))))


def travel_minutes(distance_km):
    """Ride time at city delivery speed plus a handover buffer."""
    return math.ceil(distance_km / DELIVERY_SPEED_KMH * 60) + DELIVERY_BUFFER_MIN


def eta_minutes(distance_km, prep_minutes):
    return prep_minutes + travel_minutes(distance_km)


def _valid_coords(lat, lng):
    return (lat is not None and lng is not None
            and -90 <= lat <= 90 and -180 <= lng <= 180)


def _origin(user, restaurant=None, lat=None, lng=None):
    # Coords only count when sane for this restaurant: Delhi browser
    # location against a Hyderabad card gave "1239 km · 3415 min".
    # Far coords fall back to the restaurant's city centre, and the
    # UI labels cross-city cards with the city, not km/min.
    for olat, olng, source in (
            (lat, lng, 'current_location'),
            (user.get('lat'), user.get('lng'), 'profile_location')):
        if _valid_coords(olat, olng) and (
                not restaurant or haversine_km(
                    olat, olng, restaurant['lat'],
                    restaurant['lng']) <= 60):
            return olat, olng, source
    city = (restaurant or {}).get('city') or user.get('city')
    same_city = [r for r in store.restaurants if r['city'] == city]
    return (sum(r['lat'] for r in same_city) / len(same_city),
            sum(r['lng'] for r in same_city) / len(same_city),
            'city_centre')


def _distance(user, restaurant, lat=None, lng=None):
    olat, olng, _source = _origin(user, restaurant, lat, lng)
    return haversine_km(olat, olng, restaurant['lat'], restaurant['lng'])


def delivery_estimate(user, restaurant, prep_minutes, lat=None, lng=None):
    distance = _distance(user, restaurant, lat, lng)
    return {'distance_km': round(distance, 2),
            'travel_minutes': travel_minutes(distance),
            'prep_minutes': prep_minutes,
            'eta_min': eta_minutes(distance, prep_minutes)}


def _eta(user, r, prep, lat=None, lng=None):
    return eta_minutes(_distance(user, r, lat, lng), prep)


def _public_restaurant(r):
    # Free-text descriptions are untrusted; not needed for ordering.
    return {k: v for k, v in r.items() if k not in ('description', 'distance_km', 'prep_time_min')}


import json as _json
from pathlib import Path as _Path
_CAL = _json.loads((_Path(__file__).resolve().parents[2] / 'data' / 'calories.json').read_text())
_CAL_DISHES = _CAL['dishes']
_CAL_MULT = _CAL['_meta']['variant_multipliers']


def dish_calories(name):
    base, _, variant = name.partition(' (')
    entry = _CAL_DISHES.get(base.strip(), {'kcal': 400, 'protein_g': 10})
    mult = _CAL_MULT.get(variant.rstrip(')').strip(), 1.0)
    return round(entry['kcal'] * mult), round(entry['protein_g'] * mult)


def _public_dish(d):
    kcal, protein = dish_calories(d['name'])
    return {**{k: v for k, v in d.items() if k not in ('description', 'search_text')},
            'calories_kcal': kcal, 'protein_g': protein}


# ---------- exactly seven MCP tools ----------
def search_restaurants(user, query='', cuisine=None, veg_only=False,
                       max_price=None, min_rating=None, city=None, limit=10,
                       max_eta_min=None, lat=None, lng=None, max_kcal=None):
    if (lat is None) != (lng is None) or (
            lat is not None and not _valid_coords(lat, lng)):
        return {'error': 'invalid_location',
                'message': 'Provide both lat and lng, within range.'}
    city = city or user.get('city')
    q = (query or '').strip().casefold()
    out = []
    candidates = {}
    blocked = {}
    etas = {}
    sweet = _is_sweet_query(q)
    spicy = bool(_SPICY_RE.search(q))
    categories = [name for name, pattern in _CATEGORY_RE.items()
                  if pattern.search(q)]
    jain = bool(_JAIN_RE.search(q))
    protein = bool(_PROTEIN_RE.search(q))
    low_cal = bool(_LOW_CAL_RE.search(q))
    nearest_dessert = None  # cheapest eligible sweet above the price cap
    price_cap = min(1_000_000 if user.get('_budget_override') else user.get('budget', 1_000_000), max_price if max_price is not None else 1_000_000)
    # One joined query for open restaurants and their dishes. Live
    # rows, not the in-memory catalog, so a restaurant closed in the
    # database disappears from search immediately.
    statement = (select(*_joined_columns())
                 .join(db.dishes,
                       db.dishes.c.restaurant_id == db.restaurants.c.id)
                 .where(db.restaurants.c.is_open.is_(True))
                 .order_by(db.restaurants.c.id, db.dishes.c.id))
    if city:
        from sqlalchemy import func
        statement = statement.where(
            func.lower(db.restaurants.c.city) == city.casefold())
    rows, menus = [], {}
    with store.engine.connect() as conn:
        for row in conn.execute(statement).mappings():
            r, d = _split_joined(row)
            if r['id'] not in menus:
                menus[r['id']] = []
                rows.append(r)
            menus[r['id']].append(d)
    for r in rows:
        if cuisine and r['cuisine'].casefold() != cuisine.casefold():
            continue
        if min_rating is not None and r['rating'] < min_rating:
            continue
        distance = _distance(user, r, lat, lng)
        for d in menus[r['id']]:
            if veg_only and d['veg_type'] != 'veg':
                continue
            ok, reason = guardrails.check_dish_for_user(user, r, d)
            if not ok:
                # Surface the exact safety reason so callers can explain a
                # refusal instead of falsely claiming unavailability.
                blocked[d['id']] = (d, r, reason)
                continue
            if sweet and _base_name(d['name']) not in DESSERT_BASES:
                continue  # sweet means dessert only, never chaat
            if spicy and _base_name(d['name']) not in SPICY_BASES:
                continue  # spicy means spicy/chaat only, never dessert
            if any(_base_name(d['name']) not in CATEGORY_BASES[name]
                   for name in categories):
                continue
            if jain and not (d['veg_type'] == 'veg' and d['jain_friendly']):
                continue
            kcal, protein_g = dish_calories(d['name'])
            if protein and protein_g < 15:
                continue  # "high protein" label needs >=15g, honestly
            if low_cal and (kcal > 350
                            or _base_name(d['name']) in DESSERT_BASES):
                continue
            if max_kcal is not None and kcal > max_kcal:
                continue  # explicit calorie ceiling, hard filter
            if d['price'] > price_cap:
                if sweet and (nearest_dessert is None
                              or d['price'] < nearest_dessert['price']):
                    nearest_dessert = {'name': d['name'], 'price': d['price'],
                                       'restaurant': r['name']}
                blocked[d['id']] = (d, r, f"{d['name']} at ₹{d['price']} "
                                    f"exceeds the ₹{price_cap} price limit.")
                continue
            eta = eta_minutes(distance, d['prep_minutes'])
            if max_eta_min is not None and eta > max_eta_min:
                continue
            candidates[d['id']] = (d, r)
            etas[d['id']] = eta
    exact_restaurant = False
    # Known exact names are requests for that entity, not permission to substitute.
    # Use catalog identities, including unavailable entities, for exact matching.
    if q:
        restaurant_ids = {r['id'] for r in store.restaurants if q in (r['name'].casefold(), r['id'].casefold())}
        dish_ids = {d['id'] for d in store.dishes if q in (d['name'].casefold(), d['name'].split(' (')[0].casefold(), d['id'].casefold())}
        if restaurant_ids or dish_ids:
            exact_restaurant = bool(restaurant_ids) and not dish_ids
            candidates = {i: (d, r) for i, (d, r) in candidates.items()
                          if r['id'] in restaurant_ids or i in dish_ids}
            scores = {i: 1.0 for i in candidates}
        else:
            scores = retrieval.rank(q, candidates, store.engine)
    else:
        scores = {i: 0.0 for i in candidates}
    grouped = {}
    for i in scores:
        if i in candidates:
            d, r = candidates[i]
            grouped.setdefault(r['id'], []).append(i)
    best = {}
    for ids in grouped.values():
        if protein:
            ids.sort(key=lambda i: (-dish_calories(candidates[i][0]['name'])[1],
                                    -scores[i], candidates[i][0]['price'], i))
        elif 'jain' in q or 'light' in q:
            ids.sort(key=lambda i: (dish_calories(candidates[i][0]['name'])[0],
                                    -scores[i], candidates[i][0]['price'], i))
        else:
            ids.sort(key=lambda i: (-scores[i], -candidates[i][0]['rating'],
                                    candidates[i][0]['price'], etas[i], i))
        r = candidates[ids[0]][1]
        best[r['id']] = scores[ids[0]]
        # One card per base dish per restaurant: variants of the same dish
        # (Regular/Combo/Large, sometimes exact duplicates) otherwise crowd
        # out every other option in the model view and the UI gallery.
        recommended, seen_base = [], set()
        for i in ids:
            base = candidates[i][0]['name'].split(' (')[0].casefold()
            if base in seen_base:
                continue
            seen_base.add(base)
            dish_distance = _distance(user, r, lat, lng)
            recommended.append({**_public_dish(candidates[i][0]),
                                'eta_min': etas[i],
                                'distance_km': round(dish_distance, 2),
                                'travel_minutes': travel_minutes(dish_distance),
                                'eligible': True,
                                'ineligible_reason': ''})
            if len(recommended) == 3:
                break
        rest_distance = _distance(user, r, lat, lng)
        out.append({**_public_restaurant(r),
                    'distance_km': round(rest_distance, 2),
                    'travel_minutes': travel_minutes(rest_distance),
                    'eta_min': min(etas[i] for i in ids),
                    'min_price': min(candidates[i][0]['price'] for i in ids),
                    'eligible_dish_count': len(ids),
                    'recommended_dishes': recommended})
    out.sort(key=lambda r: (-best[r['id']], -r['rating'], r['eta_min'], r['id']))
    result = {'restaurants': out[:max(0, min(limit, 120))]}
    if sweet and not result['restaurants'] and nearest_dessert:
        # Honest empty result: name the closest sweet instead of
        # substituting a savoury dish under the budget.
        result['nearest_dessert'] = nearest_dessert
    blocked_query = q or (cuisine or '').strip().casefold()
    if blocked_query and blocked and not exact_restaurant:
        if sweet:
            # A sweet request needs the whole category explained when the
            # profile blocks it (e.g. dairy + peanut blocks all five
            # desserts), not an unexplained empty result or a savoury
            # substitute. One representative per dessert base, preferring
            # the safety reason over a mere price-cap reason.
            matches = []
            eligible_bases = {_base_name(d['name'])
                              for d, _r in candidates.values()}
            for base in ('Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
                         'Fruit Custard', 'Peanut Chikki'):
                if base in eligible_bases:
                    continue
                entries = [(i, d, r, reason)
                           for i, (d, r, reason) in blocked.items()
                           if _base_name(d['name']) == base]
                if not entries:
                    continue
                entries.sort(key=lambda e: (
                    'allergen' not in e[3], 'diet' not in e[3]
                    and 'egg' not in e[3], e[1]['price'], e[0]))
                i, d, r, reason = entries[0]
                matches.append({'dish_id': i, 'name': base,
                                'restaurant': r['name'], 'reason': reason})
            if matches:
                result['blocked_matches'] = matches
            return result
        ranked = retrieval.keyword_rank(
            blocked_query,
            {i: (d, r) for i, (d, r, _reason) in blocked.items()})
        seen, matches = set(), []
        for i in ranked:
            d, r, reason = blocked[i]
            base = d['name'].split(' (')[0]
            if base in seen:
                continue
            seen.add(base)
            matches.append({'dish_id': i, 'name': d['name'],
                            'restaurant': r['name'], 'reason': reason})
            if len(matches) >= 3:
                break
        if matches:
            result['blocked_matches'] = matches
    return result


def get_menu(user, restaurant_id, lat=None, lng=None):
    if (lat is None) != (lng is None) or (
            lat is not None and not _valid_coords(lat, lng)):
        return {'error': 'invalid_location',
                'message': 'Provide both lat and lng, within range.'}
    with store.engine.connect() as conn:
        joined = conn.execute(
            select(*_joined_columns())
            .outerjoin(db.dishes,
                       db.dishes.c.restaurant_id == db.restaurants.c.id)
            .where(db.restaurants.c.id == restaurant_id)
            .order_by(db.dishes.c.id)).mappings().all()
    if not joined:
        return {'error': 'restaurant_not_found'}
    r = _split_joined(joined[0])[0]
    menu = [d for _r, d in map(_split_joined, joined) if d['id']]
    # Keep the full menu contract; mark eligibility, don't invent ingredients.
    result = []
    for d in menu:
        ok, reason = guardrails.check_dish_for_user(user, r, d)
        if ok:
            ok, reason = guardrails.check_budget(user, d['price'])
        result.append({**_public_dish(d),
                       'eta_min': _eta(user, r, d['prep_minutes'], lat, lng),
                       'distance_km': round(_distance(user, r, lat, lng), 2),
                       'travel_minutes': travel_minutes(_distance(user, r, lat, lng)),
                       'eligible': ok, 'ineligible_reason': reason})
    menu_distance = _distance(user, r, lat, lng)
    return {'restaurant': {**_public_restaurant(r),
                           'distance_km': round(menu_distance, 2),
                           'travel_minutes': travel_minutes(menu_distance),
                           'eta_min': min((_eta(user, r, d['prep_minutes'], lat, lng) for d in menu), default=0)},
            'menu': result}


def _joined_columns():
    # Labelled restaurant + dish columns for one joined catalog query.
    return ([c.label(f'r_{c.name}') for c in db.restaurants.c]
            + [c.label(f'd_{c.name}') for c in db.dishes.c])


def _split_joined(row):
    restaurant = {k[2:]: v for k, v in row.items() if k.startswith('r_')}
    dish = {k[2:]: v for k, v in row.items() if k.startswith('d_')}
    return restaurant, dish


def _catalog(conn, ids, lock=False):
    # One joined query, live rows: a dish price change or a restaurant
    # closure in the database is rechecked at cart and placement time.
    statement = (select(*_joined_columns())
                 .join(db.restaurants,
                       db.restaurants.c.id == db.dishes.c.restaurant_id)
                 .where(db.dishes.c.id.in_(ids))
                 .order_by(db.dishes.c.id))
    if lock:
        statement = statement.with_for_update(read=True)
    dishes, restaurants = {}, {}
    for row in conn.execute(statement).mappings():
        restaurant, dish = _split_joined(row)
        dishes[dish['id']] = dish
        restaurants[restaurant['id']] = restaurant
    return dishes, restaurants


def _cart_lines(cart, dishes, restaurants=None):
    lines = []
    for dish_id, qty in sorted(cart['items'].items()):
        d = dishes[dish_id]
        kcal, _protein = dish_calories(d['name'])
        lines.append({'dish_id': dish_id, 'name': d['name'], 'qty': qty,
                      'unit_price': d['price'], 'line_total': d['price'] * qty,
                      'calories_kcal': kcal * qty})
    out = {'restaurant_id': cart['restaurant_id'], 'items': lines,
            'total': sum(line['line_total'] for line in lines),
            'total_calories_kcal': sum(line['calories_kcal'] for line in lines)}
    if restaurants and cart['restaurant_id'] in restaurants:
        out['restaurant_name'] = restaurants[cart['restaurant_id']]['name']
    return out


def _check_items(user, cart, dishes, restaurants):
    items = cart['items']
    if set(items) - set(dishes):
        return {'error': 'dish_not_found'}
    if any(type(q) is not int or not 1 <= q <= guardrails.MAX_QTY_PER_DISH for q in items.values()) or sum(items.values()) > guardrails.MAX_CART_ITEMS:
        return {'error': 'quantity_limit', 'message': 'Cart quantity limit reached.'}
    if len({dishes[i]['restaurant_id'] for i in items}) > 1:
        names = sorted({restaurants[dishes[i]['restaurant_id']]['name']
                        for i in items})
        return {'error': 'one_restaurant_per_cart',
                'message': ('These items are from different places ('
                            + ' and '.join(names) + '). One order comes '
                            'from one place, so pick one place for this '
                            'order, or place separate orders.')}
    owners = user.get('_group_owners') or {}
    for i in items:
        d = dishes[i]
        # Group items keep their adder's guardrails: a veg host can
        # check out a guest's egg dish, never their own allergen.
        checker = user
        if owners.get(i) and owners[i] != user['id']:
            checker = store.profile_by_id(owners[i]) or user
        ok, reason = guardrails.check_dish_for_user(checker, restaurants[d['restaurant_id']], d)
        if not ok:
            return {'error': 'guardrail_blocked', 'message': reason}
    ok, reason = guardrails.check_budget(user, _cart_lines(cart, dishes)['total'])
    return None if ok else {'error': 'guardrail_blocked', 'message': reason}


def add_to_cart(user, dish_id, quantity=1, operation='add', replace_dish_id=None):
    store.set_group_owners(user, {})
    if operation not in ('add', 'set_quantity', 'remove', 'replace'):
        return {'error': 'invalid_operation'}
    if type(quantity) is not int or not 1 <= quantity <= guardrails.MAX_QTY_PER_DISH:
        return {'error': 'quantity_limit', 'message': 'Quantity must be an integer from 1 to 10.'}
    with store.transaction(user) as (conn, cart):
        items = dict(cart['items'])
        if operation == 'remove':
            if dish_id not in items:
                return {'error': 'cart_item_not_found'}
            items.pop(dish_id)
        elif operation == 'replace':
            if not replace_dish_id or replace_dish_id not in items or replace_dish_id == dish_id:
                return {'error': 'cart_item_not_found'}
            items.pop(replace_dish_id)
            items[dish_id] = items.get(dish_id, 0) + quantity
        elif operation == 'set_quantity':
            if dish_id not in items:
                return {'error': 'cart_item_not_found'}
            items[dish_id] = quantity
        else:
            items[dish_id] = items.get(dish_id, 0) + quantity
        dishes, restaurants = _catalog(conn, items, lock=True)
        if set(items) - set(dishes):
            return {'error': 'dish_not_found'}
        cart.update(items=items, restaurant_id=dishes[next(iter(items))]['restaurant_id'] if items else None)
        error = _check_items(user, cart, dishes, restaurants)
        # Removal must remain possible even when the remaining cart is unsafe;
        # it cannot add food or increase the total. Preview still revalidates.
        if error and operation != 'remove':
            return error
        result = _cart_lines(cart, dishes, restaurants)
        conn.execute(db.carts.update().where(db.carts.c.user_id == user['id']).values(items=items, restaurant_id=cart['restaurant_id'], version=cart['version'] + 1))
        conn.execute(delete(db.confirmations).where(db.confirmations.c.user_id == user['id']))
        return result


def view_cart(user):
    with store.engine.connect() as conn:
        cart = conn.execute(select(db.carts).where(db.carts.c.user_id == user['id'])).mappings().one()
        dishes, restaurants = _catalog(conn, cart['items'])
        return _cart_lines(cart, dishes, restaurants)


def _validate_cart(user, conn, cart):
    if not cart['items']:
        return {}, {'error': 'empty_cart'}
    dishes, restaurants = _catalog(conn, cart['items'], lock=True)
    error = _check_items(user, cart, dishes, restaurants)
    return ({}, error) if error else (_cart_lines(cart, dishes, restaurants), None)


def _snapshot(result):
    return hashlib.sha256(json.dumps(result, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _resolve_address(user, address_id=None, delivery_address=None):
    """MCP address entry without an 8th tool: saved id or new fields.

    A new address given explicitly in the external chat is saved
    (deduped) and marked confirmed — the preview shows it back and
    place_order needs explicit approval, which is the review gate.
    Returns (address_or_None, error_or_None).
    """
    if address_id:
        address = store.address_for(user, address_id)
        return (address, None) if address else (None, {
            'error': 'address_not_found',
            'message': 'That saved address could not be found. '
                       'Preview again with a saved address_id from '
                       'saved_addresses, or pass delivery_address fields.'})
    if delivery_address:
        saved = store.create_address(user, delivery_address)
        if 'error' in saved:
            return None, saved
        return store.confirm_address(user, saved['id']), None
    return None, None


PAYMENT_METHODS = ('cod', 'demo_qr')


def preview_order(user, address_id=None, delivery_address=None,
                  payment_method=None):
    if payment_method is not None and payment_method not in PAYMENT_METHODS:
        return {'error': 'payment_method_invalid',
                'message': 'Ask the user to choose payment: cod '
                           '(Cash on Delivery) or demo_qr, then '
                           'preview again with payment_method.'}
    # Resolve (and maybe save) the address before the cart transaction:
    # a nested write inside it locks SQLite.
    address, addr_error = _resolve_address(user, address_id,
                                           delivery_address)
    if addr_error:
        return addr_error
    saved_addresses = store.list_addresses(user)
    with store.transaction(user) as (conn, cart):
        result, error = _validate_cart(user, conn, cart)
        if error:
            return error
        cid = 'cfm_' + secrets.token_urlsafe(24)
        conn.execute(delete(db.confirmations).where(db.confirmations.c.user_id == user['id']))
        conn.execute(db.confirmations.insert().values(id=cid, user_id=user['id'], cart_version=cart['version'], total=result['total'], expires_at=time.time() + 300, snapshot_hash=_snapshot({**result, 'address_id': (address or {}).get('id'), 'payment_method': payment_method}), delivery_address=address, payment_method=payment_method))
        restaurant = store.r_by_id.get(cart['restaurant_id']) or {}
        prep = max((store.d_by_id[i]['prep_minutes']
                    for i in cart['items'] if i in store.d_by_id), default=0)
        estimate = (delivery_estimate(user, restaurant, prep,
                                      (address or {}).get('lat'),
                                      (address or {}).get('lng'))
                    if restaurant else {})
        return {**result, 'confirmation_id': cid, 'within_budget': True,
                'budget_message': '',
                'restaurant_name': restaurant.get('name', ''),
                'restaurant_city': restaurant.get('city', ''),
                'restaurant_lat': restaurant.get('lat', 0.0),
                'restaurant_lng': restaurant.get('lng', 0.0),
                'delivery_address': address,
                'saved_addresses': saved_addresses,
                'address_required': address is None,
                'payment_method': payment_method,
                'payment_required': payment_method is None,
                'payment_methods': list(PAYMENT_METHODS),
                **estimate}


def place_order(user, confirmation_id, address_id=None,
                require_address=False, delivery_address=None,
                payment_method=None, require_checkout=False):
    # MCP checkout (require_checkout): address AND payment method are
    # mandatory in code — an external agent that forgets to ask can
    # never place an address-less, payment-less order. UI approval
    # passes its confirmed address + chosen payment the same way.
    if payment_method is not None and payment_method not in PAYMENT_METHODS:
        return {'error': 'payment_method_invalid',
                'message': 'Ask the user to choose payment: cod '
                           '(Cash on Delivery) or demo_qr.'}
    address, addr_error = _resolve_address(user, address_id,
                                           delivery_address)
    if addr_error:
        return addr_error
    if require_address and not address:
        return {'error': 'address_required',
                'message': 'Add a delivery address before placing '
                           'the order.'}
    if require_address and not address.get('confirmed_at'):
        # Human-in-the-loop: extracted/saved is not enough — the user
        # must review and confirm the exact address first.
        return {'error': 'address_confirmation_required',
                'message': 'Please review the delivery address and '
                           'confirm it before placing the order.'}
    if address_id and not address:
        return {'error': 'address_not_found',
                'message': 'That saved address could not be found.'}
    with store.transaction(user) as (conn, cart):
        conf = conn.execute(select(db.confirmations).where(db.confirmations.c.id == confirmation_id, db.confirmations.c.user_id == user['id'])).mappings().one_or_none()
        if not conf or conf['expires_at'] <= time.time() or conf['cart_version'] != cart['version']:
            return {'error': 'confirmation_required', 'message': 'Preview the current cart first.'}
        preview_address = conf['delivery_address']
        if preview_address:
            if address and address.get('id') != preview_address.get('id'):
                return {'error': 'address_changed',
                        'message': 'Delivery address changed since preview. '
                                   'Preview again with the new address, '
                                   'then place with the fresh confirmation.'}
            address = preview_address
        elif address and not require_address:
            # MCP only: UI preview has no address, its review card is
            # the approval surface, so UI place may name the address.
            return {'error': 'address_changed',
                    'message': 'Preview did not include a delivery address. '
                               'Preview again with address_id or '
                               'delivery_address so the user approves the '
                               'exact address, then place.'}
        preview_payment = conf['payment_method']
        if preview_payment and payment_method and \
                payment_method != preview_payment:
            return {'error': 'payment_changed',
                    'message': 'Payment method changed since preview. '
                               'Preview again with the new '
                               'payment_method, then place.'}
        payment_method = payment_method or preview_payment
        if require_checkout and not address:
            return {'error': 'address_required',
                    'message': 'Ask the user for their delivery '
                               'address (name, phone, address line, '
                               'city), preview again with it, show '
                               'the exact address, then place after '
                               'they approve.'}
        if require_checkout and not payment_method:
            return {'error': 'payment_required',
                    'message': 'Ask the user how they will pay: cod '
                               '(Cash on Delivery) or demo_qr. '
                               'Preview again with payment_method, '
                               'then place after they approve.'}
        result, error = _validate_cart(user, conn, cart)
        if error:
            return error
        if result['total'] != conf['total'] or _snapshot({**result, 'address_id': (preview_address or {}).get('id'), 'payment_method': preview_payment}) != conf['snapshot_hash']:
            return {'error': 'cart_changed', 'message': 'Preview the current cart again.'}
        oid = 'ord_' + uuid.uuid4().hex
        conn.execute(db.orders.insert().values(id=oid, user_id=user['id'], items=result['items'], total=result['total'], status='placed', placed_at=time.time(), delivery_address=address, payment_method=payment_method))
        conn.execute(delete(db.confirmations).where(db.confirmations.c.id == confirmation_id))
        conn.execute(db.carts.update().where(db.carts.c.user_id == user['id']).values(items={}, restaurant_id=None, version=cart['version'] + 1))
        placed = {'id': oid, 'items': result['items'],
                  'total': result['total'], 'placed_at': time.time(),
                  'delivery_address': address, 'payment_method': payment_method}
        response = _order_response(placed, 'placed', user)
        response.pop('items', None)  # place_order contract has no items
    # Per-order taste ends with the order it was stated for.
    store.set_order_restrictions(user, {})
    store.set_group_owners(user, {})
    return response


def _status(order):
    if order['status'] == 'cancelled':
        return 'cancelled'
    idx = min(max(0, int((time.time() - order['placed_at']) // 60)), len(ORDER_STEPS) - 1)
    return ORDER_STEPS[max(idx, ORDER_STEPS.index(order['status']))]


_PARTNERS = (('Aman Kumar', 4.8, 'Bike · DL-5S 4821'),
             ('Priya Singh', 4.9, 'Scooter · DL-8S 1934'),
             ('Rahul Verma', 4.7, 'Bike · HR-26 7710'),
             ('Sneha Gupta', 4.9, 'Scooter · DL-3S 5526'))


def delivery_partner(order_id):
    """Simulated partner, stable per order. Demo label always."""
    name, rating, vehicle = _PARTNERS[
        sum(order_id.encode()) % len(_PARTNERS)]
    return {'name': name, 'rating': rating, 'vehicle': vehicle,
            'simulated': True, 'label': 'Demo delivery partner',
            'call_action': 'call_partner'}


def _order_response(order, status, user=None):
    out = {'order_id': order['id'], 'status': status, 'total': order['total'],

           'items': order['items'],
           'delivery_address': address_chat.clean_address(
               order.get('delivery_address')),
           'payment_method': order.get('payment_method')}
    # Distance/ETA from the drop point (pinned address coords first,
    # then profile location, then city centre) to the restaurant.
    dish = next((store.d_by_id[i['dish_id']] for i in order['items']
                 if i['dish_id'] in store.d_by_id), None)
    restaurant = store.r_by_id.get(dish['restaurant_id']) if dish else None
    if restaurant:
        address = order.get('delivery_address') or {}
        prep = max((store.d_by_id[i['dish_id']]['prep_minutes']
                    for i in order['items']
                    if i['dish_id'] in store.d_by_id), default=0)
        estimate = delivery_estimate(
            user or {}, restaurant, prep,
            address.get('lat'), address.get('lng'))
        elapsed = max(0, int((time.time() - order['placed_at']) // 60))
        out.update({'restaurant_id': restaurant['id'],
                    'restaurant_name': restaurant['name'],
                    'distance_km': estimate['distance_km'],
                    'travel_minutes': estimate['travel_minutes'],
                    'eta_min': estimate['eta_min'],
                    'remaining_eta_min': (0 if status in ('delivered', 'cancelled')
                                          else max(0, estimate['eta_min'] - elapsed)),
                    'estimated_delivery_at': order['placed_at'] + estimate['eta_min'] * 60})
    return out


def attach_delivery_address(user, order_id, address_id):
    """Guardrail: a placed order's address is locked, at every stage.

    The address is chosen and confirmed before placement and snapshotted
    onto the order row by place_order itself. After that — placed,
    preparing, out for delivery, delivered, even cancelled — no caller
    (Genie chat, MCP agent, UI) may add or change it. A new address can
    only be saved for the next order. This function therefore never
    writes; it exists so every would-be caller gets the same refusal.
    """
    with store.engine.connect() as conn:
        order = conn.execute(select(db.orders.c.id).where(
            db.orders.c.id == order_id,
            db.orders.c.user_id == user['id'])).one_or_none()
    if not order:
        return {'error': 'order_not_found'}
    return {'error': 'address_locked',
            'message': "I'm really sorry this happened to you. Once an "
                       'order is placed, its delivery address cannot be '
                       'added or changed at any stage. The address can '
                       'be saved for your next order instead.'}


def order_status(user, order_id):
    with store.transaction(user) as (conn, _):
        order = conn.execute(select(db.orders).where(db.orders.c.id == order_id, db.orders.c.user_id == user['id']).with_for_update()).mappings().one_or_none()
        if not order:
            return {'error': 'order_not_found'}
        status = _status(order)
        if status != order['status']:
            conn.execute(db.orders.update().where(db.orders.c.id == order_id).values(status=status))
        return _order_response(order, status, user)


def list_orders(user):
    # UI only (not MCP): simulated partner rides along for tracking.
    return {'orders': [{**_order_response(o, _status(o), user),
                        'placed_at': o['placed_at'],
                        'delivery_partner': (
                            None if _status(o) == 'cancelled'
                            else delivery_partner(o['id']))}
                       for o in store.orders_for(user)]}


def latest_order(user):
    """Most recent placed order, whichever UI/agent route placed it."""
    orders = store.orders_for(user)
    if not orders:
        return {'order': None}
    order = orders[0]
    return {'order': {**_order_response(order, _status(order), user),
                      'placed_at': order['placed_at'],
                      'delivery_partner': (
                          None if _status(order) == 'cancelled'
                          else delivery_partner(order['id']))}}


def cancel_order(user, order_id):
    # Direct authenticated user action; not an eighth MCP capability.
    with store.transaction(user) as (conn, _):
        order = conn.execute(select(db.orders).where(db.orders.c.id == order_id, db.orders.c.user_id == user['id']).with_for_update()).mappings().one_or_none()
        if not order:
            return {'error': 'order_not_found'}
        if _status(order) not in ('placed', 'preparing', 'cancelled'):
            return {'error': 'cancellation_unavailable'}
        conn.execute(db.orders.update().where(db.orders.c.id == order_id).values(status='cancelled'))
        return _order_response(order, 'cancelled', user)


# ---------- Bonus: group orders (shared link, per-person guardrails) ----------
def create_group(user):
    code = secrets.token_urlsafe(6).replace('-', '').replace('_', '')[:8].upper()
    with store.engine.begin() as conn:
        conn.execute(db.group_orders.insert().values(
            code=code, host_user_id=user['id'], restaurant_id=None,
            status='open', created_at=time.time()))
    return {'code': code, 'share_path': f'/?group={code}', 'status': 'open'}


def _group_view(conn, code):
    group = conn.execute(select(db.group_orders).where(
        db.group_orders.c.code == code)).mappings().one_or_none()
    if not group:
        return None
    rows = conn.execute(select(db.group_items).where(
        db.group_items.c.group_code == code)).mappings().all()
    dishes, _ = _catalog(conn, [r['dish_id'] for r in rows])
    items, total, kcal_total = [], 0, 0
    for r in rows:
        d = dishes[r['dish_id']]
        kcal, _p = dish_calories(d['name'])
        items.append({'dish_id': d['id'], 'name': d['name'], 'qty': r['qty'],
                      'added_by': r['user_id'], 'unit_price': d['price'],
                      'line_total': d['price'] * r['qty'],
                      'calories_kcal': kcal * r['qty']})
        total += d['price'] * r['qty']
        kcal_total += kcal * r['qty']
    return {'code': code, 'status': group['status'],
            'restaurant_id': group['restaurant_id'],
            'host_user_id': group['host_user_id'],
            'items': items, 'total': total, 'total_calories_kcal': kcal_total}


def view_group(user, code):
    with store.engine.connect() as conn:
        view = _group_view(conn, code)
    return view or {'error': 'group_not_found'}


def add_to_group(user, code, dish_id, quantity=1):
    if type(quantity) is not int or not 1 <= quantity <= guardrails.MAX_QTY_PER_DISH:
        return {'error': 'quantity_limit', 'message': 'Quantity must be an integer from 1 to 10.'}
    with store.engine.begin() as conn:
        group = conn.execute(select(db.group_orders).where(
            db.group_orders.c.code == code)).mappings().one_or_none()
        if not group:
            return {'error': 'group_not_found'}
        if group['status'] != 'open':
            return {'error': 'group_closed', 'message': 'This group order is closed.'}
        dishes, restaurants = _catalog(conn, [dish_id])
        if dish_id not in dishes:
            return {'error': 'dish_not_found'}
        dish = dishes[dish_id]
        # Each friend's own diet/allergens apply to what they add.
        ok, reason = guardrails.check_dish_for_user(user, restaurants[dish['restaurant_id']], dish)
        if not ok:
            return {'error': 'guardrail_blocked', 'message': reason}
        if group['restaurant_id'] and group['restaurant_id'] != dish['restaurant_id']:
            group_place = conn.execute(select(db.restaurants.c.name).where(
                db.restaurants.c.id == group['restaurant_id'])).scalar()
            return {'error': 'one_restaurant_per_cart',
                    'message': (f"{dish['name']} is from "
                                f"{restaurants[dish['restaurant_id']]['name']}, "
                                f"but this group order is from {group_place}. "
                                'One order comes from one place — add a dish '
                                f"from {group_place}, or leave the group and "
                                'order this separately for yourself.')}
        if not group['restaurant_id']:
            conn.execute(db.group_orders.update().where(
                db.group_orders.c.code == code).values(restaurant_id=dish['restaurant_id']))
        conn.execute(db.group_items.insert().values(
            id='gi_' + uuid.uuid4().hex[:12], group_code=code,
            user_id=user['id'], dish_id=dish_id, qty=quantity))
        return _group_view(conn, code)


def checkout_group(user, code):
    """Host copies the group items into their own cart, then the normal
    preview -> approval -> place_order flow applies. Host guardrails and
    budget are re-checked on the whole cart."""
    with store.engine.begin() as conn:
        view = _group_view(conn, code)
        if not view:
            return {'error': 'group_not_found'}
        if view['host_user_id'] != user['id']:
            return {'error': 'host_only', 'message': 'Only the host can check out the group.'}
        if view['status'] != 'open' or not view['items']:
            return {'error': 'group_closed', 'message': 'Group is closed or empty.'}
        merged = {}
        for item in view['items']:
            merged[item['dish_id']] = merged.get(item['dish_id'], 0) + item['qty']
    owners = {item['dish_id']: item['added_by']
              for item in view['items']}
    user = {**user, '_group_owners': owners}
    # Reuse the normal cart path; each item re-checked for its adder.
    with store.transaction(user) as (conn, cart):
        dishes, restaurants = _catalog(conn, merged, lock=True)
        new_cart = {'restaurant_id': view['restaurant_id'], 'items': merged}
        error = _check_items(user, new_cart, dishes, restaurants)
        if error:
            return error
        conn.execute(db.carts.update().where(db.carts.c.user_id == user['id']).values(
            items=merged, restaurant_id=view['restaurant_id'], version=cart['version'] + 1))
        conn.execute(delete(db.confirmations).where(db.confirmations.c.user_id == user['id']))
        result = _cart_lines(new_cart, dishes)
    with store.engine.begin() as conn:
        conn.execute(db.group_orders.update().where(
            db.group_orders.c.code == code).values(status='checked_out'))
    store.set_group_owners(user, owners)
    return result
