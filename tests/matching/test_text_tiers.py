"""Tiered text comparison, on invented texts."""
import pytest

from duplexcua.matching import text_tiers as tt


def test_exact_tier_ignores_only_whitespace_runs():
    assert tt.match("exact", "red  kite\n", "red kite")
    assert not tt.match("exact", "red kite", "Red kite")
    assert not tt.match("exact", "red kite", None)


def test_text_tier_ignores_case_punctuation_and_word_boundaries():
    assert tt.match("text", "Stand-up at the lake", "standup, at the Lake!")
    assert not tt.match("text", "stand up at the lake", "stand up at the pond")
    assert not tt.match("text", None, "x") and not tt.match("text", "x", None)


def test_number_words_equal_digits():
    assert tt.text_equal("forty kites", "40 kites")
    assert tt.text_equal("twenty-four kites", "24 kites")
    assert not tt.text_equal("20 4 kites", "24 kites")


def test_numbers_keep_their_inner_punctuation():
    assert not tt.text_equal("pay 9:30", "pay 9.30")
    assert tt.tokens("add 1,200 and -3") == ["add", "1,200", "and", "-3"]


def test_british_spelling_equals_american():
    assert tt.text_equal("organise the colour chart", "organize the color chart")
    assert tt.text_equal("she analysed it", "she analyzed it")


def test_times_of_day_are_unified():
    assert tt.text_equal("meet at 10:00", "meet at 10 AM")
    assert tt.text_equal("meet at 3 p.m.", "meet at 15:00")
    assert tt.text_equal("meet at ten o'clock", "meet at 10 pm")
    assert tt.text_equal("meet at ten o'clock", "meet at 10:00")
    assert not tt.text_equal("meet at 10 AM", "meet at 10 PM")
    assert tt.tokens("13:00 pm") == ["13:00", "pm"]


def test_day_half_written_in_cjk_before_the_time():
    # xia-wu (afternoon) 9:30 is 21:30
    assert tt.tokens("\u4e0b\u53489:30") == [("T", 21, 30)]
    assert tt.text_equal("\u4e0b\u53489:30", "9:30 pm")


def test_cjk_characters_are_single_tokens():
    assert tt.tokens("\u7ea2\u8272kite") == ["\u7ea2", "\u8272", "kite"]


@pytest.mark.parametrize("a, b, equal", [
    ("mail pat@kite.example now", "mail PAT@Kite.Example now", True),
    ("mail pat@kite.example now", "mail pat@kite.sample now", False),
    ("run zeta.load() first", "run Zeta.Load() first", True),
    ("run zeta.load() first", "run zeta.load[] first", False),
    ("ship 3.4.0 RC 2", "ship 3.4.0-rc.2", True),
    ("ship 3.4.0 RC two", "ship 3.4.0-rc.2", True),
    ("ship 3.4.0 rc 2", "ship 3.4.1 rc 2", False),
    ("ticket QRX-2031-7", "ticket qrx-2031-7", True),
    ("tag #nine", "tag #9", False),
    ("open notes/plan.md", "open Notes/Plan.md", True),
    ("i.e. the kite", "i e the kite", True),
])
def test_hard_fragments_compare_verbatim_but_without_case(a, b, equal):
    assert tt.text_equal(a, b) is equal


def test_a_code_is_only_recognised_in_lower_case_when_the_other_side_has_it():
    assert tt.codes("ticket QRX-2031-7") == frozenset({"qrx-2031-7"})
    assert tt.codes("ticket qrx-2031-7") == frozenset()
    assert [f[2] for f in tt.fragments("ticket qrx-2031-7", known_codes={"qrx-2031-7"})] == ["code"]


def test_name_tier_ignores_separators_and_compares_the_extension_apart():
    assert tt.match("name", "Kite Budget 2031", "KiteBudget_2031")
    assert tt.match("name", "Kite Budget 2031.xlsx", "kite-budget-2031.XLSX")
    assert not tt.match("name", "Kite Budget 2031.xlsx", "Kite Budget 2031.csv")
    assert not tt.match("name", "Kite Budget 2031", "Kite Budget 2032")
    assert not tt.match("name", "...", "...")
    assert tt.split_extension(" plan b.md ") == ("plan b", "md")
    assert tt.split_extension("plan") == ("plan", None)


def test_contains_tier_matches_on_token_boundaries():
    assert tt.match("contains", "red kite", "The Red-Kite club")
    assert tt.match("contains", "redkite", "the red kite club")
    assert not tt.match("contains", "red kit", "the red kite club")
    assert not tt.match("contains", "...", "the red kite club")


def test_unknown_tier_is_an_error():
    with pytest.raises(ValueError):
        tt.match("loose", "a", "a")


def test_text_starts_with():
    assert tt.text_starts_with("Red kite club news", "red-kite")
    assert not tt.text_starts_with("The red kite club", "red kite")
    assert not tt.text_starts_with("anything", "")


