"""A weekly portion named by one bare word, and "(old) [new]" emendations (Otzaria/otzaria#7631).

"וַיָּשׇׁב" in II Kings 1:13 was linked to Parashat Vayeshev; "נח)" (paragraph 58) to
Noach; "(לך) [לי]" to Lech Lecha. A bare name is a portion only with printed proof.
"""
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import link_books  # noqa: E402


def portion(title, first, last, normal):
    return types.SimpleNamespace(index=types.SimpleNamespace(title=title), sections=first, toSections=last,
                                 normal=lambda: normal)


VAYESHEV = portion("Genesis", [37, 1], [40, 23], "Genesis 37:1-40:23")
NOACH = portion("Genesis", [6, 9], [11, 32], "Genesis 6:9-11:32")
LECH = portion("Genesis", [12, 1], [17, 27], "Genesis 12:1-17:27")
MISHPATIM = portion("Exodus", [21, 1], [24, 18], "Exodus 21:1-24:18")
EIKEV = portion("Deuteronomy", [7, 12], [11, 25], "Deuteronomy 7:12-11:25")
TZAV = portion("Leviticus", [6, 1], [8, 36], "Leviticus 6:1-8:36")
KEDOSHIM = portion("Leviticus", [19, 1], [20, 27], "Leviticus 19:1-20:27")

# Excerpts of the portions' own text, as Sefaria serves it (vocalized, with a large letter).
TEXTS = {
    "Genesis 6:9-11:32": "אֵ֚לֶּה תּוֹלְדֹ֣ת נֹ֔חַ נֹ֗חַ אִ֥ישׁ צַדִּ֛יק תָּמִ֥ים הָיָ֖ה בְּדֹֽרֹתָ֑יו "
                         "וַיָּ֨פֶץ יְהֹוָ֥ה אֹתָ֛ם מִשָּׁ֖ם עַל־פְּנֵ֣י כׇל־הָאָ֑רֶץ",
    "Genesis 12:1-17:27": "וּבֵרַכְתִּ֣י אֹתָ֔הּ וְגַ֨ם נָתַ֧תִּי מִמֶּ֛נָּה לְךָ֖ בֵּ֑ן",
    "Exodus 21:1-24:18": "עָזֹ֥ב תַּעֲזֹ֖ב עִמּֽוֹ׃ עַל־כׇּל־דְּבַר־פֶּ֡שַׁע עַל־שׁוֹר֩ עַל־חֲמ֨וֹר",
    "Deuteronomy 7:12-11:25": "אֶת־יְהֹוָ֧ה אֱלֹהֶ֛יךָ תִּירָ֖א אֹת֣וֹ תַעֲבֹ֑ד וּב֣וֹ תִדְבָּ֔ק",
    "Leviticus 6:1-8:36": "זֶ֡ה קׇרְבַּן֩ אַהֲרֹ֨ן וּבָנָ֜יו",
    "Leviticus 19:1-20:27": "קְדֹשִׁ֣ים תִּהְי֑וּ כִּ֣י קָד֔וֹשׁ אֲנִ֖י יְהֹוָ֥ה אֱלֹהֵיכֶֽם׃ הוֹכֵ֤חַ תּוֹכִ֨יחַ֙ אֶת־עֲמִיתֶ֔ךָ",
    "Genesis 37:1-40:23": "וַיֵּ֣שֶׁב יַֽעֲקֹ֔ב בְּאֶ֖רֶץ מְגוּרֵ֣י אָבִ֑יו",
    "Deuteronomy 3:23-7:11": "וְאַתֶּם֙ הַדְּבֵקִ֔ים בַּיהֹוָ֖ה אֱלֹהֵיכֶ֑ם חַיִּ֥ים כֻּלְּכֶ֖ם הַיּֽוֹם׃ "
                             "וּמְשַׁלֵּ֧ם לְשֹׂנְאָ֛יו אֶל־פָּנָ֖יו לְהַאֲבִיד֑וֹ",
    "Exodus 18:1-20:23": "וַיֹּ֤אמֶר יְהֹוָה֙ אֶל־מֹשֶׁ֔ה לֵ֥ךְ אֱמֹ֖ר אֶל־בְּנֵ֣י יִשְׂרָאֵ֑ל "
                         "מִזְבַּ֨ח אֲדָמָ֜ה תַּעֲשֶׂה־לִּ֗י וְאִם־מִזְבַּ֤ח אֲבָנִים֙ תַּעֲשֶׂה־לִּ֔י",
}
VAETCHANAN = portion("Deuteronomy", [3, 23], [7, 11], "Deuteronomy 3:23-7:11")
YITRO = portion("Exodus", [18, 1], [20, 23], "Exodus 18:1-20:23")
BEHAR = portion("Leviticus", [25, 1], [26, 2], "Leviticus 25:1-26:2")


def words(ref):
    return link_books.bare_portion_words(TEXTS.get(ref.normal(), ""))


def at(content, anchor, occurrence=0):
    start = -1
    for _ in range(occurrence + 1):
        start = content.index(anchor, start + 1)
    return start, start + len(anchor)


