"""Delivery address given in chat, reviewed by a human before ordering.

The user types the address naturally ("deliver to Rohan, 22/413 Sarita
Vihar Delhi 110076, phone ...", "ye address pe bhejo, mere dost ke
liye") instead of filling a form. Deterministic extraction runs first;
an LLM extraction fills only the fields the parser could not find, and
every field is validated by the same rules as the address form before
anything is saved. Nothing here places an order: the extracted address
goes back as a review card and the user must confirm it ("Address sahi
hai" tick/button or in chat) before payment/placement unlocks.
"""
import json
import os
import re

CITIES = ('Delhi', 'Mumbai', 'Bengaluru', 'Bangalore', 'Hyderabad',
          'Chennai', 'Pune', 'Kolkata', 'Ahmedabad', 'Jaipur', 'Lucknow',
          'Noida', 'Gurgaon', 'Gurugram', 'Ghaziabad', 'Faridabad')

# Users type addresses fast, with typos: "adrss", "adress", "addres".
_ADDR_WORD = r'(?:address|adress|addres|adres|adrss|addrs|addr)'
_INTENT = re.compile(
    r'\b(deliver (?:it |this )?to|delivery ' + _ADDR_WORD + r'|my '
    + _ADDR_WORD + r'|mera (?:new |naya )?' + _ADDR_WORD + r'|meri (?:new |nayi )?' + _ADDR_WORD
    + r'|' + _ADDR_WORD + r' hai|' + _ADDR_WORD + r' he|ye '
    + _ADDR_WORD + r'|yeh ' + _ADDR_WORD + r'|is ' + _ADDR_WORD
    + r'|iss ' + _ADDR_WORD + r'|' + _ADDR_WORD + r' pe|'
    + _ADDR_WORD + r' par|' + _ADDR_WORD + r' mein|bhej do|bhejo|'
    r'bhej dena|send it to|ship to|' + _ADDR_WORD + r'\s*:|'
    r'pata hai|mera pata|my number is|mera number|number hai|'
    r'phone number is|mobile number is)\b', re.I)
_PHONE = re.compile(r'(?:\+91[\s-]?)?([6-9](?:[\s-]?\d){9})\b')
_PINCODE = re.compile(r'\b([1-9]\d{5})\b')
_CONFIRM = re.compile(
    r'\b(' + _ADDR_WORD + r' sahi hai|' + _ADDR_WORD + r' sahi he|'
    + _ADDR_WORD + r' theek hai|' + _ADDR_WORD + r' thik hai|'
    r'confirm ' + _ADDR_WORD + r'|' + _ADDR_WORD + r' confirm|'
    + _ADDR_WORD + r' correct|yes,? ' + _ADDR_WORD + r'|haan,? '
    + _ADDR_WORD + r'|' + _ADDR_WORD + r' ok|' + _ADDR_WORD
    + r' okay)\b', re.I)
_EDIT = re.compile(
    r'\b(address (?:change|badal|galat|edit|update)|change (?:the )?address|'
    r'phone (?:change|badal|galat)|number (?:change|badal|galat)|'
    r'galat address|address galat)\b', re.I)
_OTHER = re.compile(
    r'\b(someone else|my friend|a friend|mere dost|meri dost|dost ke liye|'
    r'friend ke liye|for him|for her|uske liye|unke liye|bhai ke liye|'
    r'behen ke liye|sister ke liye|brother ke liye)\b', re.I)
_LANDMARK = re.compile(
    r'\b(?:near|landmark\s*(?:is|:)?|ke paas|paas me|paas mein)\s+([^,.;]+)', re.I)
