"""A citation the resolver reads both as a Bavli daf and as its tractate's Mishnah.

"(ברכות ו, ב)" is Berakhot 6b and Mishnah Berakhot 6:2 alike; the drop policy
loses it. quoted_bavli_reading picks the daf only when the words quoted at the
citation prove it and the Mishnah holds none of them. Everything else stays
ambiguous and is dropped, as before.
"""
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS

BERAKHOT_6B = [
    ("Berakhot 6b:30", "וְאָמַר רַבִּי חֶלְבּוֹ אָמַר רַב הוּנָא: כׇּל הַקּוֹבֵעַ מָקוֹם לִתְפִלָּתוֹ, "
                       "אֱלֹהֵי אַבְרָהָם בְּעֶזְרוֹ."),
    ("Berakhot 6b:36", "וְאָמַר רַבִּי חֶלְבּוֹ אָמַר רַב הוּנָא: כׇּל אָדָם שֶׁיֵּשׁ בּוֹ יִרְאַת שָׁמַיִם "
                       "דְּבָרָיו נִשְׁמָעִין, שֶׁנֶּאֱמַר: סוֹף דָּבָר הַכֹּל נִשְׁמָע אֶת הָאֱלֹהִים יְרָא."),
]
MISHNAH_BERAKHOT_6_2 = [
    ("Mishnah Berakhot 6:2", "בֵּרַךְ עַל פֵּרוֹת הָאִילָן בּוֹרֵא פְרִי הָאֲדָמָה, יָצָא. וְעַל פֵּרוֹת הָאָרֶץ "
                             "בּוֹרֵא פְרִי הָעֵץ, לֹא יָצָא. וְעַל כֻּלָּם, אִם אָמַר שֶׁהַכֹּל נִהְיָה "
                             "בִּדְבָרוֹ, יָצָא."),
]
BERAKHOT_9B = [
    ("Berakhot 9b:5", "וַיְנַצְּלוּ אֶת מִצְרַיִם, אָמַר רַבִּי אַמֵּי: מְלַמֵּד שֶׁעֲשָׂאוּהָ כִּמְצוּדָה "
                      "שֶׁאֵין בָּהּ דָּגָן, וְרֵישׁ לָקִישׁ אָמַר: עֲשָׂאוּהָ כִּמְצוּלָה שֶׁאֵין בָּהּ דָּגִים."),
]
MISHNAH_BERAKHOT_9_2 = [
    ("Mishnah Berakhot 9:2", "עַל הַזִּקִּין וְעַל הַזְּוָעוֹת וְעַל הַבְּרָקִים וְעַל הָרְעָמִים וְעַל הָרוּחוֹת, "
                             "אוֹמֵר בָּרוּךְ שֶׁכֹּחוֹ וּגְבוּרָתוֹ מָלֵא עוֹלָם."),
]
TEXTS = {"Berakhot 6b": BERAKHOT_6B, "Mishnah Berakhot 6:2": MISHNAH_BERAKHOT_6_2,
         "Berakhot 6": BERAKHOT_6B, "Mishnah Berakhot 6": MISHNAH_BERAKHOT_6_2,
         "Mishnah Berakhot 9": MISHNAH_BERAKHOT_9_2,
         "Berakhot 9b": BERAKHOT_9B, "Mishnah Berakhot 9:2": MISHNAH_BERAKHOT_9_2}


class Amud:
    """A Bavli amud ("Berakhot 6b") of a tractate."""

    def __init__(self, normal):
        self.value = normal
        title, address = normal.rsplit(" ", 1)
        number = 2 * int(address[:-1]) - (address[-1] == "a")
        self.index = NS(title=title, categories=["Talmud", "Bavli", "Seder Zeraim"],
                        dependence=None, base_text_titles=[])
        self.sections, self.toSections = [number], [number]

    def normal(self):
        return self.value

    def is_range(self):
        return False

    def is_talmud(self):
        return True

    def is_empty(self):
        return False

    def contains(self, other):
        return other.normal().startswith(self.value + ":")


class WholeDaf(Amud):
    """A whole Bavli daf ("Berakhot 6"), both amudim."""

    def __init__(self, normal):
        super().__init__(normal + "a")
        self.value = normal
        self.toSections = [self.sections[0] + 1]


class Mishnah:
    def __init__(self, normal, title="Mishnah Berakhot", categories=("Mishnah", "Seder Zeraim")):
        self.value = normal
        self.index = NS(title=title, categories=list(categories), dependence=None, base_text_titles=[])
        self.sections = [int(n) for n in normal.rsplit(" ", 1)[1].split(":")]
        self.toSections = self.sections

    def normal(self):
        return self.value

    def is_range(self):
        return False