class BarePortionNameTest(unittest.TestCase):
    def misread(self, content, anchor, ref, occurrence=0, **kwargs):
        return link_books.bare_portion_name_misread(
            ref, content, *at(content, anchor, occurrence), portion_text=words, **kwargs)

    # --- dropped: an ordinary word, a number, an emendation, a label of another work ---
    def test_scripture_word_is_not_the_portion(self):
        # Otzaria/otzaria#7631: II Kings 1:13.
        self.assertTrue(self.misread("וַיָּשׇׁב וַיִּשְׁלַח שַׂר־חֲמִשִּׁים שְׁלִשִׁים", "וַיָּשׇׁב", VAYESHEV))

    def test_opening_lemma_and_prose_are_not_the_portion(self):
        self.assertTrue(self.misread("וישב יעקב בארץ מגורי אביו - ביקש לישב בשלוה", "וישב", VAYESHEV))
        self.assertTrue(self.misread("ומשם הלך לך ושב אל ביתו", "לך", LECH))

    def test_numbered_paragraph_is_not_the_portion(self):
        self.assertTrue(self.misread("נח) וכתב הרשב\"א דאף במת הקילו", "נח", NOACH))
        self.assertTrue(self.misread("<b>צו)</b> שם. ויש בהם ד' על ד'", "צו", TZAV))
        self.assertTrue(self.misread("ועיין במגלה עמוקות אופן (נז) קס\"ב (נח), ועיין", "נח", NOACH))

    def test_numeral_heading_without_bold_is_a_number(self):
        self.assertTrue(self.misread("<h3>צו</h3>", "צו", TZAV))
        self.assertTrue(self.misread("נח", "נח", NOACH))

    def test_parenthesis_without_a_verse_of_the_portion(self):
        self.assertTrue(self.misread("ר' יוחנן הוה יתיב ודריש כהדין קניקיליא (נח) אודיקת סרח", "נח", NOACH))
        # The quoted verse is in Vayeshev, not in Lech Lecha.
        self.assertTrue(self.misread("שנאמר (לך) וישב יעקב בארץ מגורי אביו", "לך", LECH))

    def test_bracket_is_the_editor_word(self):
        self.assertTrue(self.misread("ונאמר [קדושים] תהיו כי קדוש אני", "קדושים", KEDOSHIM))

    def test_emendation_is_not_a_quotation(self):
        self.assertTrue(self.misread("ואמר לו אם מעכשיו אתה נותן (לך) [לי] ה\"ה לך", "לך", LECH))
        self.assertTrue(self.misread("שנאמר הנה וגם נתתי (לך) ממנה [לך] בן", "לך", LECH))

    def test_label_of_another_work(self):
        self.assertTrue(self.misread("וכדאיתא בתו\"כ (קדושים) הוכח תוכיח את עמיתך", "קדושים", KEDOSHIM))
        self.assertTrue(self.misread("כמאמרם במדרש (וישב) וישב יעקב בארץ מגורי אביו", "וישב", VAYESHEV))

    def test_excerpt_label_under_a_recurring_work_heading(self):
        # Aspaklaria: "...(נח)" closes an excerpt of the work named in the <h4> above.
        content = "ועל כן אמר הכתוב ויפץ ה' אותם משם על פני כל הארץ. (נח)"
        self.assertTrue(self.misread(content, "נח", NOACH, under_heading=True))
        self.assertFalse(self.misread(content, "נח", NOACH))

    def test_vocalized_heading_is_scripture(self):
        self.assertTrue(self.misread("וַיֵּשֶׁב", "וַיֵּשֶׁב", VAYESHEV))

    # --- kept: printed proof ---
    def test_quoted_verse_after_the_name(self):
        self.assertFalse(self.misread("לעזור המשא מעל חברו שנאמר (משפטים) עזוב תעזוב עמו:", "משפטים", MISHPATIM))
        self.assertFalse(self.misread("לדון בדין תובע ונתבע שנ' (משפטים) על כל דבר פשע וגו' אשר יאמר",
                                      "משפטים", MISHPATIM))
        self.assertFalse(self.misread("לדבקה בו שנאמר (עקב) ובו תדבק:", "עקב", EIKEV))
        self.assertFalse(self.misread("ומיעוט שבחו בפניו שנ' (נח) נח איש צדיק תמים", "נח", NOACH))

    def test_an_announced_portion_needs_no_long_quotation(self):
        # Sefer Mitzvot Gadol: "שנאמר (משפטים) כי תצא אש וגו'".
        self.assertFalse(self.misread("לדון בנזקי האש שנאמר (משפטים) כי תצא אש וגו':", "משפטים", MISHPATIM))
        self.assertFalse(self.misread("קיימו מקרא שכתוב בתורה (קדושים), והייתם לי", "קדושים", KEDOSHIM))
        # Not announced: the same short words prove nothing.
        self.assertTrue(self.misread("לדון בנזקי האש (משפטים) כי תצא אש", "משפטים", MISHPATIM))
        # A name of two letters is also a chapter number: Isaiah 58, Psalms 96.
        self.assertTrue(self.misread("שנאמר (נח) הלא פרוס לרעב לחמך", "נח", NOACH))
        self.assertTrue(self.misread("שנאמר (צו) שירו לה' שיר חדש", "צו", TZAV))

    def test_quoted_verse_before_the_name(self):
        self.assertFalse(self.misread("פוץ, ויפץ ד' אותם (נח). אוץ, אץ לך", "נח", NOACH))

    def test_short_or_function_word_quote_proves_nothing(self):
        self.assertTrue(self.misread("שנאמר (נח) על פני", "נח", NOACH))
        self.assertTrue(self.misread("ואמר (עקב) ובו בעצמו", "עקב", EIKEV))

    def test_heading_line(self):
        self.assertFalse(self.misread("<b>וישב</b>", "וישב", VAYESHEV))
        self.assertFalse(self.misread("<b>צו</b>", "צו", TZAV))
        self.assertTrue(self.misread("<b>וישב</b> יעקב בארץ מגורי אביו", "וישב", VAYESHEV))

    def test_marker_word_before_the_name(self):
        self.assertFalse(self.misread("ועמ\"ש בפרשה וירא דקי\"ב", "וירא", portion(
            "Genesis", [18, 1], [22, 24], "Genesis 18:1-22:24")))
        self.assertFalse(self.misread("מענינא דיומא של הפרשה (נח) שקראו אז", "נח", NOACH))

    def test_only_bare_single_words_of_portion_ranges_are_judged(self):
        self.assertFalse(self.misread("בפרשת וישב יעקב", "בפרשת וישב", VAYESHEV))
        self.assertFalse(self.misread("כי תשא את ראש", "כי תשא", portion(
            "Exodus", [30, 11], [34, 35], "Exodus 30:11-34:35")))
        verse = portion("Genesis", [37, 1], [37, 1], "Genesis 37:1")
        self.assertFalse(self.misread("וישב יעקב", "וישב", verse))
        whole = portion("Genesis", [], [], "Genesis")
        self.assertFalse(self.misread("בראשית", "בראשית", whole))
        psalms = portion("Psalms", [1, 1], [2, 12], "Psalms 1-2")
        self.assertFalse(self.misread("ויצא", "ויצא", psalms))

    def test_prefixed_divine_name_and_one_changed_word(self):
        # D2: "בה'" is "ביהוה"; "על פניו" quotes "אל פניו".
        self.assertFalse(self.misread("(ואתחנן) ואתם הדבקים בה' אלקיכם חיים כלכם היום", "ואתחנן", VAETCHANAN))
        self.assertFalse(self.misread("כמאמר (ואתחנן) ומשלם לשונאיו על פניו להאבידו. וזהו", "ואתחנן", VAETCHANAN))
        # A generic formula proves no portion, even with one word changed.
        self.assertTrue(self.misread("ושם (יתרו) ויאמר ה' אל משה כה תאמר", "יתרו", YITRO))

    def test_two_word_quotation_after_a_quote_word(self):
        self.assertFalse(self.misread("וכתיב מזבח אדמה (יתרו). ועוד", "יתרו", YITRO))
        # Two long distinctive words need no quote word ("וחיית ורבית (נצבים)"); short ones do.
        self.assertFalse(self.misread("והוא מזבח אדמה (יתרו). ועוד", "יתרו", YITRO))
        self.assertTrue(self.misread("והוא תעשה לי (יתרו). ועוד", "יתרו", YITRO))

    def test_place_in_the_portion_inside_the_parenthesis(self):
        # D3: "(סוף יתרו)", "(עיין סוף X)", "בפרשת היום (X)".
        self.assertFalse(self.misread("וגבי מזבח כתיב (סוף יתרו) ואם מזבח אבנים", "יתרו", YITRO))
        self.assertFalse(self.misread("במעשה דשכם (עיין סוף וישלח), והמבואר", "וישלח", portion(
            "Genesis", [32, 4], [36, 43], "Genesis 32:4-36:43")))
        self.assertFalse(self.misread("ובזה יש לפרש בפרשת היום (נח) בפסוק", "נח", NOACH))
        self.assertTrue(self.misread("כמבואר בתו\"כ (סוף בהר) ועוד", "בהר", BEHAR))

    def test_marker_of_another_work(self):
        self.assertTrue(self.misread("ולא כדרשת התו\"כ פר' (בהר) דיליף לה מקרא", "בהר", BEHAR))
        self.assertFalse(self.misread("וזהו דברי הפסוק פר' (בהר) דיליף לה מקרא", "בהר", BEHAR))
        # "הפרשת תרומה" is the separating of terumah, "כסדר" is "in order".
        terumah = portion("Exodus", [25, 1], [27, 19], "Exodus 25:1-27:19")
        self.assertTrue(self.misread("ומצות הפרשת תרומה היא", "תרומה", terumah))
        self.assertTrue(self.misread("וכסדר נח ובניו", "נח", NOACH))

    def test_heading_with_special_shabbat_or_year(self):
        # D4: Sefat Emet, Shem MiShmuel.
        mishpatim = MISHPATIM
        self.assertFalse(self.misread("משפטים ופ' שקלים", "משפטים", mishpatim))
        self.assertFalse(self.misread("<b>משפטים ושקלים שנת תר\"פ</b>", "משפטים", mishpatim))
        self.assertFalse(self.misread("<b>צו ופרה שנת תרע\"ג.</b>", "צו", TZAV))
        self.assertTrue(self.misread("צו) ופרה אדומה", "צו", TZAV))
        self.assertTrue(self.misread("משפטים ישרים ותורות אמת", "משפטים", mishpatim))

    def test_announced_or_quoted_verse_on_either_side(self):
        # SMaG "שנאמר (משפטים) והפדה:", a verse with a word the text adds ("אשר לא [לו] יעדה").
        TEXTS["Exodus 21:1-24:18"] += " אִם־רָעָ֞ה בְּעֵינֵ֧י אֲדֹנֶ֛יהָ אֲשֶׁר־ל֥וֹ יְעָדָ֖הּ וְהֶפְדָּ֑הּ לְעַ֥ם נׇכְרִ֛י"
        self.addCleanup(TEXTS.__setitem__, "Exodus 21:1-24:18", TEXTS["Exodus 21:1-24:18"].rsplit(" אִם־רָעָ֞ה", 1)[0])
        self.assertFalse(self.misread("לפדות אמה העבריה שנאמר (משפטים) והפדה:", "משפטים", MISHPATIM))
        self.assertTrue(self.misread("לפדות אמה העבריה ואמר (משפטים) והפדה:", "משפטים", MISHPATIM))
        self.assertFalse(self.misread("שנאמר (משפטים) אם רעה בעיני אדניה אשר יעדה והפדה", "משפטים", MISHPATIM))
        # "(קדושים) בפסוק קדושים תהיו": the verse announced after the label.
        self.assertFalse(self.misread("[אות רס\"ה] (קדושים) בפסוק קדושים תהיו במדרש", "קדושים", KEDOSHIM))
        # "(תרומה. "אבני שהם" [כ"ה, ז'])": the quotation inside the parenthesis.
        TEXTS["Exodus 25:1-27:19"] = "אַבְנֵי־שֹׁ֕הַם וְאַבְנֵ֖י מִלֻּאִ֑ים"
        self.addCleanup(TEXTS.pop, "Exodus 25:1-27:19")
        terumah = portion("Exodus", [25, 1], [27, 19], "Exodus 25:1-27:19")
        self.assertFalse(self.misread('ועיין (תרומה. "אבני שהם" [כ"ה, ז\']) ועוד', "תרומה", terumah))
        self.assertTrue(self.misread('ועיין (תרומה. "אבני חשן" [כ"ה, ז\']) ועוד', "תרומה", terumah))

    def test_corrected_portion_after_its_marker(self):
        vayera = portion("Genesis", [18, 1], [22, 24], "Genesis 18:1-22:24")
        self.assertFalse(self.misread("כמבואר בפרשת (לך לך) [וירא] עיין שם", "וירא", vayera))
        self.assertTrue(self.misread("ואמר (לך לך) [וירא] עיין שם", "וירא", vayera))

    def test_ketiv_is_not_quoted(self):
        text = ('אִם־רָעָ֞ה בְּעֵינֵ֧י אֲדֹנֶ֛יהָ אֲשֶׁר־<span class="mam-kq"><span class="mam-kq-q">[ל֥וֹ]</span> '
                '<span class="mam-kq-k">(לא)</span></span> יְעָדָ֖הּ וְהֶפְדָּ֑הּ')
        self.assertIn(" אשר ל יעדה הפדה ", link_books.bare_portion_words(text))

    def test_lemma_of_scripture_stays_dropped(self):
        # "נח שם חם ויפת" (1 Chronicles 1:4 and its commentaries) opens a line: a lemma.
        self.assertTrue(self.misread("נח שם חם ויפת. כתיב ויקרא את שמו נח", "נח", NOACH))

    def test_missing_text_fails_closed(self):
        self.assertTrue(link_books.bare_portion_name_misread(
            NOACH, "שנ' (נח) נח איש צדיק תמים", *at("שנ' (נח) נח איש צדיק תמים", "נח"),
            portion_text=lambda ref: ""))

    def test_perturbation_does_not_change_the_decision(self):
        noise = "ובכן נבוא לענין אחר לגמרי. "
        for content, anchor, ref, dropped in (
                ("לעזור המשא שנאמר (משפטים) עזוב תעזוב עמו:", "משפטים", MISHPATIM, False),
                ("כהדין קניקיליא (נח) אודיקת סרח", "נח", NOACH, True),
                ("פוץ, ויפץ ד' אותם (נח). אוץ", "נח", NOACH, False)):
            self.assertEqual(self.misread(noise + content + " " + noise, anchor, ref), dropped)