_NAME_PATTERNS = (
    re.compile(r'\bdeliver (?:it |this )?to\s+([A-Za-z][A-Za-z ]{0,40}?)(?:,|;|\d|$)'),
    re.compile(r'\bsend it to\s+([A-Za-z][A-Za-z ]{0,40}?)(?:,|;|\d|$)'),
    re.compile(r'\b(?:mera naam|my name is|name[:\s]+)\s*([A-Za-z][A-Za-z ]{0,40}?)(?:,|;|\d|$)'),
    re.compile(r'\b(?:mere dost|meri dost|my friend|dost)\s+([A-Za-z][A-Za-z]{1,30})\s+ke liye\b'),
    re.compile(r'\b([A-Z][a-z]{1,30})\s+ke liye\b'),
    re.compile(r'\bfor\s+(?:my friend\s+)?([A-Z][a-z]{1,30})(?:,|;|$)'),
    # "ye address pe bhejo: Aman, B-42 ..." — name right after trigger.
    re.compile(r'\b(?:bhejo|bhej do|address)\s*:\s*([A-Z][a-z]{1,30})\s*,'),
)
# Order requests mixed into the address sentence are not address:
# "i am live in the 22/413 Aali village sarita vihar i want you to
# order me something like chole bhature under 300, Delhi, phone ..."
_LIVE_PREFIX = re.compile(
    r'^(?:i\s+am|i\'m|i|main|mein)\s+'
    r'(?:live|living|stay|staying|reside|rehta|rehti)\s+'
    r'(?:in|at|mein|me)?\s*(?:the\s+)?', re.I)
_ORDER_CLAUSE = re.compile(
    r'\b(?:i\s+want\s+you\s+to\s+(?:order|irder|oreder|ordr)|'
    r'i\s+want\s+to\s+(?:order|irder|oreder|ordr|oder|eat)|'
    r'i\s+want\s+something|please\s+order|pls\s+order|order\s+me|'
    r'(?:order|irder|oreder|ordr)\s+(?:karo|kar\s+do|karna\s+hai)|'
    r'something\s+like\b.*?\bunder\s*\d+|mujhe\b.*?\bchahiye)\b.*$',
    re.I)
_BUDGET = re.compile(r'\bunder\s*(?:₹|rs\.?)?\s*\d+\b', re.I)
_TRIGGER_SEGMENT = re.compile(
    r'^(ye|yeh|is|iss)?\s*(address\s*)?(pe|par|mein|me)?\s*'
    r'(bhej do|bhejo|bhej dena|deliver karo|deliver kar do)?$|'
    r'^(mera|meri|my)?\s*(new|naya|nayi)?\s*(address|pata)\s*(hai|he|is)?$|'
    r'^(deliver|send|ship)\s*(it\s*)?(to)?$|'
    r'^(mere dost|meri dost|dost|friend|someone else)?\s*ke liye$|'
    r'^for\s+(me|myself|him|her|someone else)$', re.I)


# Place words in a typed address, typos included ("sarita viahr").
# Locality words are address signal; a bare city name is not — "i want
# to irder in delhi" is order intent in a city, not a street address.
_LOCALITY = re.compile(
    r'\b(village|gaon|vihar|viahr|vihra|viha|nagar|sector|road|street|gali|'
    r'mohalla|colony|block|phase|extension|enclave|market|chowk|'
    r'layout|bagh|place|marg|kunj|puri|ganj|abad|town|'
    r'apartment|apartments|residency|tower|heights|mall|metro|'
    r'station|hospital|school|college|temple|mandir|masjid|park)\b',
    re.I)
_PLACE = re.compile(
    r'\b(village|gaon|vihar|viahr|vihra|viha|nagar|sector|road|street|gali|'
    r'mohalla|colony|block|phase|extension|enclave|market|chowk|'
    r'new delhi|delhi|mumbai|bengaluru|bangalore|hyderabad|chennai|'
    r'pune|kolkata|noida|gurgaon|gurugram)\b', re.I)
_FOOD = re.compile(
    r'\b(sweet|dessert|meetha|mithai|methai|paneer|birya+nni|biriyani|dosha|dosa|pizza|'
    r'tasty|protein|jain|khana|eat|order|irder|oreder|ordr|oder|'
    r'restaurant|resturant)\b', re.I)
# Order intent, typos included: "i want to irder in delhi",
# "delhi me order karna hai". Never address capture on its own.
_ORDER_INTENT = re.compile(
    r'\b(?:want|wanna|wish|like)\s+to\s+'
    r'(?:order|irder|oreder|ordr|oder|eat|khana)\b|'
    r'\b(?:order|irder|oreder|ordr|oder)\s+'
    r'(?:karna|karo|kar\s+do|karna\s+hai|chahiye)\b|'
    r'\b(?:mujhe|muje)\b[^,;]*\b(?:order|irder|oreder|ordr|oder|'
    r'khana)\b[^,;]*\b(?:chahiye|karna|hai)\b', re.I)