def target(segments):
    return lb._QuoteTarget([(normal, lb.hebrew_quote_words(text)) for normal, text in segments])


ADDRESS = [("NAMED", "ברכות"), ("NUMBERED", "ו"), ("NUMBERED", "ב")]


class QuotedBavliReadingTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, "_qe_target", side_effect=lambda ref: target(TEXTS[ref.normal()])).start()
        mock.patch.object(lb, "_tanakh_quote_occurrences", side_effect=lambda quote: ()).start()

    def read(self, text, anchor="ברכות ו, ב", parts=ADDRESS, refs=None, source=None, title="פלא יועץ"):
        refs = refs if refs is not None else [Mishnah("Mishnah Berakhot 6:2"), Amud("Berakhot 6b")]
        rr = citation(text, anchor, parts, refs)
        found = lb.quoted_bavli_reading(rr, text, [rr.raw_entity.span.range[0]], source, title)
        return None if found is None else found.normal()

    def test_the_quotation_after_the_citation_proves_the_daf(self):
        text = "ה' שהרי אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין. ואמרו"
        self.assertEqual(self.read(text), "Berakhot 6b")

    def test_the_quotation_before_the_citation_proves_the_daf(self):
        text = "כמאמרם ז\"ל, עשאוה כמצולה שאין בה דגים (ברכות ט ב) ודין הנו\"ן לינקד בחירק"
        refs = [Mishnah("Mishnah Berakhot 9:2"), Amud("Berakhot 9b")]
        parts = [("NAMED", "ברכות"), ("NUMBERED", "ט"), ("NUMBERED", "ב")]
        self.assertEqual(self.read(text, "ברכות ט ב", parts, refs), "Berakhot 9b")

    def test_a_quotation_far_before_the_citation_is_the_story_not_the_source(self):
        text = ("עשאוה כמצולה שאין בה דגים, ועל זה האריכו המפרשים הרבה מאד בכמה מקומות ובכמה דרכים "
                "שונים בדבריהם (ברכות ט ב)")
        refs = [Mishnah("Mishnah Berakhot 9:2"), Amud("Berakhot 9b")]
        parts = [("NAMED", "ברכות"), ("NUMBERED", "ט"), ("NUMBERED", "ב")]
        self.assertIsNone(self.read(text, "ברכות ט ב", parts, refs))

    def test_no_quotation_no_choice(self):
        self.assertIsNone(self.read("ועיין עוד (ברכות ו, ב) ודו\"ק היטב."))

    def test_the_mishnah_holding_the_words_keeps_it_ambiguous(self):
        text = "וכן שנינו (ברכות ו, ב) ברך על פירות האילן בורא פרי האדמה יצא"
        self.assertIsNone(self.read(text))
        # Even when the daf also proves part of the sentence.
        text = "אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים ברך על פירות האילן יצא"
        self.assertIsNone(self.read(text))

    def test_two_mishnah_words_late_in_a_long_quotation_are_noise(self):
        # The quotation opens on the daf; "פרי האדמה" later in the sentence is not the Mishnah's.
        text = ("אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים דבריו נשמעין ואף מי שאוכל מעט "
                "ממה שגדל בשדה ומברך פרי האדמה בכוונה")
        self.assertEqual(self.read(text), "Berakhot 6b")
        # A run as strong as a proof anywhere in the quotation keeps it ambiguous.
        text = ("אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים דבריו נשמעין ואף מי שאוכל מעט "
                "וברך על פירות האילן בורא פרי האדמה יצא")
        self.assertIsNone(self.read(text))

    def test_an_amud_mark_on_a_lone_numeral_inside_its_bracket(self):
        refs = [Mishnah("Mishnah Berakhot 6"), WholeDaf("Berakhot 6")]
        parts = [("NAMED", "ברכות"), ("NUMBERED", "ו'")]
        for text in ("ונודע אומרם (ברכות ו'.) דבר אחר לגמרי", "כדאמרינן [ברכות ו':] ועוד",
                     "כדתניא [ברכות ו'. שבת יב:] ועוד"):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, "ברכות ו'", parts, refs), "Berakhot 6")
        for text in ("ונודע אומרם (ברכות ו'). דבר אחר",  # a period after the bracket ends a sentence
                     "ונודע אומרם ברכות ו'. דבר אחר",  # no bracket
                     "ונודע אומרם (ברכות ו' .) דבר אחר",  # not attached to the numeral
                     "ובמשנה (ברכות ו'.) דבר אחר"):  # the clause names the Mishnah
            with self.subTest(text=text):
                self.assertIsNone(self.read(text, "ברכות ו'", parts, refs))
        # Words quoted after it that the daf does not hold: a misprinted address.
        text = "ואמרו (ברכות ו'.) המקדים תפלתו לתפלת חבירו נענש בגלגול"
        self.assertIsNone(self.read(text, "ברכות ו'", parts, [Mishnah("Mishnah Berakhot 9"), WholeDaf("Berakhot 6")]))
        # ... even when none of them is a long word ("צדיק נכוה מחופתו של חברו").
        text = "ואמרו (ברכות ו'.) אין לך צדיק וצדיק שאינו נכוה מחופתו של חברו"
        self.assertIsNone(self.read(text, "ברכות ו'", parts, [Mishnah("Mishnah Berakhot 9"), WholeDaf("Berakhot 6")]))
        text = "ואמרו (ברכות ו'.) כל אדם שיש בו יראת שמים דבריו נשמעין"
        self.assertEqual(self.read(text, "ברכות ו'", parts, refs), "Berakhot 6")
        # An amud letter after the numeral is a mishnah number as well: no mark evidence.
        text = "ונודע אומרם (ברכות ו, ב.) דבר אחר לגמרי"
        self.assertIsNone(self.read(text))

    def test_a_clause_naming_the_mishnah_or_another_work(self):
        for lead in ("ובמשנה", "ובמתני'", "ובירושלמי", "ובתוספתא", "וברע\"ב", "ובפיה\"מ"):
            with self.subTest(lead=lead):
                text = f"{lead} (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."
                self.assertIsNone(self.read(text))

    def test_a_writer_who_owns_the_address(self):
        # A writer named after the address ("(ברכות ו, ב) פרש\"י ...") or a "פירוש" owning it.
        for text in ("אמרו (ברכות ו, ב) פרש\"י כל אדם שיש בו יראת שמים, דבריו נשמעין.",
                     "וזהו פירוש (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."):
            with self.subTest(text=text):
                self.assertIsNone(self.read(text))
        # A commentary named before it ("ופי' התוס' ... (כתובות ג')"): its place, not the Gemara's.
        text = "ופי' התוס' (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."
        with mock.patch.object(lb, "citation_prefix_commentary", return_value=None):
            self.assertEqual(self.read(text), "Berakhot 6b")  # no such commentary: the Gemara
        with mock.patch.object(lb, "citation_prefix_commentary", return_value=object()):
            self.assertIsNone(self.read(text))

    def test_a_mishnah_commentary_numbers_mishnayot(self):
        text = "ה' שהרי אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."
        source = NS(index=NS(categories=["Mishnah", "Acharonim on Mishnah", "Tiferet Yisrael"]))
        self.assertIsNone(self.read(text, source=source))
        self.assertIsNone(self.read(text, title="תפארת ישראל על משנה ברכות"))
        self.assertIsNone(self.read(text, title="פני משה על ירושלמי ברכות"))
        self.assertIsNone(self.read(text, title="משניות עם פירוש קהתי"))
        # A halakhic work named for a "משנה" is not a Mishnah commentary.
        self.assertEqual(self.read(text, title="שו״ת משנה הלכות חלק יז"), "Berakhot 6b")
        yerushalmi = NS(index=NS(categories=["Talmud", "Yerushalmi", "Commentary"]))
        self.assertIsNone(self.read(text, source=yerushalmi))

    def test_only_a_daf_against_its_own_mishnah(self):
        text = "ה' שהרי אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."
        # A third reading.
        third = [Mishnah("Mishnah Berakhot 6:2"), Amud("Berakhot 6b"), Amud("Berakhot 6a")]
        self.assertIsNone(self.read(text, refs=third))
        yerushalmi = Mishnah("Jerusalem Talmud Berakhot 6:2", title="Jerusalem Talmud Berakhot",
                             categories=("Talmud", "Yerushalmi", "Seder Zeraim"))
        self.assertIsNone(self.read(text, refs=[Mishnah("Mishnah Berakhot 6:2"), Amud("Berakhot 6b"), yerushalmi]))
        # Another tractate's Mishnah.
        other = [Mishnah("Mishnah Peah 6:2", title="Mishnah Peah"), Amud("Berakhot 6b")]
        self.assertIsNone(self.read(text, refs=other))
        # The Bavli reading is a chapter's range of dapim, not one daf.
        chapter_range = Amud("Berakhot 6b")
        chapter_range.value, chapter_range.sections, chapter_range.toSections = "Berakhot 6b:1-10b:5", [12], [20]
        chapter_range.is_range = lambda: True
        self.assertIsNone(self.read(text, refs=[Mishnah("Mishnah Berakhot 6:2"), chapter_range]))
        # A chapter-shaped address.
        parts = [("NAMED", "ברכות"), ("NUMBERED", "פ' ו'")]
        chapter = "ה' שהרי אמרו (ברכות פ' ו') כל אדם שיש בו יראת שמים, דבריו נשמעין."
        self.assertIsNone(self.read(chapter, "ברכות פ' ו'", parts))
        # "שם" and relative addresses are history, not a printed tractate.
        parts = [("IBID", "שם"), ("NUMBERED", "ו"), ("NUMBERED", "ב")]
        ibid = "ה' שהרי אמרו (שם ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."
        self.assertIsNone(self.read(ibid, "שם ו, ב", parts))

    def test_a_reading_from_context_is_not_chosen(self):
        text = "ה' שהרי אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."
        rr = citation(text, "ברכות ו, ב", ADDRESS, [Mishnah("Mishnah Berakhot 6:2"), Amud("Berakhot 6b")])
        rr.resolved_raw_refs[1].context_type = NS(name="CURRENT_BOOK")
        self.assertIsNone(lb.quoted_bavli_reading(rr, text, [], None, "פלא יועץ"))

    def test_perturbation_unrelated_sentences_change_nothing(self):
        core = "ה' שהרי אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."
        for text in ("והנה בענין זה כבר דברנו בשער הקודם באריכות. " + core,
                     core + " ועוד יש לומר בזה דבר אחר נאה מאד.",
                     "ועיין עוד בספר אחר מזה. " + core + " ודו\"ק."):
            with self.subTest(text=text):
                self.assertEqual(self.read(text), "Berakhot 6b")
        before = "כמאמרם ז\"ל, עשאוה כמצולה שאין בה דגים (ברכות ט ב)"
        refs = [Mishnah("Mishnah Berakhot 9:2"), Amud("Berakhot 9b")]
        parts = [("NAMED", "ברכות"), ("NUMBERED", "ט"), ("NUMBERED", "ב")]
        for text in ("ועוד דבר אחר. " + before, before + ". ודין הנו\"ן לינקד בחירק כמו שכתבנו"):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, "ברכות ט ב", parts, refs), "Berakhot 9b")

    def test_unambiguous_and_failed_citations_are_not_its_business(self):
        text = "ה' שהרי אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין."
        rr = citation(text, "ברכות ו, ב", ADDRESS, [Amud("Berakhot 6b")])
        self.assertIsNone(lb.quoted_bavli_reading(rr, text, [], None, "פלא יועץ"))
        rr = citation(text, "ברכות ו, ב", ADDRESS, [], failed=True)
        self.assertIsNone(lb.quoted_bavli_reading(rr, text, [], None, "פלא יועץ"))