def test_split_anchor():
    assert tt.split_anchor('"kite"') == (tt.ANCHOR_WHOLE, "kite")
    assert tt.split_anchor('"kite') == (tt.ANCHOR_PREFIX, "kite")
    assert tt.split_anchor('kite"') == (tt.ANCHOR_SUFFIX, "kite")
    assert tt.split_anchor("kite") == (tt.ANCHOR_ANY, "kite")
    assert tt.split_anchor('"') == (tt.ANCHOR_PREFIX, "")


def test_field_tier_lookup():
    table = {"zoo.pen_created.object": "name"}
    assert tt.field_tier(table, "zoo.pen_created", "object") == "name"
    assert tt.field_tier(table, "zoo.pen_created", "size") is None


@pytest.mark.parametrize("want, value, tier, expected", [
    ('"Kite Budget 2031"', "KiteBudget_2031", "name", True),
    ('"Kite Budget"', "KiteBudget_2031", "name", False),
    ('"Kite Budget', "Kite-Budget 2031", "name", True),
    ('Budget 2031"', "Shelf/Kite budget_2031", "name", True),
    ("budget", "The Kite-Budget 2031", "name", True),
    ("budge", "The Kite-Budget 2031", "name", False),
    ('"forty kites"', "40 Kites!", "text", True),
    ('"forty', "40 kites", "text", True),
    ('kites"', "40 kites", "text", True),
    ('"  "', "anything", "name", False),
    ('"Kite"', ["Owl", "kite"], "name", True),
    ('"Kite"', [3, None], "name", False),
    ('"Kite"', 7, "text", False),
])
def test_tier_value_matches_keeps_the_anchoring(want, value, tier, expected):
    assert tt.tier_value_matches(value, want, tier) is expected


ROW = {"sep": " -> ", "names": [1]}       # "<fixed part> -> <new name>"
PATHLIKE = {"sep": "/", "names": "all"}   # every part is a new name


@pytest.mark.parametrize("want, value, composite, expected", [
    ("-> Pat Rowan", "out 12.00 Main -> PatRowan", ROW, True),
    ("Main -> Pat Rowan", "out 12.00 Main -> pat_rowan", ROW, True),
    ("Main -> Pat", "out 12.00 Main -> Pat Rowan", ROW, False),
    ('"Main -> Pat Rowan"', "out 12.00 Main -> Pat Rowan", ROW, False),
    ('"out 12.00 Main -> Pat Rowan"', "out 12.00 Main -> PatRowan", ROW, True),
    ('"out 12.00 Main', "out 12.00 Main -> PatRowan", ROW, True),
    ('"Board Blue/First Card"', "BoardBlue/first-card", PATHLIKE, True),
    ('First Card"', "BoardBlue/first-card", PATHLIKE, True),
    ('"First Card', "BoardBlue/first-card", PATHLIKE, False),
])
def test_composite_fields_match_part_by_part(want, value, composite, expected):
    assert tt.tier_value_matches(value, want, composite) is expected


def test_html_to_text_and_normalised_fields():
    assert tt.html_to_text("<p>Red&nbsp;kite<br />club</p>") == "Red kite club"
    assert tt.html_to_text(None) == ""
    tier = {"tier": "text", "normalise": "html_to_text"}
    assert tt.normalised_value_matches("<p>Forty kites</p>", "40 kites", tier)
    assert not tt.normalised_value_matches("<p>Forty kites</p>", "40", tier)
    assert not tt.normalised_value_matches(["<p>40 kites</p>"], "40 kites", tier)


# ------------------------------------------------------------------ macOS rules

MACOS = tt.MACOS_RULES


def test_web_rules_are_the_default():
    assert tt.text_equal("forty kites", "40 kites", rules=tt.WEB_RULES)
    assert tt.match("text", "forty kites", "40 kites")
    assert tt.split_extension("kite.band") == ("kite.band", None)
    assert tt.name_equal("Kite Plan v2", "Kite Plan v 2")


def test_macos_number_words_equal_digits_only_on_request():
    assert not tt.text_equal("forty kites", "40 kites", rules=MACOS)
    assert tt.text_equal("forty kites", "40 kites", rules=MACOS, number_words=True)
    assert tt.text_equal("twenty-four kites", "24 kites", rules=MACOS, number_words=True)
    assert not tt.match("text", "ten kites", "10 kites", rules=MACOS)
    assert tt.match("text", "ten kites", "10 kites", rules=MACOS, number_words=True)
    assert tt.text_equal("organise the kites", "Organize the kites!", rules=MACOS)