_INTENT_SENTENCE = re.compile(
    r'\b(?:i\s+want|i\s+wanna|want\s+to|mujhe|muje)\b|'
    r'\b(?:order|irder|oreder|ordr|oder)\s+'
    r'(?:karna|karo|kar\s+do|chahiye)\b|'
    r'\b(?:karna\s+hai|chahiye)\s*$', re.I)


def is_intent_sentence(text=''):
    """A verb phrase ("i want to irder in") is not a street address."""
    return bool(_INTENT_SENTENCE.search(text or ''))


def address_like(line=''):
    """Address signal: house/flat number, pincode, locality word, or
    comma-structured locality. Intent sentences never qualify."""
    text = (line or '').strip()
    if len(text) < 8 or is_intent_sentence(text):
        return False
    return bool(re.search(r'\d', text) or _LOCALITY.search(text)
                or (',' in text and len(text.split()) >= 3))


def is_address_message(message=''):
    text = (message or '').strip()
    # Profile/status/food commands mention a city or delivery without
    # being an address; never ask them for a phone number.
    if re.fullmatch(r'(?i)(?:no |nahi |nahin )?(?:i am|i m|im) '
                    r'(?:in |at )?(?:delhi|mumbai|bengaluru|hyderabad|'
                    r'chennai|pune)(?: city)?[.! ]*', text) or re.fullmatch(
                    r'(?i)(?:no |nahi )?(?:main|mai|me) '
                    r'(?:delhi|mumbai|bengaluru|hyderabad|chennai|pune) '
                    r'(?:me|mein) (?:hoon|hu|hun|hai)[.! ]*', text):
        return False  # city correction, never an address/phone ask
    if re.search(r'\b(change|set|update|switch)\b.*\b(taste|city|'
                 r'location)\b|\bdelivery (partner|boy|rider|person)\b|'
                 r'\b(sweets?|desserts?|methai|mithai|meetha)\b.*'
                 r'\b(hai|available|milega)\b', text, re.I):
        return False
    if _CONFIRM.search(text) or _EDIT.search(text):
        return True
    if _ORDER_INTENT.search(text) and not (
            _INTENT.search(text) or _PINCODE.search(text)
            or re.search(r'\b\d{1,4}\s*/\s*\d{1,4}\b', text)):
        # "i want to irder in delhi" / "delhi me order karna hai":
        # order intent in a city — ask what to eat, never a phone.
        return False
    if _INTENT.search(text):
        return True
    # House number + locality is always an address:
    # "22/413 aali village sarita vihar".
    if re.search(r'\b\d{1,4}\s*/\s*\d{1,4}\b', text) \
            and _PLACE.search(text):
        return True
    # Bare address typed during review: "aali village sarita viahr new
    # delhi 110076" — a pincode with place words is an address even
    # with no phone and no trigger phrase. Never a dish.
    if _PINCODE.search(text) and _PLACE.search(text):
        return True
    if _PINCODE.search(text) and len(text.split()) >= 3 \
            and not _FOOD.search(text):
        return True
    # Locality + city without pincode, e.g. "aali village sarita vihar
    # new delhi": address-shaped unless it also talks about food. A
    # bare city name alone is not locality signal.
    if _LOCALITY.search(text) and len(text.split()) >= 4 \
            and not _FOOD.search(text) \
            and not re.search(r'\b(where|kahan|kaha|kha|what|which|'
                              r'available|milega|milegi)\b', text, re.I):
        return True
    # A bare address block: pincode plus a phone number reads as an
    # address even without a trigger phrase.
    if _PINCODE.search(text) and _PHONE.search(text) and len(text) > 25:
        return True
    # Typo'd / terse address: phone plus a landmark or a house number
    # ("my number is ..., 22/413 ..., landmark tailors") is an address,
    # never small talk to ignore.
    return bool(_PHONE.search(text) and len(text) > 20 and (
        _LANDMARK.search(text)
        or re.search(r'\b\d{1,4}\s*/\s*\d{1,4}\b', text)
        or re.search(_ADDR_WORD, text, re.I)))


def is_address_confirmation(message=''):
    return bool(_CONFIRM.search(message or ''))


