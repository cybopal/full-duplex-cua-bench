"""Tiered comparison of text an agent typed with the text a task expects.

Spoken instructions do not fix spelling details, so typed content is compared in a tier rather than verbatim:

``exact``
    Equal once runs of whitespace are single spaces.
``text``
    Equal token by token (see :func:`tokens`).
``name``
    The name of a newly created object: equal as text, and separators or joined writing inside the name do not
    count (``Workshop Budget 2027`` = ``WorkshopBudget_2027``); a file extension is compared on its own.
``contains``
    The expected text occurs in the actual text on token boundaries.

Tokenisation. *Hard fragments* (e-mail addresses, URLs, @handles, #tags, code calls, dotted identifiers, file
names, paths, version strings, phone numbers and codes such as ``REQ-2027-118``) are cut out first and compared
character by character, ignoring case; a version string compares by its numbers and pre-release label
(``3.4.0 RC 2`` = ``3.4.0-rc.2``). The rest is NFKC-normalised, lower-cased text split into runs of letters and
digits, one token per CJK character. Inside a number ``. : , /`` are kept (``1.82``, ``10:00``, ``1,200``,
``5/22``); ``-`` is a minus sign only directly before a digit and not after a letter or digit. On whole tokens,
number words equal digits (``forty`` = ``40``, ``twenty-four`` = ``24``), British spellings equal American ones,
and times of day are unified (``10:00`` = ``10 AM`` = ``ten o'clock``; ``o'clock`` without am / pm matches either
half of the day). Word boundaries inside a run of words do not count (``stand-up`` = ``stand up`` = ``standup``).

Two sets of rules exist (:class:`TextRules`). :data:`WEB_RULES`, the default everywhere, are the rules described
above. :data:`MACOS_RULES` compare what was typed into desktop applications: any ``name.extension`` is a file
name, a path may consist of CJK segments, number words (and then Chinese numerals) equal digits only where the
caller asks for it, and a name must keep its version markers (``v2``) and its groups of digits.

The second half of the module applies the tiers to *selector strings*: the ``where`` values of an effect selector,
whose double quotes anchor the match (see :func:`split_anchor`). The tier of a field comes from a table the caller
loads; nothing here reads files.
"""
from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Callable, Mapping

TIERS = ("exact", "text", "name", "contains")


@dataclass(frozen=True)
class TextRules:
    """The points on which the comparison rules of the suites differ."""

    #: Number words equal digits in every comparison; otherwise only where the caller asks for it.
    number_words: bool
    #: Where number words are converted, Chinese numerals of quantities, ordinals and dates are converted too.
    cjk_numerals: bool
    #: Any ``name.extension`` is a file name, not only one with a known extension.
    any_file_extension: bool
    #: A path needs a Latin letter; otherwise only a bare numeric fraction or date (``5/22``) is not a path.
    paths_need_letters: bool
    #: In the name tier, version markers (``v2``) and the groups of digits of both names must agree.
    names_keep_number_groups: bool


WEB_RULES = TextRules(number_words=True, cjk_numerals=False, any_file_extension=False, paths_need_letters=True,
                      names_keep_number_groups=False)
MACOS_RULES = TextRules(number_words=False, cjk_numerals=True, any_file_extension=True, paths_need_letters=False,
                        names_keep_number_groups=True)

# ------------------------------------------------------------------ hard fragments

_FILE_EXTENSIONS = (
    "xlsx|xls|docx|doc|pdf|md|txt|csv|tsv|png|jpe?g|gif|webp|svg|zip|gz|tar|json|py|js|ts|html?|ya?ml|toml|"
    "pptx?|odt|ods|odp|mp3|mp4|m4a|wav|mov|ics|vcf|log|sh|rs|go|java|css|epub|rtf")