class ParenthesizedEmendationTest(unittest.TestCase):
    def emendation(self, content, anchor):
        return link_books.parenthesized_emendation(content, *at(content, anchor))

    def test_old_reading_before_the_correction(self):
        self.assertTrue(self.emendation("ואי (לך) [לא] מתיא לא גביא", "לך"))
        self.assertTrue(self.emendation("כדאיתא (בפ\"א) [בפ\"ח שרצים, שבת ק\"ח ע\"ב] הל'", "בפ\"א"))
        self.assertTrue(self.emendation("והיינו ( דתניא )[דתנן] מי שמת", "דתניא"))
        self.assertTrue(self.emendation("וקשה ( <b>ב</b> )[מ]פרק בתרא", "ב"))

    def test_not_an_emendation(self):
        # Ein Yaakov: an ibid whose verse the editor supplies in brackets.
        self.assertFalse(self.emendation("וּכְתִיב: (שם) [\"וַיִּשְׁלַח תַּבְנִית יָד", "שם"))
        self.assertFalse(self.emendation("כדאיתא (שבת) [1] ועוד", "שבת"))  # a footnote mark
        self.assertFalse(self.emendation("כדאיתא (שבת כג) [דף ב]", "שבת כג"))  # more than one word
        self.assertFalse(self.emendation("כדאיתא בשבת [לי] ועוד", "בשבת"))
        self.assertFalse(self.emendation("כדאיתא (שבת) ועוד [לי]", "שבת"))