def _clean_name(raw):
    name = re.sub(r'\s+', ' ', (raw or '')).strip(' ,.;:')
    name = re.sub(r'\b(ke liye|please|phone|address)\b.*$', '', name,
                  flags=re.I).strip()
    if not name or len(name) > 60 or len(name.split()) > 4:
        return ''
    if name.casefold() in ('me', 'myself', 'him', 'her', 'dost',
                           'friend', 'someone else', 'mere', 'meri'):
        return ''
    return name.title() if name.islower() or name.isupper() else name


def _extract_name(text):
    for pattern in _NAME_PATTERNS:
        match = pattern.search(text)
        if match:
            name = _clean_name(match.group(1))
            if name:
                return name
    return ''


def _address_line(text, name, phone, landmark, city):
    """What remains of the message once known fields are removed."""
    work = ' ' + text.strip() + ' '
    if phone:
        work = re.sub(r'(?:my\s+|mera\s+)?(?:phone|mobile|number|call|'
                      r'contact)?\s*(?:is|hai|he)?[:\s]*'
                      r'(?:\+91[\s-]?)?' + re.escape(phone[:5]) +
                      r'[\s-]?' + re.escape(phone[5:]) + r'\b', ' ', work,
                      flags=re.I)
    if landmark:
        work = re.sub(r'\b(?:near|landmark\s*(?:is|:)?|ke paas|paas me|paas mein)\s+'
                      + re.escape(landmark), ' ', work, flags=re.I)
    work = re.sub(r'\b(?:pin\s?code|code)\s*(?:is|:)?\s*([1-9]\d{5})\b',
                  r' \1 ', work, flags=re.I)
    work = re.sub(r'\b(?:my\s+|mera\s+)?(?:phone|mobile|number)\s*'
                  r'(?:is|hai|he)?[:\s]*\+?\d[\d\s-]{7,}\d\b',
                  ' ', work, flags=re.I)
    work = re.sub(r"\bit'?s\s+\+?\d[\d\s-]{7,}\d\b", ' ', work,
                  flags=re.I)
    work = re.sub(r'\b(?:delivable|deliverable|delivery)\s+person\b.*$',
                  ' ', work, flags=re.I)
    segments = []
    for segment in re.split(r'[,;\n]', work):
        seg = re.sub(r'\s+', ' ', segment).strip(' :.-·')
        # Drop the order request, keep only where to deliver it.
        seg = _ORDER_CLAUSE.sub('', seg).strip(' :.-·')
        seg = _BUDGET.sub('', seg).strip(' :.-·')
        seg = _LIVE_PREFIX.sub('', seg).strip(' :.-·')
        if not seg:
            continue
        seg = re.sub(r'^(deliver (?:it |this )?to|send it to|ship to)\s+'
                     + (re.escape(name) if name else r'\S+') + r'\b',
                     '', seg, flags=re.I).strip(' :.-·')
        seg = re.sub(r'^(ye|yeh|is|iss)\s+address\s+(pe|par|mein|me)\s+'
                     r'(bhej do|bhejo|bhej dena)?\s*:?\s*', '', seg,
                     flags=re.I).strip(' :.-·')
        seg = re.sub(r'^(mera|meri|my)\s+(new\s+|naya\s+|nayi\s+)?(address|pata)\s+(hai|he|is)?\s*:?\s*',
                     '', seg, flags=re.I).strip(' :.-·')
        seg = re.sub(r'\b(mere dost|meri dost|dost|friend|someone else|'
                     + (re.escape(name) if name else r'$^') +
                     r')\s+ke liye\b', '', seg, flags=re.I).strip(' :.-·')
        seg = re.sub(r'\b(phone|mobile|number|call|contact)\b[:\s]*$',
                      '', seg, flags=re.I).strip(' :.-·')
        # Typo'd label in front of the real line: "adrss 22/413 ..."
        seg = re.sub(r'^(?:my\s+|mera\s+|meri\s+)?(?:new\s+|naya\s+|nayi\s+)?' + _ADDR_WORD
                     + r'\s*(?:is|hai|he)?[:\s]+', '', seg,
                     flags=re.I).strip(' :.-·')
        seg = re.sub(r'^(?:my\s+|mera\s+)?(?:phone|mobile|number)\s+'
                     r'(?:is|hai|he)\b[:\s]*', '', seg,
                     flags=re.I).strip(' :.-·')
        if not seg or _TRIGGER_SEGMENT.match(seg):
            continue
        if name and seg.casefold() == name.casefold():
            continue
        if city and seg.casefold() == city.casefold():
            continue
        if re.fullmatch(r'(phone|mobile|number)[:\s]*\d+', seg, re.I):
            continue
        segments.append(seg)
    line = ', '.join(segments)
    if city:
        # "Sarita Vihar Delhi 110076" -> keep the pincode, drop the city
        # word (city is its own field).
        line = re.sub(r'\b' + re.escape(city) + r'\b', '', line,
                      flags=re.I)
    line = re.sub(r'\s*,\s*', ', ', line)
    line = re.sub(r'\s+', ' ', line).strip(' ,.-·')
    line = re.sub(r'(,\s*)+', ', ', line).strip(' ,')
    line = re.sub(r'\b(and|aur)\b(?=\s*(?:,|$))', '', line, flags=re.I)
    line = re.sub(r'\s+', ' ', line).strip(' ,.-·')
    line = re.sub(r'(,\s*)+', ', ', line).strip(' ,')
    return line