if __name__ == "__main__":
    unittest.main()


class Segment:
    def __init__(self, normal):
        self.value = normal
        self.index = NS(title=normal.rsplit(" ", 1)[0], categories=["Talmud", "Bavli", "Seder Zeraim"],
                        dependence=None, base_text_titles=[])

    def normal(self):
        return self.value

    def all_segment_refs(self):
        return [self]

    def is_range(self):
        return False


def factory(normal):
    if ":" in normal and not normal.startswith("Mishnah "):
        return Segment(normal)
    if normal.startswith("Mishnah "):
        return Mishnah(normal)
    return Amud(normal)


class ProcessBatchTest(unittest.TestCase):
    """The chosen daf goes through every ordinary guard of a resolved Bavli citation."""

    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, "_qe_target", side_effect=lambda ref: target(TEXTS[ref.normal()])).start()
        mock.patch.object(lb, "_tanakh_quote_occurrences", side_effect=lambda quote: ()).start()
        mock.patch.object(lb, "target_has_text", return_value=True).start()
        mock.patch.object(lb, "exact_alias_ref", return_value=None).start()  # Tanakh abbreviations only

    def links(self, text, anchor="ברכות ו, ב", source=("Sefaria", "פלא יועץ")):
        rr = citation(text, anchor, ADDRESS, [Mishnah("Mishnah Berakhot 6:2"), Amud("Berakhot 6b")])
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[rr])])
        records = lb.process_batch(linker, lb.BookKey(*source), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=factory)[0]
        units = text.encode("utf-16-le")
        return [(units[2 * r.start:2 * r.end].decode("utf-16-le"), r.target_ref) for r in records]

    def test_the_reported_pele_yoetz_line(self):
        text = "ה' שהרי אמרו (ברכות ו, ב) כל אדם שיש בו יראת שמים, דבריו נשמעין. ואמרו"
        self.assertEqual(self.links(text), [("ברכות ו, ב", "Berakhot 6b:36")])

    def test_without_the_quotation_it_is_dropped_as_before(self):
        self.assertEqual(self.links("ועיין עוד (ברכות ו, ב) ודו\"ק היטב."), [])