if __name__ == "__main__":
    unittest.main()


class HistoryTransparencyTest(unittest.TestCase):
    """D1: a dropped non-citation must not cut the "שם" chain of the citation before it."""

    def test_ibid_after_an_emendation_keeps_its_antecedent(self):
        from unittest import mock
        from test_recovery_evidence import QuoteFixtures, Verse, citation, VERSES, BOOKS
        fixtures = QuoteFixtures()
        fixtures.addCleanup = self.addCleanup
        fixtures.setUp()
        text = "וירא ישראל את בני יוסף (בראשית מח ח) ואמר (לך) [לי] ועוד בזה (שם שם יג)"
        first = citation(text, "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                         refs=[Verse("Genesis 48:8")])
        word = citation(text, "לך", [("NAMED", "לך")], refs=[Verse("Genesis 48:12")])
        ibid = citation(text, "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                        refs=[Verse("Genesis 48:13"), Verse("Proverbs 19:13")])
        ibid.resolved_raw_refs = [types.SimpleNamespace(ref=Verse("Genesis 48:13"), context_type=None),
                                  types.SimpleNamespace(ref=Verse("Genesis 1:5"), context_type=None)]
        linker = types.SimpleNamespace(bulk_link=lambda *_a, **_k: [
            types.SimpleNamespace(resolved_refs=[first, word, ibid])])
        with mock.patch.object(link_books, "clause_names_elsewhere", return_value=False):
            records, _ = link_books.process_batch(
                linker, link_books.BookKey("Sefaria", "ספר"), [(0, text, None)], lambda _: None,
                context_ref_factory=Verse)
        self.assertEqual([r.target_ref for r in records], ["Genesis 48:8", "Genesis 48:13"])

    def test_bare_ibid_after_a_dropped_lemma_abstains(self):
        # Aspaklaria "מקץ - ... (שם)": "שם" is the lemma's verse, not the citation before.
        from unittest import mock
        from test_recovery_evidence import QuoteFixtures, Verse, citation
        fixtures = QuoteFixtures()
        fixtures.addCleanup = self.addCleanup
        fixtures.setUp()

        class Portion(Verse):
            def __init__(self):
                super().__init__("Genesis 48:12")
                self.sections, self.toSections, self._normal = [48, 1], [50, 26], "Genesis 48:1-50:26"

            def is_range(self):
                return True

        first_line = "וירא ישראל את בני יוסף (בראשית מח ח)"
        lemma_line = "ויחי - ענין אחר לגמרי בזה (שם) ועוד (שם שם יג)"
        first = citation(first_line, "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                         refs=[Verse("Genesis 48:8")])
        lemma = citation(lemma_line, "ויחי", [("NAMED", "ויחי")], refs=[Portion()])
        bare = citation(lemma_line, "שם", [("IBID", "שם")], refs=[Verse("Genesis 48:8")])
        numbered = citation(lemma_line, "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                            refs=[Verse("Genesis 48:13"), Verse("Proverbs 19:13")])
        numbered.resolved_raw_refs = [types.SimpleNamespace(ref=Verse("Genesis 48:13"), context_type=None),
                                      types.SimpleNamespace(ref=Verse("Genesis 1:5"), context_type=None)]
        docs = [types.SimpleNamespace(resolved_refs=[first]),
                types.SimpleNamespace(resolved_refs=[lemma, bare, numbered])]
        linker = types.SimpleNamespace(bulk_link=lambda *_a, **_k: docs)
        with mock.patch.object(link_books, "clause_names_elsewhere", return_value=False), \
                mock.patch.object(link_books, "_bp_portion_text", lambda normal: ""):
            records, _ = link_books.process_batch(
                linker, link_books.BookKey("Sefaria", "ספר"), [(0, first_line, None), (1, lemma_line, None)],
                lambda _: None, context_ref_factory=Verse)
        self.assertEqual([(r.line_index, r.target_ref) for r in records],
                         [(0, "Genesis 48:8"), (1, "Genesis 48:13")])

    def test_bare_ibid_on_the_next_line_after_a_dropped_lemma_abstains(self):
        from unittest import mock
        from test_recovery_evidence import QuoteFixtures, Verse, citation
        fixtures = QuoteFixtures()
        fixtures.addCleanup = self.addCleanup
        fixtures.setUp()

        class Portion(Verse):
            def __init__(self):
                super().__init__("Genesis 48:12")
                self.sections, self.toSections, self._normal = [48, 1], [50, 26], "Genesis 48:1-50:26"

            def is_range(self):
                return True

        lines = ["וירא ישראל את בני יוסף (בראשית מח ח)", "ויחי - ענין אחר לגמרי בזה", "ועוד דבר אחר בזה (שם)",
                 "וירא ישראל את בני יוסף (בראשית מח ח) ועוד (שם)"]
        docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "בראשית מח ח", [
                    ("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")], refs=[Verse("Genesis 48:8")])]),
                types.SimpleNamespace(resolved_refs=[citation(lines[1], "ויחי", [("NAMED", "ויחי")], refs=[Portion()])]),
                types.SimpleNamespace(resolved_refs=[citation(lines[2], "שם", [("IBID", "שם")], refs=[Verse("Genesis 48:8")])]),
                types.SimpleNamespace(resolved_refs=[
                    citation(lines[3], "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                             refs=[Verse("Genesis 48:8")]),
                    citation(lines[3], "שם", [("IBID", "שם")], refs=[Verse("Genesis 48:8")])])]
        linker = types.SimpleNamespace(bulk_link=lambda *_a, **_k: docs)
        with mock.patch.object(link_books, "clause_names_elsewhere", return_value=False), \
                mock.patch.object(link_books, "_bp_portion_text", lambda normal: ""):
            records, _ = link_books.process_batch(
                linker, link_books.BookKey("Sefaria", "ספר"), [(i, line, None) for i, line in enumerate(lines)], lambda _: None,
                context_ref_factory=Verse)
        # The emitted citation on line 3 ends the lemma's reach: its own "(שם)" links again.
        self.assertEqual([(r.line_index, r.target_ref) for r in records],
                         [(0, "Genesis 48:8"), (3, "Genesis 48:8"), (3, "Genesis 48:8")])


class PortionIbidTest(unittest.TestCase):
    """The book of a dropped bare portion word, for a following "(שם ...)" only."""

    def ibid(self, anchor, parts, refs, portion_ref, word, lemma=()):
        from test_recovery_evidence import citation
        text = "דבר אחר (" + anchor + ")"
        rr = citation(text, anchor, parts, refs=refs)
        texts = {"Genesis 44:18": "וַיִּגַּ֨שׁ אֵלָ֜יו יְהוּדָ֗ה וַיֹּ֘אמֶר֮ בִּ֣י אֲדֹנִי֒",
                 "Genesis 18:31": "וַיֹּ֗אמֶר הִנֵּה־נָ֤א הוֹאַ֙לְתִּי֙ לְדַבֵּ֣ר אֶל־אֲדֹנָ֔י",
                 "Genesis 41:1": "וַיְהִ֕י מִקֵּ֖ץ שְׁנָתַ֣יִם יָמִ֑ים"}
        with unittest.mock.patch.object(link_books, "_bp_portion_text",
                                        lambda n: link_books.bare_portion_words(texts.get(n, ""))):
            found = link_books.portion_ibid_ref(rr, portion_ref, word, lemma)
        return None if found is None else found.normal()

    def setUp(self):
        import unittest.mock  # noqa: F401
        from test_recovery_evidence import Verse, BOOKS
        self.Verse = Verse
        self.addCleanup(BOOKS.pop, "Numbers", None)
        BOOKS.setdefault("Numbers", "")

    def test_explicit_chapter_inside_the_portion(self):
        Verse = self.Verse
        behaalotecha = portion("Numbers", [8, 1], [12, 16], "Numbers 8:1-12:16")
        parts = [("IBID", "שם"), ("NUMBERED", "ח"), ("NUMBERED", "ב")]
        self.assertEqual(self.ibid("שם ח ב", parts, [Verse("Numbers 8:2")], behaalotecha, "בהעלותך"), "Numbers 8:2")
        # Outside the portion's range: no continuation.
        self.assertIsNone(self.ibid("שם ו ב", [("IBID", "שם"), ("NUMBERED", "ו"), ("NUMBERED", "ב")],
                                    [Verse("Numbers 6:2")], behaalotecha, "בהעלותך"))
        # "וירא בלק - ... (שם כב ב)": a lemma of several words must be in the verse.
        vayera = portion("Genesis", [18, 1], [22, 24], "Genesis 18:1-22:24")
        self.assertIsNone(self.ibid("שם כב ב", [("IBID", "שם"), ("NUMBERED", "כב"), ("NUMBERED", "ב")],
                                    [Verse("Genesis 22:2")], vayera, "וירא", ("בלק",)))

    def test_same_chapter_needs_the_lemma_and_a_bare_ibid_is_no_address(self):
        Verse = self.Verse
        vayigash = portion("Genesis", [44, 18], [47, 27], "Genesis 44:18-47:27")
        parts = [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יח")]
        self.assertEqual(self.ibid("שם שם יח", parts, [Verse("Genesis 44:18")], vayigash, "ויגש"), "Genesis 44:18")
        vayera = portion("Genesis", [18, 1], [22, 24], "Genesis 18:1-22:24")
        self.assertIsNone(self.ibid("שם שם לא", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "לא")],
                                    [Verse("Genesis 18:31")], vayera, "וירא", ("ה", "כי", "שנואה", "לאה")))
        miketz = portion("Genesis", [41, 1], [44, 17], "Genesis 41:1-44:17")
        # A bare "(שם)" prints no address: the verse is only the resolver's guess from the
        # portion's first line, so nothing is linked.
        self.assertIsNone(self.ibid("שם", [("IBID", "שם")], [Verse("Genesis 41:1")], miketz, "מקץ"))

    def test_named_citation_is_not_an_ibid(self):
        Verse = self.Verse
        vayigash = portion("Genesis", [44, 18], [47, 27], "Genesis 44:18-47:27")
        self.assertIsNone(self.ibid("בראשית מד יח", [("NAMED", "בראשית"), ("NUMBERED", "מד"), ("NUMBERED", "יח")],
                                    [Verse("Genesis 44:18")], vayigash, "ויגש"))