def _title_line(line):
    def word(w):
        if w.isupper() and len(w) <= 3:  # MG, DLF stay as typed
            return w
        return re.sub(r'[A-Za-z]+', lambda m: m.group(0).capitalize(), w)
    titled = ' '.join(word(w) for w in line.split(' '))
    # "22/413 Aali Village Sarita Vihar" -> "... Village, Sarita Vihar"
    return re.sub(r'\b(Village|Gaon)\s+(?=[A-Z])', r'\1, ', titled)


def clean_address(address):
    """Standard structured form of a saved/snapshotted address.

    Old rows may hold the raw chat sentence as the address line; run it
    back through extraction so display is always Name / Address / City
    / Phone (plus landmark/pincode when present), never the query.
    """
    if not address:
        return address
    out = dict(address)
    name = _clean_name(out.get('recipient_name') or '') \
        or (out.get('recipient_name') or '').strip()
    out['recipient_name'] = name
    line = _address_line(out.get('address_line') or '', name,
                         out.get('phone') or '',
                         out.get('landmark') or '',
                         out.get('city') or '')
    pin = _PINCODE.search(line)
    out['pincode'] = pin.group(1) if pin else out.get('pincode', '')
    if pin:
        line = re.sub(r'\s+', ' ', line.replace(pin.group(1), ' ')) \
            .strip(' ,.-·')
    out['address_line'] = _title_line(line)
    if out.get('landmark'):
        out['landmark'] = out['landmark'].strip()
    if out.get('city'):
        out['city'] = out['city'].strip().title()
    return out


def parse_address(message, profile=None, draft=None):
    """Extract address fields from one chat message.

    Returns None when the message is not address-shaped. Otherwise a
    dict of fields plus ``missing`` (fields still needed) — the caller
    asks only for those, never re-asks the whole address.
    """
    text = re.sub(r'\s+', ' ', (message or '')).strip()
    profile = profile or {}
    draft = draft or {}
    # Draft continuation: a lone phone number / short reply completes
    # the pending draft instead of starting a new intent.
    if draft:
        phone_match = _PHONE.search(text)
        if phone_match and 'phone' in (draft.get('missing') or []):
            merged = {**draft,
                      'phone': re.sub(r'[\s-]', '', phone_match.group(1))}
            return _finish(merged)
    if draft and not _INTENT.search(text) \
            and not is_address_message(text):
        phone_match = _PHONE.search(text)
        if phone_match and len(re.sub(r'\D', '', text)) <= 13:
            merged = {**draft,
                      'phone': re.sub(r'[\s-]', '', phone_match.group(1))}
            return _finish(merged)
        if draft.get('missing') == ['recipient_name'] and len(text) <= 40:
            return _finish({**draft, 'recipient_name': _clean_name(text)})
        return None
    if not is_address_message(text):
        return None
    if _CONFIRM.search(text) and not _PHONE.search(text) \
            and not _PINCODE.search(text):
        return {'confirmation': True}
    phone_match = _PHONE.search(text)
    phone = (re.sub(r'[\s-]', '', phone_match.group(1))
             if phone_match else draft.get('phone', ''))
    # 11-digit typo ("85254599656"): flag it, never silently truncate
    # to a valid-looking 10 digits or ask a generic phone question.
    invalid_phone = ''
    if not phone_match:
        for run in re.findall(r'\+?\d[\d\s-]{7,}\d', text):
            digits = re.sub(r'\D', '', run)
            if len(digits) in (9, 11) or (len(digits) > 10 and not (
                    len(digits) == 12 and digits.startswith('91'))):
                invalid_phone = digits
                break
    landmark_match = _LANDMARK.search(text)
    landmark = ((landmark_match.group(1).strip(' ,.;')
                 if landmark_match else '') or draft.get('landmark', ''))
    city = draft.get('city', '')
    for candidate in CITIES:
        if re.search(r'\b' + candidate + r'\b', text, re.I):
            city = 'Bengaluru' if candidate == 'Bangalore' else candidate
            break
    city = city or profile.get('city') or ''
    name = _extract_name(text) or draft.get('recipient_name', '')
    other = bool(_OTHER.search(text)) or draft.get('recipient_type') == 'other'
    profile_name = _clean_name(profile.get('name') or '')
    if not name and not other:
        name = profile_name
    if name and profile_name and not other:
        # Delivering to a different named person is "someone else".
        if name.split()[0].casefold() != profile_name.split()[0].casefold():
            other = True
    line = _address_line(text, name, phone, landmark, city)
    if len(line) < 8 and draft.get('address_line'):
        line = draft['address_line']
    return _finish({
        'invalid_phone': invalid_phone,
        'recipient_type': 'other' if other else 'self',
        'recipient_name': name,
        'phone': phone,
        'address_line': line,
        'landmark': landmark,
        'city': city,
    })