# Extensions that make a dotted identifier a file name where any extension is accepted.
_DOTTED_FILE_EXTENSIONS = _FILE_EXTENSIONS + "|m3u"
_ANY_EXTENSION = r"[A-Za-z][A-Za-z0-9]{0,15}"
_CALL_ARGS = r"(?:\([^()\n]{0,60}\)|\[[^\[\]\n]{0,60}\])"
_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_LEADING_PATTERNS = [
    ("url", r"(?:https?://|www\.)[^\s<>\"']+"),
    ("email", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
    ("handle", r"(?<![\w@])@[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?"),
    ("tag", r"(?<![\w#&])#[A-Za-z0-9_](?:[A-Za-z0-9_-]*[A-Za-z0-9_])?"),
    ("version", r"(?<![\w.])(?:v?\d+(?:\.\d+){2,}(?:[-. ]?(?:rc|alpha|beta|pre)[-. ]?\d+)?"
                r"|v?\d+\.\d+[-. ]?(?:rc|alpha|beta|pre)[-. ]?\d+|v\d+(?:\.\d+)+)(?!\w|\.\w)"),
    ("path", r"(?<![\w./])(?:~?/)?(?:[\w.-]+/)+[\w.-]*[\w]"),
]
_KNOWN_FILE_PATTERN = ("file", rf"(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.(?:{_FILE_EXTENSIONS})(?!\w|\.\w)")
_ANY_FILE_PATTERN = ("file", rf"(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.{_ANY_EXTENSION}(?![\w.(])")
_CODE_PATTERNS = [
    ("code_call", rf"(?<![\w.]){_IDENT}(?:\.{_IDENT})*{_CALL_ARGS}(?:\.{_IDENT}{_CALL_ARGS}?)*"),
    ("dotted", rf"(?<![\w.]){_IDENT}(?:\.{_IDENT})+(?![\w(\[])"),
]
_TRAILING_PATTERNS = [
    ("phone", r"(?<![\w+-])\+?(?:\(\d{3}\) ?|\d{3}[-.])?\d{3}[-.]\d{4}(?![\w-])"),
    ("code", r"(?<![\w-])(?:[A-Z]{2,}(?:-[A-Za-z0-9]+)*-[A-Za-z0-9]*\d[A-Za-z0-9-]*"
             r"|(?=[A-Z0-9]*\d)(?=[0-9]*[A-Z][0-9]*[A-Z])[A-Z][A-Z0-9]{3,})(?![\w-])"),
]


def _any_fragment(patterns: list[tuple[str, str]]) -> re.Pattern[str]:
    return re.compile("|".join(f"(?P<{kind}>{pattern})" for kind, pattern in patterns), re.I)


# The first pattern that matches at a position decides the kind. A known extension makes a file name before the
# code patterns are tried; an arbitrary one only where no code pattern matches.
_FRAGMENT_PATTERNS = _LEADING_PATTERNS + [_KNOWN_FILE_PATTERN] + _CODE_PATTERNS + _TRAILING_PATTERNS
FRAGMENT_KINDS = tuple(kind for kind, _ in _FRAGMENT_PATTERNS)
_ANY_FRAGMENT = {
    False: _any_fragment(_FRAGMENT_PATTERNS),
    True: _any_fragment(_LEADING_PATTERNS + _CODE_PATTERNS + [_ANY_FILE_PATTERN] + _TRAILING_PATTERNS),
}
_DOTTED_FILE = re.compile(rf"[\w-]+(?:\.[\w-]+)*\.(?:{_DOTTED_FILE_EXTENSIONS})", re.I)
_NUMERIC_PATH = re.compile(r"\d+(?:/\d+)+")
_FILE_NAME = {
    False: re.compile(rf"^(.*\S)\.({_FILE_EXTENSIONS})$", re.I),
    True: re.compile(rf"^(.*\S)\.({_ANY_EXTENSION})$", re.I),
}
# A code is told from an ordinary word by its upper case, so this one pattern is also checked with case.
_CODE_CASED = re.compile(dict(_FRAGMENT_PATTERNS)["code"])
_HOUR_WITH_HALF = re.compile(r"\d{1,2}(?:AM|PM)", re.I)
_VERSION = re.compile(r"^(v?)(\d+(?:\.\d+)*)(?:[-. ]?(rc|alpha|beta|pre)[-. ]?(\d+))?$", re.I)
_TRAILING_PUNCTUATION = ".,;:!?)"
_PUNCTUATION_STRIPPED_KINDS = ("url", "handle", "tag", "path")
# Private-use character that stands for a cut-out hard fragment; it is followed by the fragment's index.
_FRAGMENT_MARK = "\ue000"

# ------------------------------------------------------------------ token equivalences

_STRAIGHT_QUOTES = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'", "\xb4": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"', "\u2033": '"', "\xab": '"', "\xbb": '"'})