@pytest.mark.parametrize("numeral, digits", [
    ("\u4e09\u6708", "3\u6708"),                          # san yue: the third month
    ("\u7b2c\u5341\u4e8c\u7ae0", "\u7b2c12\u7ae0"),       # di shi-er zhang: chapter twelve
    ("\u4e8c\u5341\u56db\u4e2a", "24\u4e2a"),             # er-shi-si ge: twenty-four pieces
    ("\u4e00\u767e\u96f6\u4e94\u9875", "105\u9875"),      # yi-bai ling wu ye: 105 pages
    ("\u4e8c\u3007\u4e8c\u4e03\u5e74", "2027\u5e74"),     # digits written one by one: the year 2027
    ("\u5468\u4e09", "\u5468\u4e09"),                     # zhou san (Wednesday) names a day
    ("\u7f16\u53f7\u4e09", "\u7f16\u53f7\u4e09"),         # bian-hao san: a serial number
    ("\u7b2c\u4e09\u7248", "\u7b2c\u4e09\u7248"),         # di san ban: an edition
    ("\u4e00\u4e8c\u6708", "\u4e00\u4e8c\u6708"),         # two numerals side by side are not twelve
    ("\u4e09", "\u4e09"),                                 # nothing is counted
])
def test_macos_chinese_numerals_as_digits(numeral, digits):
    assert tt.tokens(numeral, rules=MACOS, number_words=True) == tt.tokens(digits, rules=MACOS)
    assert tt.text_equal(numeral, digits, rules=MACOS, number_words=True)
    assert tt.text_equal(numeral, digits, rules=MACOS) == (numeral == digits)


def test_macos_any_extension_makes_a_file_name():
    assert tt.split_extension("kite.band", rules=MACOS) == ("kite", "band")
    assert tt.split_extension("kite", rules=MACOS) == ("kite", None)
    assert tt.tokens("open red-kite.band now", rules=MACOS) == ["open", ("F", "file:red-kite.band"), "now"]
    assert tt.tokens("open kite.m3u now", rules=MACOS) == ["open", ("F", "file:kite.m3u"), "now"]
    assert tt.tokens("open kite.txt now", rules=MACOS) == ["open", ("F", "file:kite.txt"), "now"]
    assert tt.tokens("call zeta.load now", rules=MACOS) == ["call", ("F", "dotted:zeta.load"), "now"]
    assert not tt.name_equal("kite.band", "kite.logicx", rules=MACOS)
    assert tt.name_equal("Red Kite.band", "red_kite.BAND", rules=MACOS)


def test_macos_paths_may_have_no_latin_letters():
    cjk_path = "\u7ea2/\u8272"  # two CJK segments
    assert tt.tokens(cjk_path, rules=MACOS) == [("F", "path:" + cjk_path)]
    assert tt.tokens(cjk_path) == ["\u7ea2", "\u8272"]
    assert tt.tokens("5/22", rules=MACOS) == ["5/22"]


def test_macos_names_keep_version_markers_and_digit_groups():
    assert tt.name_equal("Kite Plan v2", "kite-plan V2", rules=MACOS)
    assert not tt.name_equal("Kite Plan v2", "Kite Plan v 2", rules=MACOS)
    assert not tt.name_equal("Kite Plan v2", "Kite Plan v2.1", rules=MACOS)
    assert not tt.name_equal("Room 12 3", "Room 123", rules=MACOS)
    assert tt.name_equal("Room 12 3", "Room 123")
    assert tt.name_equal("Red Kite 12", "RedKite_12", rules=MACOS)
    assert not tt.name_equal("Kite two", "Kite 2", rules=MACOS)
    assert tt.match("name", "Red Kite 12", "RedKite_12", rules=MACOS)


def test_macos_names_with_literal_separators_compare_as_text():
    assert tt.name_equal("red-kite.band", "Red-Kite.band", rules=MACOS, literal_separators=True)
    assert not tt.name_equal("red-kite.band", "red kite.band", rules=MACOS, literal_separators=True)
    assert tt.name_equal("red-kite.band", "red kite.band", rules=MACOS)


def test_text_equal_without_final_period():
    assert tt.text_equal_without_final_period("red kite", "Red kite")
    assert tt.text_equal_without_final_period("red kite", "Red kite!")
    assert not tt.text_equal_without_final_period("red kite", "Red kite.")
    assert not tt.text_equal_without_final_period("red kite", "Red kite\u3002 ")  # ideographic full stop
    assert not tt.text_equal_without_final_period("red kite", None)
    assert tt.text_equal_without_final_period("forty kites", "40 kites", rules=tt.WEB_RULES)
    assert not tt.text_equal_without_final_period("forty kites", "40 kites")


def test_macos_contains_and_raw_exact():
    assert tt.text_contains("fly the Red-Kite today", "red kite", rules=MACOS)
    assert not tt.text_contains("fly 40 kites", "forty kites", rules=MACOS)
    assert tt.match("contains", "red kite", "fly the red kite", rules=MACOS)
    assert tt.match("exact", "red  kite", "red kite", rules=MACOS)
    assert not tt.match("exact", "red  kite", "red kite", raw=True)
    assert tt.match("exact", "red kite\n", "red kite\n", raw=True)