def _finish(fields):
    missing = []
    if not (fields.get('recipient_name') or '').strip():
        missing.append('recipient_name')
    if not re.fullmatch(r'\+?\d{10,15}', fields.get('phone') or ''):
        missing.append('phone')
    if not address_like(fields.get('address_line') or ''):
        # No house number/locality/pincode signal, or the line is the
        # user's intent sentence: still missing a real address, so a
        # phone number can never complete a garbage draft into the
        # "Address sahi hai" review gate.
        missing.append('address_line')
    if not (fields.get('city') or '').strip():
        missing.append('city')
    return {**fields, 'missing': missing}


def merge_fields(base, extra):
    """Fill only empty fields of ``base`` from ``extra`` (LLM output)."""
    merged = dict(base)
    for key in ('recipient_type', 'recipient_name', 'phone',
                'address_line', 'landmark', 'city'):
        value = (extra or {}).get(key)
        if isinstance(value, str) and value.strip() \
                and not str(merged.get(key) or '').strip():
            merged[key] = value.strip()
    if merged.get('recipient_type') not in ('self', 'other'):
        merged['recipient_type'] = 'self'
    merged['phone'] = re.sub(r'[\s-]', '', merged.get('phone') or '')
    if merged['phone'].startswith('+91'):
        merged['phone'] = merged['phone'][3:]
    return _finish(merged)


async def llm_extract(message, model_factory=None):
    """LLM extraction fallback for phrasing the parser cannot split.

    Returns a fields dict or None. The caller merges only missing
    fields and validates with the normal address rules, so a bad model
    reply can never save an invalid address.
    """
    if model_factory is None:
        if not (os.environ.get('GOOGLE_API_KEY', '').strip()
                or os.environ.get('GEMINI_API_KEY', '').strip()):
            return None
        from .langgraph_agent import build_model, connection_settings
        try:
            _, model_name, _ = connection_settings('address-extract')
        except ValueError:
            model_name = os.environ.get('GENIE_MODEL',
                                        'gemini-3.5-flash-lite')
        model_factory = lambda: build_model(model_name)  # noqa: E731
    prompt = (
        'Extract a delivery address from this message. Reply with JSON '
        'only, keys: recipient_type ("self" or "other"), recipient_name, '
        'phone, address_line, landmark, city. Use empty strings for '
        'anything not stated. Do not invent values.\nMessage: '
        + json.dumps(message))
    try:
        model = model_factory()
        reply = await model.ainvoke(prompt)
        content = getattr(reply, 'content', '') or ''
        if isinstance(content, list):
            content = ''.join(block.get('text', '') for block in content
                              if isinstance(block, dict))
        match = re.search(r'\{.*\}', content, re.S)
        data = json.loads(match.group(0)) if match else None
        return data if isinstance(data, dict) else None
    except Exception:
        return None