class PortionIbidBatchTest(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        from test_recovery_evidence import QuoteFixtures, VERSES, BOOKS
        fixtures = QuoteFixtures()
        fixtures.addCleanup = self.addCleanup
        fixtures.setUp()
        mock.patch.dict(VERSES, {"Numbers 6:2": "דבר אל בני ישראל איש או אשה כי יפלא לנדר נדר נזיר",
                                 "Numbers 8:2": "דבר אל אהרן ואמרת אליו בהעלתך את הנרות"}).start()
        mock.patch.dict(BOOKS, {"Numbers": "דבר אל בני ישראל בהעלתך את הנרות"}).start()

    def run_lines(self, lines, docs, texts=None):
        from unittest import mock
        from test_recovery_evidence import Verse
        linker = types.SimpleNamespace(bulk_link=lambda *_a, **_k: docs)
        with mock.patch.object(link_books, "clause_names_elsewhere", return_value=False), \
                mock.patch.object(link_books, "_bp_portion_text", lambda normal: (texts or {}).get(normal, "")):
            records, _ = link_books.process_batch(
                linker, link_books.BookKey("Sefaria", "ספר"), [(i, line, None) for i, line in enumerate(lines)],
                lambda _: None, context_ref_factory=Verse, heading_lines=link_books.heading_line_indices(
                    [(i, line, None) for i, line in enumerate(lines)]))
        return [(r.line_index, r.target_ref) for r in records]

    @staticmethod
    def portion(title, first, last, normal):
        from test_recovery_evidence import Verse

        class Portion(Verse):
            def __init__(self):
                super().__init__(f"{title} {first[0]}:{first[1]}")
                self.sections, self.toSections, self._normal = list(first), list(last), normal

            def is_range(self):
                return True
        return Portion()

    def test_explicit_ibid_continues_the_dropped_portion_book(self):
        # Aspaklaria נ-ת 41843-41845: an unlinked "(שם שם ה וו)" broke the chain; "בהעלותך" was no citation.
        from test_recovery_evidence import Verse, citation
        lines = ["כי יפליא נדר (במדבר ו ב)", "ואמר קדוש יהיה (שם שם ה וו)", "בהעלותך - וזה שאמר בעשותך מצותי (שם ח ב)"]
        docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "במדבר ו ב", [
                    ("NAMED", "במדבר"), ("NUMBERED", "ו"), ("NUMBERED", "ב")], refs=[Verse("Numbers 6:2")])]),
                types.SimpleNamespace(resolved_refs=[citation(lines[1], "שם שם ה וו", [
                    ("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "ה וו")], failed=True)]),
                types.SimpleNamespace(resolved_refs=[
                    citation(lines[2], "בהעלותך", [("NAMED", "בהעלותך")],
                             refs=[self.portion("Numbers", (8, 1), (12, 16), "Numbers 8:1-12:16")]),
                    citation(lines[2], "שם ח ב", [("IBID", "שם"), ("NUMBERED", "ח"), ("NUMBERED", "ב")],
                             refs=[Verse("Numbers 8:2")])])]
        self.assertEqual(self.run_lines(lines, docs), [(0, "Numbers 6:2"), (2, "Numbers 8:2")])

    def test_ibid_never_reaches_back_across_a_heading(self):
        from test_recovery_evidence import Verse, citation
        lines = ["וירא ישראל את בני יוסף (בראשית מח ח)", "<h4>ילקוט ראובני</h4>", "דבר אחר בזה (ויחי)",
                 "ועוד דבר אחר (שם)"]
        docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "בראשית מח ח", [
                    ("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")], refs=[Verse("Genesis 48:8")])]),
                types.SimpleNamespace(resolved_refs=[]),
                types.SimpleNamespace(resolved_refs=[citation(lines[2], "ויחי", [("NAMED", "ויחי")], refs=[
                    self.portion("Genesis", (47, 28), (50, 26), "Genesis 47:28-50:26")])]),
                types.SimpleNamespace(resolved_refs=[citation(lines[3], "שם", [("IBID", "שם")],
                                                              refs=[Verse("Genesis 48:8")])])]
        self.assertEqual(self.run_lines(lines, docs), [(0, "Genesis 48:8")])
        # Without the heading the restored history still links it.
        lines[1] = "ועוד דברים"
        self.assertEqual(self.run_lines(lines, docs), [(0, "Genesis 48:8"), (3, "Genesis 48:8")])

    def test_the_lines_own_lemma_proves_the_verse_a_shem_prints(self):
        # Aspaklaria א-מ 101951-101960: "<h4>מלבי"ם</h4> / וירא ה' כי שנואה לאה - ... (שם כט לא)".
        # No work is known below the heading, and Genesis 29:31 is outside Vayera, yet the
        # line explains that very verse.
        from test_recovery_evidence import Verse, VERSES, citation
        texts = {n: link_books.bare_portion_words(v) for n, v in VERSES.items()}
        # 84626: "(שם לג יח)" may be Genesis or Exodus; "יעקב שלם" chooses.
        for lemma, linked, others in (("וירא יוסף כי ישית", True, ()), ("וירא יוסף כי ישית", True, ("Leviticus 11:4",)),
                                      ("וירא ה' כי שנואה", False, ()), ("וירא", False, ())):
            lines = ["כתיב ויקח יוסף (בראשית מח יג)", "<h4>מלבי\"ם</h4>",
                     lemma + " - ועוד בזה (שם מח יז)"]
            docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "בראשית מח יג", [
                        ("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "יג")], refs=[Verse("Genesis 48:13")])]),
                    types.SimpleNamespace(resolved_refs=[]),
                    types.SimpleNamespace(resolved_refs=[
                        citation(lines[2], "וירא", [("NAMED", "וירא")], refs=[
                            self.portion("Genesis", (18, 1), (22, 24), "Genesis 18:1-22:24")]),
                        citation(lines[2], "שם מח יז", [("IBID", "שם"), ("NUMBERED", "מח"), ("NUMBERED", "יז")],
                                 refs=[Verse(n) for n in ("Genesis 48:17", *others)])])]
            with self.subTest(lemma=lemma, others=others):
                self.assertEqual(self.run_lines(lines, docs, texts),
                                 [(0, "Genesis 48:13")] + ([(2, "Genesis 48:17")] if linked else []))

    def test_same_chapter_ibid_after_a_lemma_must_reach_its_verse(self):
        # Aspaklaria 52114: "וירא ה' - ... (שם שם ה)" after a misprinted "(בראשית יא ד)".
        from unittest import mock
        from test_recovery_evidence import Verse, VERSES, citation
        for lemma, expected in (("ויקח יוסף את שניהם", [(0, "Genesis 48:8"), (1, "Genesis 48:13")]),
                                ("וירא ה' כי שנואה", [(0, "Genesis 48:8")])):
            lines = ["וירא ישראל את בני יוסף (בראשית מח ח)", lemma + " - ועוד בזה (שם שם יג)"]
            ibid = citation(lines[1], "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                            refs=[Verse("Genesis 48:13"), Verse("Genesis 1:5")])
            docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "בראשית מח ח", [
                        ("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")], refs=[Verse("Genesis 48:8")])]),
                    types.SimpleNamespace(resolved_refs=[
                        citation(lines[1], lemma.split()[0], [("NAMED", lemma.split()[0])], refs=[
                            self.portion("Genesis", (47, 28), (50, 26), "Genesis 47:28-50:26")]), ibid])]
            linker = types.SimpleNamespace(bulk_link=lambda *_a, docs=docs, **_k: docs)
            with mock.patch.object(link_books, "clause_names_elsewhere", return_value=False), \
                    mock.patch.object(link_books, "_bp_portion_text",
                                      lambda n: link_books.bare_portion_words(VERSES.get(n, ""))):
                records, _ = link_books.process_batch(
                    linker, link_books.BookKey("Sefaria", "ספר"), [(i, line, None) for i, line in enumerate(lines)],
                    lambda _: None, context_ref_factory=Verse)
            with self.subTest(lemma=lemma):
                self.assertEqual([(r.line_index, r.target_ref) for r in records], expected)

    def test_a_named_citation_after_a_lemma_is_not_its_ibid(self):
        # ילקוט מעם לועז - שמות 99, נתיבות המשפט קעו נה: a line-opening lemma ("וירא ה' כי
        # סר", "נשא ונתן") dropped lines before does not make "בפרשת לך לך", "ברא' מו",
        # "(סמ"ע)" or a printed "(ג, ז)" an ibid that must reach the lemma's verse.
        from unittest import mock
        from test_recovery_evidence import Verse, VERSES, citation
        for span, parts in (("בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")]),
                            ("מח ח", [("NUMBERED", "מח"), ("NUMBERED", "ח")])):
            lines = ["וירא ה' כי שנואה - ועוד בזה", f"ועוד כמו שראינו ({span})", "ועוד בזה (שם שם יג)"]
            docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "וירא", [("NAMED", "וירא")], refs=[
                        self.portion("Genesis", (18, 1), (22, 24), "Genesis 18:1-22:24")])]),
                    types.SimpleNamespace(resolved_refs=[citation(lines[1], span, parts, refs=[Verse("Genesis 48:8")])]),
                    types.SimpleNamespace(resolved_refs=[citation(lines[2], "שם שם יג", [
                        ("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")], refs=[Verse("Genesis 48:13")])])]
            linker = types.SimpleNamespace(bulk_link=lambda *_a, docs=docs, **_k: docs)
            with mock.patch.object(link_books, "clause_names_elsewhere", return_value=False), \
                    mock.patch.object(link_books, "_bp_portion_text",
                                      lambda n: link_books.bare_portion_words(VERSES.get(n, ""))):
                records, _ = link_books.process_batch(
                    linker, link_books.BookKey("Sefaria", "ספר"), [(i, line, None) for i, line in enumerate(lines)],
                    lambda _: None, context_ref_factory=Verse)
            with self.subTest(span=span):
                self.assertEqual([(r.line_index, r.target_ref) for r in records],
                                 [(1, "Genesis 48:8"), (2, "Genesis 48:13")])

    def test_an_ibid_continues_the_printed_work_not_the_dropped_portions_book(self):
        # Aspaklaria, Tanchuma Buber: "(במדבר ו ב) ... ויחי - ... (שם מח ח)". Only the word that is
        # no citation gave Sefaria the book of Genesis; the "שם" is the printed one's.
        # With nothing printed before it, no work is known for it at all.
        from unittest import mock
        from test_recovery_evidence import Verse, VERSES, citation
        numbers = ("במדבר ו ב", [("NAMED", "במדבר"), ("NUMBERED", "ו"), ("NUMBERED", "ב")], "Numbers 6:2")
        genesis = ("בראשית מח יג", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "יג")], "Genesis 48:13")
        full = ("שם מח ח", [("IBID", "שם"), ("NUMBERED", "מח"), ("NUMBERED", "ח")], "Genesis 48:8")
        bare = ("שם", [("IBID", "שם")], "Genesis 47:28")
        opening = ("שם מז כח", [("IBID", "שם"), ("NUMBERED", "מז"), ("NUMBERED", "כח")], "Genesis 47:28")
        for printed, ibid, linked in ((numbers, full, False), (genesis, full, True), (None, full, False),
                                      (numbers, bare, False), (numbers, opening, False),
                                      # ... unless the verse itself opens with the lemma.
                                      (None, opening, True)):
            lines = [f"ועוד דבר בזה ({printed[0]})" if printed else "ועוד דבר בזה", f"ויחי - עוד בענין זה ({ibid[0]})"]
            first = [citation(lines[0], printed[0], printed[1], refs=[Verse(printed[2])])] if printed else []
            docs = [types.SimpleNamespace(resolved_refs=first), types.SimpleNamespace(resolved_refs=[
                citation(lines[1], "ויחי", [("NAMED", "ויחי")], refs=[
                    self.portion("Genesis", (47, 28), (50, 26), "Genesis 47:28-50:26")]),
                citation(lines[1], ibid[0], ibid[1], refs=[Verse(ibid[2])])])]
            expected = ([(0, printed[2])] if printed else []) + ([(1, ibid[2])] if linked else [])
            resolver = types.SimpleNamespace(_ibid_history=types.SimpleNamespace(last_refs=[]),
                                             reset_ibid_history=lambda: None)
            linker = types.SimpleNamespace(_ref_resolver=resolver, bulk_link=lambda texts, docs=docs, lines=lines, **_k: [
                docs[lines.index(text)] for text in texts])
            with mock.patch.dict(VERSES, {"Genesis 47:28": "ויחי יעקב בארץ מצרים שבע עשרה שנה"}), \
                    mock.patch.object(link_books, "clause_names_elsewhere", return_value=False), \
                    mock.patch.object(link_books, "_bp_portion_text",
                                      lambda n: link_books.bare_portion_words(VERSES.get(n, ""))):
                for cut in (0, 1):  # in one batch, and with the history carried between two
                    context, found = link_books.IbidContext(), []
                    rows = [(i, line, None) for i, line in enumerate(lines)]
                    for batch in ([rows[:1], rows[1:]] if cut else [rows]):
                        found += link_books.process_batch(
                            linker, link_books.BookKey("Sefaria", "ספר"), batch, lambda _: None,
                            context_ref_factory=Verse, ibid_context=context)[0]
                    with self.subTest(printed=printed, ibid=ibid[0], cut=cut):
                        self.assertEqual([(r.line_index, r.target_ref) for r in found], expected)


    def test_a_bare_ibid_read_as_the_portions_first_verse_is_no_address(self):
        # Aspaklaria 58185-58186: "... (קרח)" closes an excerpt and "... (שם)" the next one. The
        # printed work is the portion's own book, yet no one printed Numbers 16:1.
        from test_recovery_evidence import Verse, citation
        lines = ["כתיב (בראשית מח יג) ועוד", "ועוד דבר אחר בזה. (ויחי)", "ועוד ענין אחר לגמרי. (שם)"]
        for reading, linked in (("Genesis 47:28", False), ("Genesis 48:13", True)):
            docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "בראשית מח יג", [
                        ("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "יג")], refs=[Verse("Genesis 48:13")])]),
                    types.SimpleNamespace(resolved_refs=[citation(lines[1], "ויחי", [("NAMED", "ויחי")], refs=[
                        self.portion("Genesis", (47, 28), (50, 26), "Genesis 47:28-50:26")])]),
                    types.SimpleNamespace(resolved_refs=[citation(lines[2], "שם", [("IBID", "שם")],
                                                                  refs=[Verse(reading)])])]
            from test_recovery_evidence import VERSES
            from unittest import mock
            with self.subTest(reading=reading), mock.patch.dict(VERSES, {"Genesis 47:28": "ויחי יעקב בארץ מצרים"}):
                self.assertEqual(self.run_lines(lines, docs),
                                 [(0, "Genesis 48:13")] + ([(2, reading)] if linked else []))

    def test_a_lemma_of_another_book_does_not_judge_the_printed_work(self):
        # Aspaklaria נ-ת 10662: "(שמואל ב יב א) ... וישלח ביד נתן הנביא ... (שם שם כה)".
        from test_recovery_evidence import Verse, citation
        for word, book, first, last, normal, linked in (
                ("ויחי", "Leviticus", (14, 1), (15, 33), "Leviticus 14:1-15:33", True),
                ("ויחי", "Genesis", (47, 28), (50, 26), "Genesis 47:28-50:26", False)):
            lines = ["כתיב (בראשית מח ח) ועוד", f"{word} ביד נתן הנביא - ועוד בזה (שם שם יג)"]
            docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "בראשית מח ח", [
                        ("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")], refs=[Verse("Genesis 48:8")])]),
                    types.SimpleNamespace(resolved_refs=[
                        citation(lines[1], word, [("NAMED", word)], refs=[self.portion(book, first, last, normal)]),
                        citation(lines[1], "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                                 refs=[Verse("Genesis 48:13")])])]
            with self.subTest(book=book):
                self.assertEqual(self.run_lines(lines, docs),
                                 [(0, "Genesis 48:8")] + ([(1, "Genesis 48:13")] if linked else []))

    def test_what_was_printed_above_a_heading_is_another_sources(self):
        # Aspaklaria 3005: under "<h4>בעל הטורים</h4>", "וירא - נמולו אתו ... (שם יח א)" is
        # Genesis 18:1 (the verse holds "וירא"), whatever the author above cited last.
        from unittest import mock
        from test_recovery_evidence import Verse, VERSES, citation
        for heading, address, expected in (
                ("<h4>בעל הטורים</h4>", ("מז", "כח", "Genesis 47:28"), [(0, "Numbers 6:2"), (2, "Genesis 47:28")]),
                ("<h4>בעל הטורים</h4>", ("מח", "ח", "Genesis 48:8"), [(0, "Numbers 6:2")]),
                ("ועוד דברים", ("מז", "כח", "Genesis 47:28"), [(0, "Numbers 6:2")])):
            chapter, verse, target = address
            lines = ["ועוד דבר בזה (במדבר ו ב)", heading, f"ויחי - עוד בענין זה (שם {chapter} {verse})"]
            docs = [types.SimpleNamespace(resolved_refs=[citation(lines[0], "במדבר ו ב", [
                        ("NAMED", "במדבר"), ("NUMBERED", "ו"), ("NUMBERED", "ב")], refs=[Verse("Numbers 6:2")])]),
                    types.SimpleNamespace(resolved_refs=[]),
                    types.SimpleNamespace(resolved_refs=[
                        citation(lines[2], "ויחי", [("NAMED", "ויחי")], refs=[
                            self.portion("Genesis", (47, 28), (50, 26), "Genesis 47:28-50:26")]),
                        citation(lines[2], f"שם {chapter} {verse}", [
                            ("IBID", "שם"), ("NUMBERED", chapter), ("NUMBERED", verse)], refs=[Verse(target)])])]
            linker = types.SimpleNamespace(bulk_link=lambda *_a, docs=docs, **_k: docs)
            with mock.patch.dict(VERSES, {"Genesis 47:28": "ויחי יעקב בארץ מצרים שבע עשרה שנה"}), \
                    mock.patch.object(link_books, "clause_names_elsewhere", return_value=False), \
                    mock.patch.object(link_books, "_bp_portion_text",
                                      lambda n: link_books.bare_portion_words(VERSES.get(n, ""))):
                records, _ = link_books.process_batch(
                    linker, link_books.BookKey("Sefaria", "ספר"), [(i, line, None) for i, line in enumerate(lines)],
                    lambda _: None, context_ref_factory=Verse)
            with self.subTest(heading=heading, address=address):
                self.assertEqual([(r.line_index, r.target_ref) for r in records], expected)


class RestoredHistoryStopsAtUnplacedAddressTest(unittest.TestCase):
    def test_unplaced_daf_after_a_restore_ends_the_chain(self):
        # ספר התשב"ץ 972: "(כ"ב ע"ב) ... (תניא) [תנן] התם (ק"ד ע"ב) ... (שם ק"ה ע"ב)": the NER
        # tags no citation in "(ק"ד ע"ב)"; Sefaria reads the "שם" from its own history.
        from unittest import mock
        from test_recovery_evidence import QuoteFixtures, Verse, citation
        fixtures = QuoteFixtures()
        fixtures.addCleanup = self.addCleanup
        fixtures.setUp()

        def run(gap):
            text = "וירא ישראל את בני יוסף (בראשית מח ח) ואמר (לך) [לי] " + gap + " ועוד בזה (שם שם יג)"
            first = citation(text, "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                             refs=[Verse("Genesis 48:8")])
            word = citation(text, "לך", [("NAMED", "לך")], refs=[Verse("Genesis 48:12")])
            ibid = citation(text, "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                            refs=[Verse("Genesis 48:13")])
            linker = types.SimpleNamespace(bulk_link=lambda *_a, **_k: [
                types.SimpleNamespace(resolved_refs=[first, word, ibid])])
            with mock.patch.object(link_books, "clause_names_elsewhere", return_value=False):
                records, _ = link_books.process_batch(
                    linker, link_books.BookKey("Sefaria", "ספר"), [(0, text, None)], lambda _: None,
                    context_ref_factory=Verse)
            return [r.target_ref for r in records]

        self.assertEqual(run("והתם אמרו"), ["Genesis 48:8", "Genesis 48:13"])
        self.assertEqual(run('דתנן התם (ק"ד ע"ב) חלצה'), ["Genesis 48:8"])
        self.assertEqual(run("וכן שם (קט\"ו:) ועוד"), ["Genesis 48:8"])