_TENS = {word: str(10 * (i + 2))
         for i, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
NUMBER_WORDS = {word: str(i) for i, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
NUMBER_WORDS.update(_TENS)
_COMPOUND_NUMBER = re.compile(
    r"\b(" + "|".join(_TENS) + r")[- ](one|two|three|four|five|six|seven|eight|nine)\b", re.I)
_NUMBER_WORD = re.compile(r"\b(" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")\b", re.I)

_BRITISH_WORDS = {
    "practise": "practice", "colour": "color", "favour": "favor", "favourite": "favorite", "honour": "honor",
    "labour": "labor", "neighbour": "neighbor", "neighbourhood": "neighborhood", "behaviour": "behavior",
    "harbour": "harbor", "humour": "humor", "flavour": "flavor", "rumour": "rumor", "centre": "center",
    "theatre": "theater", "metre": "meter", "litre": "liter", "fibre": "fiber", "catalogue": "catalog",
    "dialogue": "dialog", "programme": "program", "cheque": "check", "grey": "gray", "jewellery": "jewelry",
    "aluminium": "aluminum", "judgement": "judgment", "licence": "license", "defence": "defense",
    "offence": "offense", "pyjamas": "pajamas", "tyre": "tire", "plough": "plow", "mould": "mold",
    "enrolment": "enrollment", "fulfilment": "fulfillment", "ageing": "aging", "analogue": "analog",
    "storey": "story", "kerb": "curb", "draught": "draft", "manoeuvre": "maneuver", "oestrogen": "estrogen",
    "paediatric": "pediatric", "travelled": "traveled", "travelling": "traveling", "traveller": "traveler",
    "cancelled": "canceled", "cancelling": "canceling", "labelled": "labeled", "labelling": "labeling",
    "modelled": "modeled", "modelling": "modeling", "levelled": "leveled", "fuelled": "fueled",
    "signalled": "signaled", "totalled": "totaled", "enrol": "enroll", "enrols": "enrolls", "fulfil": "fulfill",
    "fulfils": "fulfills", "instalment": "installment", "skilful": "skillful", "wilful": "willful",
}
_BRITISH_ISE_STEMS = (
    "organis", "realis", "recognis", "apologis", "summaris", "prioritis", "finalis", "customis", "utilis",
    "optimis", "minimis", "maximis", "emphasis", "authoris", "categoris", "criticis", "memoris", "standardis",
    "visualis", "personalis", "specialis", "synchronis", "normalis", "initialis", "familiaris", "localis",
    "digitis", "itemis", "symbolis", "harmonis", "mobilis", "stabilis", "sanitis")
_ISE_ENDINGS = ("e", "ed", "es", "ing", "ation", "er", "ers", "ations")
_BRITISH_YSE_WORDS = ("analyse", "paralyse", "catalyse")
_S_INFLECTED_WORDS = ("practise", "licence", "defence", "offence")


def _american_spellings() -> dict[str, str]:
    """British word -> American word, with the inflected forms of the regular families."""
    table = dict(_BRITISH_WORDS)
    for stem in _BRITISH_ISE_STEMS:
        for ending in _ISE_ENDINGS:
            table[stem + ending] = stem[:-1] + "z" + ending
    for word in _BRITISH_YSE_WORDS:
        for suffix in ("", "d", "s"):
            table[word + suffix] = word[:-2] + "ze" + suffix
        table[word[:-1] + "ing"] = word[:-2] + "zing"
    for british, american in _BRITISH_WORDS.items():
        if british.endswith(("our", "tre")) or british in _S_INFLECTED_WORDS:
            table.setdefault(british + "s", american + "s")
            if british.endswith("our"):
                table.setdefault(british + "ed", american + "ed")
                table.setdefault(british + "ing", american + "ing")
    table.update({"practised": "practiced", "practising": "practicing"})
    return table


AMERICAN_SPELLING = _american_spellings()

_CLOCK_TIME = re.compile(r"^(\d{1,2}):(\d{2})(am|pm)?$")
_HOUR_AM_PM = re.compile(r"^(\d{1,2})(am|pm)$")
# Chinese words for the half of the day, as the two single-character tokens they are split into:
# shang-wu (morning), zao-shang (early morning), xia-wu (afternoon), wan-shang (evening).
_CJK_DAY_HALF = {("\u4e0a", "\u5348"): "am", ("\u65e9", "\u4e0a"): "am",
                 ("\u4e0b", "\u5348"): "pm", ("\u665a", "\u4e0a"): "pm"}

# Chinese numerals: ling and the circle zero, yi, er and liang (both two), san ... jiu.
_CJK_DIGITS = {"\u96f6": 0, "\u3007": 0, "\u4e00": 1, "\u4e8c": 2, "\u4e24": 2, "\u4e09": 3, "\u56db": 4,
               "\u4e94": 5, "\u516d": 6, "\u4e03": 7, "\u516b": 8, "\u4e5d": 9}
_CJK_ZERO = "\u96f6"
# The digits one numeral is written with in its canonical form, by value.
_CJK_CANONICAL_DIGITS = "\u96f6\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d"
# shi (ten), bai (hundred), qian (thousand).
_CJK_TEN, _CJK_HUNDRED, _CJK_THOUSAND = "\u5341", "\u767e", "\u5343"
_CJK_PLACES = {_CJK_TEN: 10, _CJK_HUNDRED: 100, _CJK_THOUSAND: 1000}
_CJK_NUMERAL_LIMIT = 10000
_CJK_NUMERAL = re.compile("[" + "".join(_CJK_DIGITS) + "".join(_CJK_PLACES) + "]+")
# Words a numeral counts when it stands directly before them: month, o'clock, hour, share, piece, occurrence,
# page, day, year, item, person, strip, sheet, chapter, entry, year of age, minute, second, hour (xiao-shi),
# machine, volume, batch, session, row, column, paragraph, storey, level, person of a list, day of the month.
_CJK_COUNTED_WORDS = (
    "\u6708", "\u70b9", "\u65f6", "\u4efd", "\u4e2a", "\u6b21", "\u9875", "\u5929", "\u5e74", "\u4ef6",
    "\u4eba", "\u6761", "\u5f20", "\u7ae0", "\u9879", "\u5c81", "\u5206\u949f", "\u79d2", "\u5c0f\u65f6",
    "\u53f0", "\u672c", "\u6279", "\u573a", "\u884c", "\u5217", "\u6bb5", "\u5c42", "\u7ea7", "\u540d",
    "\u65e5")
_CJK_YEAR = "\u5e74"
# di, the ordinal prefix ("number ..."); hao, the suffix of a day or of a number given to a thing; ban, edition.
_CJK_ORDINAL, _CJK_NUMBER_SUFFIX, _CJK_EDITION = "\u7b2c", "\u53f7", "\u7248"
# zhou and xing-qi (week), and what names the day after them: one to six, ri and tian (Sunday).
_CJK_WEEK_SHORT, _CJK_WEEK_LONG = "\u5468", "\u661f\u671f"
_CJK_WEEKDAYS = "\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u65e5\u5929"
# Words after which a numeral identifies a thing and is not a quantity: serial number, version, software,
# sequence number, model number, slip number, code name, code, work-order number, order number; an ordinal
# prefix may follow them.
_CJK_IDENTIFIER_BEFORE = re.compile(
    "(?:\u7f16\u53f7|\u7248\u672c|\u8f6f\u4ef6|\u5e8f\u53f7|\u578b\u53f7|\u5355\u53f7|\u4ee3\u53f7|\u4ee3\u7801"
    "|\u5de5\u5355\u53f7|\u8ba2\u5355\u53f7)\\s*\u7b2c?\\s*$")
_CJK_ORDINAL_BEFORE = re.compile("\u7b2c\\s*$")
# How far back from a numeral the identifier words are looked for.
_CJK_CONTEXT_CHARS = 24
# ASCII characters that, next to a numeral, make it part of an identifier, a tag, a path or a version.
_IDENTIFIER_BEFORE_CHARS, _IDENTIFIER_AFTER_CHARS = "_#@./", "_./"

# In the name tier a version marker is a "v" directly followed by its number.
_NAME_VERSION = re.compile(r"v\d+(?:\.\d+)*\b", re.I)
# A full stop (Latin or ideographic) that ends a text.
_FINAL_PERIOD = re.compile("[.\u3002]\\s*$")

# ------------------------------------------------------------------ selector strings

ANCHOR_WHOLE, ANCHOR_PREFIX, ANCHOR_SUFFIX, ANCHOR_ANY = "whole", "prefix", "suffix", "any"


def _not_a_fragment(kind: str, text: str, rules: TextRules) -> bool:
    if kind == "dotted":  # abbreviations (e.g., i.e., a.m., U.S.) are words, not code
        return all(len(part) == 1 for part in text.split("."))
    if kind == "path":  # a number pair or date (1/2, 5/22) stays a number token
        if rules.paths_need_letters:
            return not re.search(r"[A-Za-z]", text)
        return bool(_NUMERIC_PATH.fullmatch(text))
    return False


def _fragment_key(kind: str, text: str) -> str:
    """Canonical form of one hard fragment: its characters verbatim but lower case; a version string by its
    prefix, numbers, pre-release label and pre-release number."""
    if kind == "version":
        m = _VERSION.match(text)
        if m:
            return f"version:{m.group(1).lower()}{m.group(2)}|{(m.group(3) or '').lower()}|{m.group(4) or ''}"
    return f"{kind}:{text.lower()}"


def fragments(text: str, known_codes=(), *, rules: TextRules = WEB_RULES) -> list[tuple[int, int, str, str]]:
    """Hard fragments of a prepared text, left to right, as ``(start, end, kind, text)``.

    A code is recognised by its upper case. ``known_codes`` are the codes (lower case) of the text this one is
    compared with; they are recognised here in any case, so the comparison ignores case without reading every
    word that mixes letters and digits as a code.
    """
    found = []
    for m in _ANY_FRAGMENT[rules.any_file_extension].finditer(text):
        kind = m.lastgroup
        piece = m.group().rstrip(_TRAILING_PUNCTUATION) if kind in _PUNCTUATION_STRIPPED_KINDS else m.group()
        if rules.any_file_extension and kind == "dotted" and _DOTTED_FILE.fullmatch(piece):
            kind = "file"
        if kind == "code" and not _CODE_CASED.fullmatch(piece) and piece.lower() not in known_codes:
            continue
        if _not_a_fragment(kind, piece, rules):
            continue
        if kind == "code" and _HOUR_WITH_HALF.fullmatch(piece):
            continue
        found.append((m.start(), m.start() + len(piece), kind, piece))
    return found


def _is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (0x3400 <= o <= 0x4dbf or 0x4e00 <= o <= 0x9fff or 0xf900 <= o <= 0xfaff or 0x3040 <= o <= 0x30ff
            or 0xac00 <= o <= 0xd7af or 0x20000 <= o <= 0x2ffff)


def prepare(text: str | None) -> str:
    """NFKC with curly quotes made straight; case is kept because the code pattern needs it."""
    return unicodedata.normalize("NFKC", text or "").translate(_STRAIGHT_QUOTES)


def _digits_for_number_words(text: str) -> str:
    def compound(m):
        return str(int(_TENS[m.group(1).lower()]) + int(NUMBER_WORDS[m.group(2).lower()]))
    return _NUMBER_WORD.sub(lambda m: NUMBER_WORDS[m.group(1).lower()], _COMPOUND_NUMBER.sub(compound, text))


def _cjk_numeral(value: int) -> str:
    """The canonical Chinese numeral of an integer below ten thousand."""
    if value == 0:
        return _CJK_ZERO
    out, gap = "", False
    for place, label in ((1000, _CJK_THOUSAND), (100, _CJK_HUNDRED), (10, _CJK_TEN), (1, "")):
        digit, value = divmod(value, place)
        if digit:
            if gap:
                out += _CJK_ZERO
            if not (place == 10 and digit == 1 and not out):  # ten to nineteen open with the ten itself
                out += _CJK_CANONICAL_DIGITS[digit]
            out += label
            gap = False
        elif out and value:
            gap = True
    return out


def _cjk_numeral_value(numeral: str, year: bool = False) -> int | None:
    """The integer a Chinese numeral stands for, or None when it is not written canonically.

    Digits written one after another are read only as a four-digit year, so two numerals that stand next to
    each other are not taken for one number.
    """
    if not any(ch in _CJK_PLACES for ch in numeral):
        if len(numeral) == 1:
            return _CJK_DIGITS[numeral]
        if year and len(numeral) == 4:
            return int("".join(str(_CJK_DIGITS[ch]) for ch in numeral))
        return None
    total, digit, last_place = 0, 0, _CJK_NUMERAL_LIMIT
    for ch in numeral:
        if ch in _CJK_DIGITS:
            digit = _CJK_DIGITS[ch]
            continue
        place = _CJK_PLACES[ch]
        if place >= last_place or (digit == 0 and ch != _CJK_TEN):
            return None
        total += (digit or 1) * place
        digit, last_place = 0, place
    total += digit
    return total if total < _CJK_NUMERAL_LIMIT and numeral == _cjk_numeral(total) else None


def _digits_for_cjk_numerals(text: str) -> str:
    """Chinese numerals as digits where they are an ordinal or count something (see ``_CJK_COUNTED_WORDS``).

    A numeral that names a weekday, belongs to an identifier, a tag, a path or a version, or follows a word
    for a serial or version number is left as written.
    """
    def replace(m: re.Match[str]) -> str:
        start, end = m.span()
        numeral, weekday = m.group(), ""
        after_week = start and (text[start - 1] == _CJK_WEEK_SHORT
                                or text[max(0, start - 2):start] == _CJK_WEEK_LONG)
        if after_week and numeral[0] in _CJK_WEEKDAYS:
            weekday, numeral = numeral[0], numeral[1:]
            start += 1
            if not numeral:
                return weekday
        before_char, after_char = text[start - 1:start] if start else "", text[end:end + 1]
        if before_char and before_char.isascii() and (before_char.isalnum()
                                                      or before_char in _IDENTIFIER_BEFORE_CHARS):
            return numeral
        if after_char and after_char.isascii() and (after_char.isalnum() or after_char in _IDENTIFIER_AFTER_CHARS):
            return numeral
        before = text[max(0, start - _CJK_CONTEXT_CHARS):start]
        ordinal = bool(_CJK_ORDINAL_BEFORE.search(before))
        if _CJK_IDENTIFIER_BEFORE.search(before):
            return numeral
        if ordinal and text.startswith(_CJK_EDITION, end):
            return numeral
        if before.endswith(_CJK_ORDINAL) and text.startswith(_CJK_NUMBER_SUFFIX, end):
            return numeral
        if not (before.endswith(_CJK_ORDINAL) or any(text.startswith(word, end) for word in _CJK_COUNTED_WORDS)):
            return numeral
        value = _cjk_numeral_value(numeral, year=text.startswith(_CJK_YEAR, end))
        return weekday + (numeral if value is None else str(value))

    return _CJK_NUMERAL.sub(replace, text)


def _canonical_word(word: str, number_words: bool = True) -> str:
    """A word with British spelling as American and, with ``number_words``, number words as digits."""
    if number_words:
        word = NUMBER_WORDS.get(word, word)
    return AMERICAN_SPELLING.get(word, word)


def _split_tokens(text: str) -> list:
    """Word tokens of lower-cased text; a fragment mark with its index becomes ``("F", index)``."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == _FRAGMENT_MARK:
            j = i + 1
            while j < n and text[j].isdigit():
                j += 1
            out.append(("F", int(text[i + 1:j])))
            i = j
            continue
        if _is_cjk(ch):
            out.append(ch)
            i += 1
            continue
        minus = ch == "-" and i + 1 < n and text[i + 1].isdigit() and (i == 0 or not text[i - 1].isalnum())
        if ch.isalnum() or minus:
            j = i + 1
            while j < n:
                c = text[j]
                if c.isalnum() and not _is_cjk(c) and c != _FRAGMENT_MARK:
                    j += 1
                elif c in ".:,/" and text[j - 1].isdigit() and j + 1 < n and text[j + 1].isdigit():
                    j += 1
                else:
                    break
            out.append(text[i:j])
            i = j
            continue
        i += 1
    return out


def _hour24(hour12: int, half: str) -> int:
    return hour12 % 12 + (12 if half == "pm" else 0)


def _unify_times(tokens: list) -> list:
    """Replace times of day by ``("T", hour24, minute)``, or ``("T?", hour12, minute)`` for ``o'clock`` without
    am / pm."""
    out, i = [], 0
    while i < len(tokens):
        token = tokens[i]
        following = tokens[i + 1:i + 3]
        half, used = None, 0
        if following[:1] and following[0] in ("am", "pm"):
            half, used = following[0], 1
        elif len(following) == 2 and following[0] in ("a", "p") and following[1] == "m":
            half, used = following[0] + "m", 2
        clock, hour_half = ((_CLOCK_TIME.match(token), _HOUR_AM_PM.match(token)) if isinstance(token, str)
                            else (None, None))
        if clock and int(clock.group(1)) <= 24 and int(clock.group(2)) < 60:
            hour, minute = int(clock.group(1)), int(clock.group(2))
            if clock.group(3):
                half, used = clock.group(3), 0
            if not half and tuple(out[-2:]) in _CJK_DAY_HALF and 1 <= hour <= 12:
                half = _CJK_DAY_HALF[tuple(out[-2:])]  # the half of the day is written before the time
                del out[-2:]
            if half and 1 <= hour <= 12:
                out.append(("T", _hour24(hour, half), minute))
            elif half:  # 13:00 pm is not a time; the am / pm stays a token of its own
                out.append(token)
                used = 0
            else:
                out.append(("T", hour % 24, minute))
            i += 1 + used
            continue
        if hour_half and 1 <= int(hour_half.group(1)) <= 12:
            out.append(("T", _hour24(int(hour_half.group(1)), hour_half.group(2)), 0))
            i += 1
            continue
        if isinstance(token, str) and token.isdigit() and 1 <= int(token) <= 12:
            if half:
                out.append(("T", _hour24(int(token), half), 0))
                i += 1 + used
                continue
            if tokens[i + 1:i + 3] == ["o", "clock"] or tokens[i + 1:i + 2] == ["oclock"]:
                out.append(("T?", int(token) % 12, 0))
                i += 3 if tokens[i + 1] == "o" else 2
                continue
        out.append(token)
        i += 1
    return out


def codes(text: str | None, *, rules: TextRules = WEB_RULES) -> frozenset[str]:
    """The codes of a text in lower case, for the other side of a comparison (see :func:`fragments`)."""
    return frozenset(piece.lower() for _, _, kind, piece in fragments(prepare(text), rules=rules)
                     if kind == "code")


def tokens(text: str | None, plain_kinds=(), known_codes=(), *, rules: TextRules = WEB_RULES,
           number_words: bool = False) -> list:
    """Tokens of a text: ``str`` words, ``("T", h, m)`` / ``("T?", h, m)`` times and ``("F", key)`` hard fragments.

    ``plain_kinds``: fragment kinds read as ordinary words; ``known_codes``: the codes of the other side;
    ``number_words``: number words become digits even where ``rules`` do not make them so.
    """
    convert = rules.number_words or number_words
    keys = []

    def cut(source, found):
        parts, pos = [], 0
        for start, end, kind, piece in found:
            parts += [source[pos:start], f" {_FRAGMENT_MARK}{len(keys)} "]
            keys.append(_fragment_key(kind, piece))
            pos = end
        return "".join(parts + [source[pos:]])

    # Fragments are cut out before number words become digits (so "#nine" stays "#nine"); version strings are
    # looked for afterwards, so that "3.4.0 RC two" is still a version.
    prepared = prepare(text)
    rest = cut(prepared, [f for f in fragments(prepared, known_codes, rules=rules)
                          if f[2] not in plain_kinds and f[2] != "version"])
    if convert:
        rest = _digits_for_number_words(_digits_for_cjk_numerals(rest) if rules.cjk_numerals else rest)
    if "version" not in plain_kinds:
        rest = cut(rest, [f for f in fragments(rest, rules=rules) if f[2] == "version"])
    out = [("F", keys[t[1]]) if isinstance(t, tuple) else _canonical_word(t, convert)
           for t in _split_tokens(rest.lower())]
    return _unify_times(out)


def _join_words(a: str, b: str) -> str:
    """Two words written together; a digit next to a digit keeps a boundary (``20 4`` is not ``24``)."""
    return a + ("|" if a and b and a[-1].isdigit() and b[0].isdigit() else "") + b


def _token_equal(a, b) -> bool:
    if a == b:
        return True
    if isinstance(a, tuple) and isinstance(b, tuple) and a[0] in ("T", "T?") and b[0] in ("T", "T?"):
        if a[0] == "T?" or b[0] == "T?":
            return a[2] == b[2] and a[1] % 12 == b[1] % 12
    return False


def segments(token_list: list) -> list:
    """Each run of word tokens joined into one string; times and hard fragments stay on their own."""
    out = []
    for token in token_list:
        if not isinstance(token, str):
            out.append(token)
        elif out and isinstance(out[-1], list):
            out[-1].append(token)
        else:
            out.append([token])
    joined = []
    for item in out:
        if isinstance(item, list):
            run = ""
            for word in item:
                run = _join_words(run, word)
            joined.append(run)
        else:
            joined.append(item)
    return joined


def match_at(hay: list, start: int, needle_segments: list) -> int | None:
    """Index in ``hay`` after ``needle_segments`` matched from token ``start``, or None."""
    j = start
    for segment in needle_segments:
        if isinstance(segment, str):
            got = ""
            while j < len(hay) and isinstance(hay[j], str) and len(got) < len(segment):
                got = _join_words(got, hay[j])
                j += 1
            if got != segment:
                return None
        else:
            if j >= len(hay) or not _token_equal(segment, hay[j]):
                return None
            j += 1
    return j


def text_contains(hay: str, needle: str, *, rules: TextRules = WEB_RULES) -> bool:
    """The needle's tokens occur in the hay's on token boundaries (runs of words may be split differently)."""
    wanted = segments(tokens(needle, known_codes=codes(hay, rules=rules), rules=rules))
    if not wanted:
        return False
    have = tokens(hay, known_codes=codes(needle, rules=rules), rules=rules)
    return any(match_at(have, j, wanted) is not None for j in range(len(have)))


def text_starts_with(hay: str, needle: str) -> bool:
    """The hay's tokens start with the needle's."""
    have, wanted = tokens(hay, known_codes=codes(needle)), segments(tokens(needle, known_codes=codes(hay)))
    return bool(wanted) and match_at(have, 0, wanted) is not None


def text_equal(expected: str | None, actual: str | None, *, rules: TextRules = WEB_RULES,
               number_words: bool = False) -> bool:
    """Text tier: both texts give the same tokens.

    ``number_words`` makes number words equal digits where ``rules`` do not already do so.
    """
    if actual is None or expected is None:
        return False
    a = segments(tokens(expected, known_codes=codes(actual, rules=rules), rules=rules, number_words=number_words))
    b = segments(tokens(actual, known_codes=codes(expected, rules=rules), rules=rules, number_words=number_words))
    return len(a) == len(b) and all(_token_equal(x, y) for x, y in zip(a, b))


def text_equal_without_final_period(expected: str | None, actual: str | None, *,
                                    rules: TextRules = MACOS_RULES) -> bool:
    """Text tier for a field that must not end with a full stop: equal as text, and ``actual`` has none."""
    if actual is None or _FINAL_PERIOD.search(prepare(actual)):
        return False
    return text_equal(expected, actual, rules=rules)


def _name_key(text: str, known_codes=(), *, rules: TextRules = WEB_RULES) -> list:
    """A name with its separators removed: all word and time tokens joined (hard fragments are read as words)."""
    out, current = [], ""
    for token in tokens(text, plain_kinds=FRAGMENT_KINDS, known_codes=known_codes, rules=rules):
        if isinstance(token, tuple) and token[0] == "F":
            if current:
                out.append(current)
            out.append(token)
            current = ""
        else:
            current += token if isinstance(token, str) else f"{token[1]}:{token[2]:02d}"
    if current:
        out.append(current)
    return out


def _name_number_groups(text: str, known_codes=(), *, rules: TextRules = WEB_RULES) -> list[str]:
    """The groups of digits of a name, token by token: spaces inside a name do not count, but two numbers
    written apart are not one number."""
    groups = []
    for token in tokens(text, plain_kinds=FRAGMENT_KINDS, known_codes=known_codes, rules=rules):
        if isinstance(token, str):
            groups.extend(re.findall(r"\d+", token))
    return groups


def _name_versions(text: str) -> list[str]:
    return [m.group().lower() for m in _NAME_VERSION.finditer(prepare(text))]


def split_extension(name: str | None, *, rules: TextRules = WEB_RULES) -> tuple[str, str | None]:
    """``"Budget 2027.xlsx"`` -> ``("Budget 2027", "xlsx")``; without an extension ``(name, None)``.

    Which extensions count is a matter of the rules: the known ones, or anything shaped like an extension.
    """
    stripped = (name or "").strip()
    m = _FILE_NAME[rules.any_file_extension].match(stripped)
    return (m.group(1), m.group(2).lower()) if m else (stripped, None)


def name_equal(expected: str | None, actual: str | None, *, rules: TextRules = WEB_RULES,
               literal_separators: bool = False) -> bool:
    """Name tier: equal names once separators and joined writing are ignored; extensions must agree.

    With ``literal_separators`` the separators are part of the name, and the names are compared as text.
    Where the rules keep number groups, the version markers and the groups of digits must agree as well
    (``Plan v2`` is not ``Plan v 2``, ``Room 12 3`` is not ``Room 123``).
    """
    if actual is None or expected is None:
        return False
    if rules.names_keep_number_groups and _name_versions(expected) != _name_versions(actual):
        return False
    if literal_separators:
        return text_equal(expected, actual, rules=rules)
    expected_stem, expected_ext = split_extension(expected, rules=rules)
    actual_stem, actual_ext = split_extension(actual, rules=rules)
    if expected_ext != actual_ext:
        return False
    expected_codes, actual_codes = codes(expected_stem, rules=rules), codes(actual_stem, rules=rules)
    expected_key = _name_key(expected_stem, actual_codes, rules=rules)
    if not expected_key or expected_key != _name_key(actual_stem, expected_codes, rules=rules):
        return False
    return (not rules.names_keep_number_groups
            or _name_number_groups(expected_stem, actual_codes, rules=rules)
            == _name_number_groups(actual_stem, expected_codes, rules=rules))


def _single_spaced(text) -> str:
    return " ".join(str(text).split())


def match(tier: str, expected: str | None, actual: str | None, *, rules: TextRules = WEB_RULES,
          number_words: bool = False, raw: bool = False) -> bool:
    """Compare ``actual`` with ``expected`` in a tier (``contains``: expected occurs in actual).

    ``number_words`` applies to the text tier (see :func:`text_equal`); ``raw`` makes the exact tier compare
    the strings verbatim, whitespace included.
    """
    if tier == "exact":
        if actual is None or expected is None:
            return False
        if raw:
            return str(expected) == str(actual)
        return _single_spaced(expected) == _single_spaced(actual)
    if tier == "text":
        return text_equal(expected, actual, rules=rules, number_words=number_words)
    if tier == "name":
        return name_equal(expected, actual, rules=rules)
    if tier == "contains":
        return actual is not None and expected is not None and text_contains(actual, expected, rules=rules)
    raise ValueError(f"unknown tier {tier!r}")


# ------------------------------------------------------------------ selector strings against effect fields

def html_to_text(text: str | None) -> str:
    """HTML or plain text as single-spaced plain text (tags removed, entities decoded)."""
    text = re.sub(r"<br\s*/?>|</p>|</div>", " ", text or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ")
    return " ".join(text.split())


# Normalisers a field-tier entry can name in its "normalise" key.
NORMALISERS: Mapping[str, Callable[[str | None], str]] = {"html_to_text": html_to_text}


def field_tier(field_tiers: Mapping[str, object], kind: str, field: str):
    """The tier entry of field ``field`` of effects of kind ``kind``, or None when the field is compared verbatim.

    An entry is a tier name (``"name"`` / ``"text"``), a composite ``{"sep": separator, "names": [part indexes] |
    "all"}`` or a normalised field ``{"tier": tier name, "normalise": normaliser name}``.
    """
    return field_tiers.get(f"{kind}.{field}")


def split_anchor(want: str) -> tuple[str, str]:
    """How a selector string is anchored, and its text: ``'"x"'`` is the whole value, ``'"x'`` a prefix,
    ``'x"'`` a suffix, anything else may occur anywhere."""
    if len(want) >= 2 and want.startswith('"') and want.endswith('"'):
        return ANCHOR_WHOLE, want[1:-1]
    if want.startswith('"'):
        return ANCHOR_PREFIX, want[1:]
    if want.endswith('"'):
        return ANCHOR_SUFFIX, want[:-1]
    return ANCHOR_ANY, want


def normalised_value_matches(value, text: str, tier: Mapping[str, str]) -> bool:
    """A whole-value selector text against a normalised field: both sides go through the entry's normaliser and
    are then compared in its tier."""
    if not isinstance(value, str):
        return False
    normalise = NORMALISERS[tier["normalise"]]
    return match(tier["tier"], normalise(text), normalise(value))


def _letters_and_digits(text: str) -> str:
    """The letters and digits of a text, canonical word by word: the key for prefix / suffix anchors, where the
    value may carry more than the name (a folder path in front of it)."""
    words = re.findall(r"[^\W_]+", _digits_for_number_words(prepare(text)).lower())
    return "".join(_canonical_word(word) for word in words)


def _composite_matches(value: str, anchor: str, text: str, composite: Mapping[str, object]) -> bool:
    """A composite field, e.g. ``"<account> -> <payee>"`` with ``{"sep": " -> ", "names": [1]}``.

    The parts of the selector text line up with consecutive parts of the value. A part listed in ``names`` (or
    every part for ``"all"``) is compared in the name tier, the others verbatim; unless anchored, the first part
    may be the end of a value part and the last one the start of one.
    """
    separator = composite["sep"]
    bare = separator.lstrip()
    if text.startswith(bare) and not text.startswith(separator):  # the selector opens with the separator
        text = separator + text[len(bare):]
    wanted, parts = text.split(separator), value.split(separator)
    names = composite["names"]
    for offset in range(len(parts) - len(wanted) + 1):
        if anchor in (ANCHOR_WHOLE, ANCHOR_PREFIX) and offset:
            break
        if anchor in (ANCHOR_WHOLE, ANCHOR_SUFFIX) and offset + len(wanted) != len(parts):
            continue
        ok = True
        for i, want in enumerate(wanted):
            part, first, last = parts[offset + i], i == 0, i == len(wanted) - 1
            if not want.strip():
                ok = first
            elif names == "all" or (offset + i) in names:
                ok = name_equal(want, part)
            elif first and anchor in (ANCHOR_SUFFIX, ANCHOR_ANY) and len(wanted) > 1:
                ok = part.endswith(want)
            elif last and anchor in (ANCHOR_PREFIX, ANCHOR_ANY) and len(wanted) > 1:
                ok = part.startswith(want)
            else:
                ok = part == want
            if not ok:
                break
        if ok:
            return True
    return False


def tier_value_matches(value, want: str, tier) -> bool:
    """A selector string against a field value (or one element of a list value) in the field's tier, with the
    anchoring of :func:`split_anchor`. ``tier`` is a tier name or a composite entry."""
    items = value if isinstance(value, list) else [value]
    anchor, text = split_anchor(want)
    if not text.strip():
        return False
    if isinstance(tier, dict):
        return any(isinstance(item, str) and _composite_matches(item, anchor, text, tier) for item in items)
    for item in items:
        if not isinstance(item, str):
            continue
        if anchor == ANCHOR_WHOLE and (name_equal(text, item) if tier == "name" else text_equal(text, item)):
            return True
        if anchor == ANCHOR_PREFIX and (_letters_and_digits(item).startswith(_letters_and_digits(text))
                                        if tier == "name" else text_starts_with(item, text)):
            return True
        if anchor == ANCHOR_SUFFIX and _letters_and_digits(item).endswith(_letters_and_digits(text)):
            return True
        if anchor == ANCHOR_ANY and text_contains(item, text):
            return True
    return False
