"""Brackets that hold an address in the Mishnah, the Yerushalmi or the Tosefta."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_recovery_evidence import NS, citation, lb

TEXTS = {
    "Pirkei Avot 4:17": "הוא היה אומר יפה שעה אחת בתשובה ומעשים טובים בעולם הזה מכל חיי העולם הבא",
    "Pirkei Avot 4:22": "הוא היה אומר הילודים למות והמתים להחיות והחיים לדון לידע להודיע ולהודע",
    "Mishnah Sanhedrin 4:1": "דיני ממונות מחזירין בין לזכות בין לחובה דיני נפשות מחזירין לזכות ואין מחזירין לחובה",
    "Mishnah Kelim 1:9": "בין האולם ולמזבח מקודש ממנה שאין בעלי מומין ופרועי ראש נכנסים לשם",
    "Zevachim 85b": "הנרבע והמוקצה והנעבד והאתנן והמחיר והטריפה מטמאין בגדים אבית הבליעה",
    "Mishnah Zevachim 5:2": "פרים הנשרפים ושעירים הנשרפים שחיטתן בצפון וקבול דמן בכלי שרת בצפון",
    "Jerusalem Talmud Sotah 8:3": "כיצד היו הלוחות כתובין חמשה על לוח זה וחמשה על לוח זה",
    "Tosefta Sotah 7:2": "כיצד שבועת הדיינין הנשבע בבית דין אומרים לו הוי יודע שכל העולם נזדעזע",
}
LAST = {"Mishnah": 14, "Pirkei": 26, "Jerusalem": 12, "Tosefta": 14}


class Ref:
    """A whole or one-unit address of a work in chapters, or a daf ("Zevachim 85", "85b")."""

    def __init__(self, name):
        title, address = name.rsplit(" ", 1)
        self.name = name
        self.index = NS(title=title, categories=[], dependence=None, base_text_titles=[])
        work = title.split()[0]
        if work in LAST:
            first, _, last = address.partition("-")
            self.sections = [int(n) for n in first.split(":")]
            self.toSections = self.sections[:-1] + [int(last)] if last else self.sections
            if self.sections[0] > 30 or self.sections[1:] and self.toSections[1] > LAST[work]:
                raise ValueError(name)
        else:
            daf = int(address.rstrip("ab"))
            if not 2 <= daf <= 120:
                raise ValueError(name)
            low = 2 * daf - 1
            self.sections = [low + (address[-1] == "b")]
            self.toSections = self.sections if address[-1] in "ab" else [low + 1]

    def normal(self):
        return self.name

    def is_empty(self):
        return False

    def contains(self, other):
        return other.name == self.name or other.name.startswith(self.name + ":")

    def all_segment_refs(self):
        return [self]

    def starting_ref(self):
        return self

    ending_ref = starting_ref

    def is_range(self):
        return self.sections != self.toSections


def segments(ref):
    """The unit's words; of a chapter, those of all its units."""
    return [(name, lb.hebrew_quote_words(text)) for name, text in TEXTS.items()
            if name == ref.name or name.startswith(ref.name + ":")]


def target(ref):
    held = segments(ref)
    return lb._QuoteTarget(held) if held else None


class PrintedMishnahAddressTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, "_PA_FAMILIES", (lb._pa_mishnah,)).start()
        mock.patch.object(lb, "_qe_target", side_effect=target).start()
        mock.patch.object(lb, "quote_target_segments", side_effect=segments).start()
        mock.patch.object(lb, "_tanakh_quote_occurrences", side_effect=lambda quote: ()).start()
        mock.patch.object(lb, "clause_names_a_work", return_value=False).start()

    def cites(self, text, title=""):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.printed_address_citations(
            text, (), Ref, source_title=title)]

    def named(self, text, taken=(), rejected=()):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.mishnah_named_citations(
            text, taken, Ref, rejected=rejected)]

    def check(self, cases, cites=None):
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual((cites or self.cites)(text), expected)

    def test_the_first_mishnah_and_a_commentary_that_quotes(self):
        self.check((
            ('ובזה נבא לביאור משנה ראשונה (משנה, ערלה ב, יא)', [('משנה, ערלה ב, יא', 'Mishnah Orlah 2:11')]),
            ('וכתב המשנה ראשונה (ערלה פ"ב מי"א)', []),
            ('חסדי דוד (משנה, ערלה ב, יא)', []),
            ('פירש המשנה ראשונה דהא תנן (ערלה פ"ב מי"א)', [('ערלה פ"ב מי"א', 'Mishnah Orlah 2:11')]),
        ))

    def test_chapter_and_mishnah(self):
        self.check((
            ('שעורים (ערלה פ"ב מי"א)', [('ערלה פ"ב מי"א', "Mishnah Orlah 2:11")]),
            ("שעורים [ערלה פ״ב מי״א]", [("ערלה פ״ב מי״א", "Mishnah Orlah 2:11")]),
            ("שעורים (<b>ערלה</b>  פ''ב מי''א.)", [("ערלה</b>  פ''ב מי''א", "Mishnah Orlah 2:11")]),
            ('(משנה ברכות פ"ט מ"ה)', [('משנה ברכות פ"ט מ"ה', "Mishnah Berakhot 9:5")]),
            ('(ב"ק פ"א מ"א)', [('ב"ק פ"א מ"א', "Mishnah Bava Kamma 1:1")]),
            ('(תענית פרק א משנה ב)', [('תענית פרק א משנה ב', "Mishnah Ta'anit 1:2")]),
            ('(פ"ב דבכורות מ"ג)', [('פ"ב דבכורות מ"ג', "Mishnah Bekhorot 2:3")]),
            ("(אבות א, ג)", [("אבות א, ג", "Pirkei Avot 1:3")]),
            ("(פאה ד, ב)", [("פאה ד, ב", "Mishnah Peah 4:2")]),
        ))

    def test_a_final_letter_is_its_number(self):
        self.check((
            ('תנן (כלים פ"ך מ"ד) דבר', [('כלים פ"ך מ"ד', 'Mishnah Kelim 20:4')]),
            ('תנן בכלים (פ"ך מ"ד) דבר', []),
            ('תנן (כלים שם מ"ד) דבר', []), ('תנן (כלים פרק עץ) דבר', []),
        ))

    def test_lists_and_ranges_continue_the_tractate(self):
        self.check((
            ('(כלים פ"א מ"ח ומ"ט, פ"ב מ"א)', [('כלים פ"א מ"ח', "Mishnah Kelim 1:8"), ('ומ"ט', "Mishnah Kelim 1:9"),
                                             ('פ"ב מ"א', "Mishnah Kelim 2:1")]),
            ('(אהלות פ"ב, פ"ד)', [('אהלות פ"ב', "Mishnah Oholot 2"), ('פ"ד', "Mishnah Oholot 4")]),
            ('(אהלות פ"ו, פ"א)', []),
            ('(אהלות פ"ז מ"ב ורפ"ח)', [('אהלות פ"ז מ"ב', "Mishnah Oholot 7:2"), ('ורפ"ח', "Mishnah Oholot 8")]),
            ("(אבות א ב וג)", [("אבות א ב", "Pirkei Avot 1:2"), ("וג", "Pirkei Avot 1:3")]),
            ('(אהלות פי"ח מ"ב-מ"ד)', [('אהלות פי"ח מ"ב-מ"ד', "Mishnah Oholot 18:2-4")]),
            ('(ירושלמי ברכות פ"א ה"ב, ושבת פ"ב ה"ג)', [
                ('ירושלמי ברכות פ"א ה"ב', "Jerusalem Talmud Berakhot 1:2"),
                ('ושבת פ"ב ה"ג', "Jerusalem Talmud Shabbat 2:3")]),
        ))

    def test_a_mishnah_after_a_daf_of_its_tractate(self):
        def daf(bracket, pos, prev):
            match = lb.re.compile(r'שבת סה ע"א').match(bracket.text, pos, bracket.close)
            if match:
                yield match.end(), ("bavli", "Shabbat", 65, "א"), lambda: Ref("Shabbat 65a")
        with mock.patch.object(lb, "_PA_FAMILIES", (daf, lb._pa_mishnah)):
            self.check((
                ('(שבת סה ע"א, פ"ו מ"ו)', [('שבת סה ע"א', "Shabbat 65a"), ('פ"ו מ"ו', "Mishnah Shabbat 6:6")]),
                ('(שבת סה ע"א, פ"ו)', []),
                ("(שבת סה ע\"א, ו ב)", []),
            ))

    def test_an_unknown_word_blocks_the_bracket(self):
        for text in ('(ערלה פ"ב מי"א בדה"ס)', '(ערלה דבר פ"ב מי"א)', '(ד"ה ערלה פ"ב מי"א)', '(ערלה פ"ב סימן ג)',
                     '(ערלה פ"ב סי\' ג)', '(ערלה)', '(כלים)', '(כלים ד\')', '(ידים)', '(מכות מ"א)', '(ערלה פ"ב מ"צט)'):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [])

    def test_common_words_are_no_tractates_without_a_whole_address(self):
        for text in ("(כלים אלו)", "(ידים, רגלים)", "(מדות טובות)", "(קנים ושרביטים)", "(חלה בתורה)", "(ערלה ג שנים)",
                     "כלים (א, ב) ועוד", "ידים (ב) ועוד", "מדות (י\"ג) ועוד"):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text) + self.named(text), [])

    def test_a_halakhah_is_never_the_mishnah(self):
        self.check((
            ('(סוטה פ"ח ה"ג)', []),
            ('הרמב"ם (שבת פ"ב ה"ג)', []),
            ('(סוטה פ"ח ה"ג) כיצד היו הלוחות כתובין חמשה על לוח זה', [('סוטה פ"ח ה"ג', "Jerusalem Talmud Sotah 8:3")]),
            ('(סוטה פ"ז ה"ב) כיצד שבועת הדיינין הנשבע בבית דין', [('סוטה פ"ז ה"ב', "Tosefta Sotah 7:2")]),
            ('מפני שבירושלמי [פאה פ"א ה"א]', [('פאה פ"א ה"א', "Jerusalem Talmud Peah 1:1")]),
            ('ובירושלמי [פאה פ"א ה"א]', [('פאה פ"א ה"א', "Jerusalem Talmud Peah 1:1")]),
            ('בירושלמי [מעשרות פ"ג הט"ו]', [('מעשרות פ"ג הט"ו', "Jerusalem Talmud Maasrot 3")]),  # it has fewer
            ('ובירושלמי [פאה פ"א הל"ד]', [('פאה פ"א הל"ד', "Jerusalem Talmud Peah 1:4")]),
        ))

    def test_the_rambams_code_and_his_commentary_on_the_mishnah(self):
        """"הרמב"ם (שבת ח. ד.)" is his Hilkhot Shabbat, unless his commentary is named."""
        def owned(bracket, owner, base):
            return NS(name=f"Rambam on {base.normal()}", normal=lambda: f"Rambam on {base.normal()}", sections=base.sections,
                      toSections=base.toSections, is_empty=lambda: False)
        mock.patch.object(lb, "_pa_owned_ref", side_effect=owned).start()
        mock.patch.dict(LAST, {"Mishneh": 40}).start()
        code, commentary = "Mishneh Torah, Sabbath 8:4", "Rambam on Mishnah Shabbat 8:4"
        for text, expected in (
                ('לשון הרמב"ם (שבת ח. ד.) הזומר', [code]),
                ('לשון הרמב"ם (שבת ח. לא.) הזומר', ["Mishneh Torah, Sabbath 8:31"]),  # no such mishnah, yet no pages
                ('כמה משניות, וכתב הרמב"ם (שבת ח, ד) דחייב', [code]),
                ('כתב הרמב"ם (שבת פ"ח ד) דחייב', [code]),
                ('כתב הרמב"ם במשניות (שבת ח, ד) דחייב', [commentary]),
                ('כתב הרמב"ם במשנה (שבת ח, ד) דחייב', [commentary]),
                ('כתב הרמב"ם (שבת פ"ח מ"ד) דחייב', [commentary]),
                ('כתב הרמב"ם בפיה"מ (שבת ח, ד) דחייב', [commentary]),
                ('כתב הרמב"ם בפירוש המשנה (שבת ח, ד) דחייב', [commentary]),
                ('פירש הרמב"ם (שבת ח, ד) דחייב', [commentary]),
                ('כתב הרמב"ם (אהלות ח, ד) דטמא', ["Rambam on Mishnah Oholot 8:4"]),  # no hilkhot of that name
                ('כתב הרמב"ם (שבת פ"ח) דחייב', [])):  # his code or his commentary
            with self.subTest(text=text):
                self.assertEqual([found for _, found in self.cites(text)], expected)

    def test_a_commentary_on_the_yerushalmi_cites_it_without_its_name(self):
        text, title = 'וכן הוא (סוטה פ"ח ה"ג) ע"ש', 'נועם ירושלמי על יבמות'
        self.assertEqual(self.cites(text, title), [('סוטה פ"ח ה"ג', "Jerusalem Talmud Sotah 8:3")])
        self.assertEqual(self.cites(text, 'תרגום ירושלמי'), [])
        self.assertEqual(self.cites('וכן הוא (סוטה פ"ח מ"ג) ע"ש', title), [('סוטה פ"ח מ"ג', "Mishnah Sotah 8:3")])
        for lead in ('הרמב"ם', "הלכות", 'דתניא', 'בתוספתא'):
            for _, found in self.cites(lead + ' (סוטה פ"ח ה"ג)', title):
                self.assertNotIn("Jerusalem", found)

    def test_a_tosefta_halakhah_needs_its_quotation_and_its_chapter_does_not(self):
        self.check((
            ('(תוספתא סוטה פ"ז ה"ב)', [('תוספתא סוטה פ"ז ה"ב', "Tosefta Sotah 7")]),
            ('(תוספתא סוטה פ"ז ה"ב) כיצד שבועת הדיינין הנשבע בבית דין',
             [('תוספתא סוטה פ"ז ה"ב', "Tosefta Sotah 7:2")]),
            # After "בפרק" the same words are the chapter's name, which proves no unit.
            ('(תוספתא סוטה פ"ז ה"ב) בפרק כיצד שבועת הדיינין הנשבע בבית דין',
             [('תוספתא סוטה פ"ז ה"ב', "Tosefta Sotah 7")]),
            ('תניא בתוספתא (ב"מ פ"א)', [('ב"מ פ"א', "Tosefta Bava Metzia 1")]),
            ('בתוספתא דכלים פרק כיפת (ב"ב פ"ב)', [('ב"ב פ"ב', "Tosefta Kelim Batra 2")]),
        ))
        # "תניא בתוספתא [ב"ב פ"ג]" in a commentary on Kelim is its own Batra.
        self.assertEqual(self.cites('תניא בתוספתא [ב"ב פ"ג]', title='ר"ש משאנץ על משנה כלים'), [])

    def test_vessels_in_the_sentence_are_no_tractate(self):
        """The Tosefta's Kelim has a Kamma, Metzia and Batra of its own; it must be named as a tractate."""
        for text, expected in (
                ('בשכר בהמה וכלים (תוספתא ב"מ פ"א)', "Tosefta Bava Metzia 1"), ('כולם אוכלים כדתניא בתוספתא (ב"מ פ"א)', "Tosefta Bava Metzia 1"),
                ('(כלים פ"א מ"א; תוספתא ב"מ פ"א)', "Tosefta Bava Metzia 1"), ('בתוספתא דכלים (ב"מ פ"א)', "Tosefta Kelim Metzia 1"),
                ('בתוספתא דמסכת כלים (ב"מ פ"א)', "Tosefta Kelim Metzia 1"),
                ('דבתוספתא במ\' כלים (ב"מ פ"א)', "Tosefta Kelim Metzia 1")):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text)[-1][1], expected)

    def test_a_word_that_ends_in_he_names_no_hilkhot(self):
        for lead in ("ונקראת 'אמה של משה'", "דתנן במשנה ה'", "לזכרון בהיכל ה'"):
            with self.subTest(lead=lead):
                self.assertEqual(self.cites(lead + ' [כלים פי"ז מ"ב]'), [('כלים פי"ז מ"ב', "Mishnah Kelim 17:2")])
        self.assertEqual(self.cites('במל"מ ה\' (ביכורים פ"ב ה"ט)'), [])
        self.assertEqual(self.cites("כתב בה' (ביכורים ב ג)"), [])

    def test_a_daf_is_not_a_chapter(self):
        quote = " הנרבע והמוקצה והנעבד והאתנן והמחיר מטמאין בגדים"
        self.check((
            ("(ברכות ה, א)", []),
            ("(זבחים פ\"ה ב')" + quote, []),  # daf 85b
            ("(זבחים פ\"ה ב')", []),
            ('(זבחים פ"ה מ"ב)', [('זבחים פ"ה מ"ב', "Mishnah Zevachim 5:2")]),
            ('(ב"ק ד\' מ"א)', []),  # daf 41
            ("משנה (עירובין פ' ב)", []),  # daf 80b
            ('משנה (עירובין פ"ט:)', []),  # daf 89b
            ('(ע"ז פ"ה ע"ב)', []),
            ('[במשנה יומא פ"ה:]', []),
            ('כדתנן (גיטין פ"ז) גט שכתבו עברית', []),  # daf 87b
            ('כדתנן בגיטין (פ"ז) גט שכתבו עברית', []),
            ('כדתנן (פ"ז דגיטין) גט', [('פ"ז דגיטין', "Mishnah Gittin 7")]),
            ('כדתנן (גיטין פרק ז) גט', [('גיטין פרק ז', "Mishnah Gittin 7")]),
            ('כדתנן (סנהדרין פ"ד) דיני נפשות מחזירין לזכות ואין מחזירין לחובה', [('סנהדרין פ"ד', "Mishnah Sanhedrin 4")]),
            ("(סנהדרין ד א) מחזירין לזכות ואין מחזירין לחובה", [("סנהדרין ד א", "Mishnah Sanhedrin 4:1")]),
            ("ירושלמי (יומא ה, א)", []),  # the Venice edition's daf 5a
        ))

    def test_the_quotation_corrects_the_printed_unit(self):
        self.check((
            ("(אבות ד, כב) יפה שעה אחת בתשובה ומעשים טובים", [("אבות ד, כב", "Pirkei Avot 4:17")]),
            ("(אבות ד, כב) הילודים למות והמתים להחיות", [("אבות ד, כב", "Pirkei Avot 4:22")]),
            ("(אבות ד, כב) ודבר אחר לגמרי", [("אבות ד, כב", "Pirkei Avot 4")]),
            ('[כלים פ"א מ"ח] בין האולם ולמזבח מקודש ממנה, שאין בעלי מומין', [('כלים פ"א מ"ח', "Mishnah Kelim 1:9")]),
        ))

    def test_the_words_of_the_address_before_do_not_move_the_unit(self):
        words = 'דיני ממונות מחזירין בין לזכות בין לחובה דיני נפשות מחזירין לזכות'
        for before, expected in (('מ"א', "Mishnah Sanhedrin 4:5"), ('מ"ב', "Mishnah Sanhedrin 4:1")):  # the words are 4:1
            with self.subTest(before=before):
                self.assertEqual(self.named(f'(סנהדרין פ"ד {before}) {words} בסנהדרין (פ"ד מ"ה)'),
                                 [('בסנהדרין (פ"ד מ"ה)', expected)])

    def test_a_writer_or_a_book_on_the_work_owns_the_address(self):
        for text in ('הרמב"ם (כלים פ"א מ"ב)', 'תוי"ט (כלים פ"א מ"ב)', 'עי\' רע"ב (שבת פ"ו מ"ט)',
                     'משנה אחרונה (אהלות פ"ז מ"ג)', 'תפארת ישראל (אהלות פ"ז מ"ג)', 'בפירוש המשנה (אבות פ"א מ"א)',
                     "אור שמח (מעשר שני ג, י)", 'במל"מ ה\' ביכורים (פ"ב מ"ט)', "עיין ה' ביכורים (פ\"ב מ\"ט)", "הלכות תרומות (פ\"ז ה\"א)",
                     'ובש"ק לירושלמי יבמות (פ"ה ה"ד) ראיתי',
                     'מש"כ הר"ב מרה"פ בירושלמי (רפ"ק דיומא) שם', 'ראיתי בפירש"י במתניתין (רפ"ק דסנהדרין)', 'להרב קה"ע בש"ק בירושלמי (פ"ק דסנהדרין ה"ה) שהקשה',
                     'וראה עזרת כהנים (מידות ג ו, ה א)', 'וע"ע במעדני ארץ (כלאים ב, א)', 'עי\' משנת רב יוסף (כלים פ"ה מ"ו)',
                     'וראה עוד רש"ש במשניות כלים (פי"ב מ"ג)', "עי' חסדי דוד (תוספתא תענית ב. ח.)",
                     'ועיין תיו"ט (משנה, פרה ט, ה)', 'בגליון הש"ס לירושלמי ברכות (פ"ה ה"ב)',
                     'וראיתי בנועם ירושלמי תרומות (פ"ט ה"ד) שהקשה'):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text) + self.named(text), [])

    def test_a_name_between_quotation_marks_owns_the_address(self):
        for text in ('פליאת ה"אור שמח" (פ"א דמקואות) שהעיר', 'ו"משנה למלך" [בכורים ב יא]', 'ה"תפארת ישראל" (אהלות פ"ז מ"ג)',
                     '"תפארת ישראל" (אהלות פ"ז מ"ג)', 'ה״אור שמח״ (מעשר שני ג, י)'):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text) + self.named(text), [])
        self.check((('דתנן "אלו דברים" (פאה פ"א מ"ו)', [('פאה פ"א מ"ו', "Mishnah Peah 1:6")]),))

    def test_the_mishnah_of_the_pious_is_avot_and_elsewhere_a_book(self):
        self.check((
            ('והוא אמרם במשנת חסידים (אבות פ"א מ"ז)', [('אבות פ"א מ"ז', 'Pirkei Avot 1:7')]),
            ('משנת חסידים (שבת פ"ט מ"ד)', []),
            ('הובא במשנת חסידים בשחרית (שבת פ"ט מ"ד)', []),
            ('לאו משנת חסידים היא (ירושלמי תרומות ח, ד)', [('ירושלמי תרומות ח, ד', 'Jerusalem Talmud Terumot 8:4')]),
            ('לאו משנת חסידים היא דתנן (שבת פ"ט מ"ד)', [('שבת פ"ט מ"ד', 'Mishnah Shabbat 9:4')]),
        ))
        self.check((
            ('לאו משנת חסידים היא, כדאיתא באבות (פ"א מ"ג)', [('באבות (פ"א מ"ג)', 'Pirkei Avot 1:3')]),
            ('במשנת חסידים באבות (פ"א מ"ג)', [('באבות (פ"א מ"ג)', 'Pirkei Avot 1:3')]),
            ('הובא במשנת חסידים בשחרית דשבת (פ"ט מ"ד)', []),
        ), self.named)

    def test_a_title_in_bold_owns_the_address(self):
        self.check((
            ('9. <u>לחם שמים</u> (ע"ז פרק א\' משנה ח\').', []),
            ('כמ"ש <b>היעבץ</b> (אבות פ"ג מ"א), לכך', []),
            ('<b>ובתורת־זרעים</b> <small>(פאה פ"א מ"ו)</small> ביאר', []),
            ('<b>אמרינן</b> (מע"ש פ"ב מ"ה) מעות', [('מע"ש פ"ב מ"ה', "Mishnah Maaser Sheni 2:5")]),
            ('<b>וכן במשנה</b> (פאה פ"א מ"ו)', [('פאה פ"א מ"ו', "Mishnah Peah 1:6")]),
            ('<b>היה אומר</b> (אבות פ"ד מי"ז) יפה שעה אחת בתשובה ומעשים טובים',
             [('אבות פ"ד מי"ז', "Pirkei Avot 4:17")]),
            ('<b>וכך הוא הדין בכל מקום</b> (פאה פ"א מ"ו)', [('פאה פ"א מ"ו', "Mishnah Peah 1:6")]),
        ))

    def test_the_sages_own_nothing(self):
        for lead in ('אמרו חז"ל', 'אמרו ז"ל', 'ארז"ל', "ביאור משנה", 'שאמרו רז"ל במתני\'', 'ואמרז"ל במתני\''):
            with self.subTest(lead=lead):
                self.assertEqual(self.cites(lead + ' (אבות פ"א מ"א)'), [('אבות פ"א מ"א', "Pirkei Avot 1:1")])

    def test_a_reader_is_sent_to_the_mishnah_itself(self):
        for lead in ('ועיין', "עי' עוד", "ועי' מס'", 'ועיין במשניות', "ועיין משנה"):
            with self.subTest(lead=lead):
                self.assertEqual(self.cites(lead + ' (כלים פ"ה מ"ו)'), [('כלים פ"ה מ"ו', "Mishnah Kelim 5:6")])

    def test_a_chapter_alone(self):
        self.check((
            ('(פאה פ"א)', []),
            ('(שבת פ"א)', []),
            ('(אהלות פ"א)', [('אהלות פ"א', "Mishnah Oholot 1")]),
            ('דתנן (פאה פ"א)', [('פאה פ"א', "Mishnah Peah 1")]),
            ('בירושלמי (פאה פ"א)', [('פאה פ"א', "Jerusalem Talmud Peah 1")]),
            ('בתוספתא (פאה פ"א)', [('פאה פ"א', "Tosefta Peah 1")]),
        ))

    def test_the_tractate_before_the_bracket(self):
        self.check((
            ('כדתנן במסכת בכורים (פ"א מ"ד) אלו', [('במסכת בכורים (פ"א מ"ד)', "Mishnah Bikkurim 1:4")]),
            ('כדתנן בבכורים [פ״א מ״ד.] אלו', [('בבכורים [פ״א מ״ד.]', "Mishnah Bikkurim 1:4")]),
            ('בירושלמי דביצה (פ"ב הל\' ד\') אמר', [('דביצה (פ"ב הל\' ד\')', "Jerusalem Talmud Beitzah 2:4")]),
            ('בתוספתא דב"ק (פ"ט ה"ה), החובל', [('דב"ק (פ"ט ה"ה)', "Tosefta Bava Kamma 9")]),
            ('ומשמע בסוטה (פ"ח ה"ג) דבר', []),
            ('כדתנן בבכורים (א, ד) אלו', []),
            ('כדתנן בבכורים (פ"א מ"ד ד"ה אלו)', []),
            ('הר"ש כלים (פ"ט מ"ה)', []),
            ("משנת השבת (פרק ו')", []),
            # A bare name may be the end of another name.
            ('הגעלת כלים (פרק י"ג) סידור', []),
            ('והיין הרקח כלאים (פ"ט מ"ד) וצל"ח', []),
            ('והאברבנאל בנחלת אבות [פ"ה מ"א] כתב', []),
            ('עיין תויו"ט, סנהדרין (פ"ו מ"ו)', []),
            ('וכדתנן בהדיא ערלה (פ"ב מ"ז)', [('ערלה (פ"ב מ"ז)', "Mishnah Orlah 2:7")]),
            ('מפורש במשנה לענין כלאים (פ"ט מ"ד)', [('כלאים (פ"ט מ"ד)', "Mishnah Kilayim 9:4")]),
            ('כמבואר ערלה (פ"ב מ"ז) והנה', [('ערלה (פ"ב מ"ז)', "Mishnah Orlah 2:7")]),
            ('שבת קיג. בכורים (פ"ג מ"ז) מגילה', [('בכורים (פ"ג מ"ז)', "Mishnah Bikkurim 3:7")]),
            ('במתניתין ערלה (פ"ב מ"ז)', [('ערלה (פ"ב מ"ז)', "Mishnah Orlah 2:7")]),
            ('הביא אבות (פ"ד מי"ז) יפה שעה אחת בתשובה ומעשים טובים', [('אבות (פ"ד מי"ז)', "Pirkei Avot 4:17")]),
            # The editor's square brackets replace what the round ones hold.
            ('דתנן במ\' ערלה (פ"א) [פ"ב מ"י] תבלין', [('במ\' ערלה (פ"א) [פ"ב מ"י]', "Mishnah Orlah 2:10")]),
            ('דתנן במ\' ערלה (פ"א) [פ"ב מ"י ד"ה] תבלין', []),
            ('דתנן במ\' ערלה (פ"א) [פ"א מ"ה] תבלין', [('במ\' ערלה (פ"א)', "Mishnah Orlah 1")]),
            ('דתנן במ\' ערלה (פ"א) [פ"ב דדמאי] תבלין', [('במ\' ערלה (פ"א)', "Mishnah Orlah 1")]),
            ('דתנן במ\' ערלה (פ"א) [כתוב] תבלין', [('במ\' ערלה (פ"א)', "Mishnah Orlah 1")]),
        ), self.named)
        text = 'כדתנן בבכורים (פ"א מ"ד)'
        self.assertEqual(self.named(text, taken=[(6, 13)]), [])
        self.assertEqual(self.named(text, rejected=[(0, len(text))]), [])

    def test_odd_input_never_raises(self):
        for text in ("(" * 3000, "כלים (" * 800, '(כלים פ"', "(כלים פ', מ')", "כלים (פ')", '(כלים פ"א מ"א-)',
                     "\U0001F600(כלים פ\"א מ\"ב)", "(" + 'כלים פ"א מ"ב, ' * 300 + ")", "בכלים" * 2000 + '(פ"א מ"ב)'):
            self.cites(text)
            self.named(text)

    def test_through_process_batch(self):
        text = '\U0001F600 כדתנן (ערלה פ"ב מי"א) ובמסכת בכורים (פ"א מ"ד) אלו'
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[])])

        def links(**kwargs):
            units = text.encode("utf-16-le")
            return [(units[2 * r.start:2 * r.end].decode("utf-16-le"), r.target_ref) for r in lb.process_batch(
                linker, lb.BookKey("DictaToOtzaria", "x"), [(5, text, None)], lambda *_: None,
                context_ref_factory=Ref, **kwargs)[0]]
        self.assertEqual(links(), [('ערלה פ"ב מי"א', "Mishnah Orlah 2:11"),
                                   ('ובמסכת בכורים (פ"א מ"ד)', "Mishnah Bikkurim 1:4")])

    def test_the_tractate_before_the_bracket_governs_the_models_numbers(self):
        """"בנגעים (פ"ב מ"ה)", of which the model tagged "(פ"ב מ"ה)" and the resolver read it in the tractate cited last."""
        def links(text, *refs):
            anchor = text[text.index("("):text.index(")") + 1]
            cited = citation(text, anchor, [("NUMBERED", part) for part in anchor.strip("()").split()], refs)
            linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[cited])])
            return [(text[r.start:r.end], r.target_ref) for r in lb.process_batch(
                linker, lb.BookKey("DictaToOtzaria", "x"), [(5, text, None)], lambda *_: None,
                context_ref_factory=Ref)[0]]
        nedarim = Ref("Mishnah Nedarim 2:5")
        self.assertEqual(links('תנן בנגעים (פ"ב מ"ה) כל הנגעים', nedarim), [('בנגעים (פ"ב מ"ה)', "Mishnah Negaim 2:5")])
        self.assertEqual(links('בתוספתא דנגעים (פ"ב) דבר', Ref("Mishnah Nedarim 2")),
                         [('דנגעים (פ"ב)', "Tosefta Negaim 2")])
        self.assertEqual(links('בירושלמי דנדרים (פ"ב ה"ה) דבר', nedarim),
                         [('דנדרים (פ"ב ה"ה)', "Jerusalem Talmud Nedarim 2:5")])
        # The same work: "פירוש המשנה" may be the meaning of the mishnah.
        self.assertEqual(links('נראה שזה פירוש המשנה בנדרים (פ"ב מ"ה) דבר', nedarim), [('(פ"ב מ"ה)', "Mishnah Nedarim 2:5")])
        # The rule abstains on a chapter alone, but the tractate still governs: the Mishnah's or the Gemara's is kept.
        self.assertEqual(links('כדאיתא בזבחים (פ"ה) דבר', Ref("Mishnah Nedarim 5")), [])
        self.assertEqual(links('כדאיתא בזבחים (פ"ה) דבר', Ref("Zevachim 85b")), [('(פ"ה)', "Zevachim 85b")])
        self.assertEqual(links('כדאיתא בזבחים (פ"ה) דבר', Ref("Mishnah Zevachim 5")), [('(פ"ה)', "Mishnah Zevachim 5")])
        # The words quoted are at the resolver's place.
        text = 'בנגעים (פ"א מ"ט) בין האולם ולמזבח מקודש ממנה שאין בעלי מומין'
        self.assertEqual(links(text, Ref("Mishnah Kelim 1:9")), [('(פ"א מ"ט)', "Mishnah Kelim 1:9")])

    def test_a_place_that_does_not_exist_rejects_nothing(self):
        text = "והקנאה (אבות ד, כב) יפה שעה אחת בתשובה ומעשים טובים"
        guess = Ref("Pirkei Avot 4:22")
        guessed = citation(text, "אבות ד, כב", [("NAMED", "אבות"), ("NUMBERED", "ד"), ("NUMBERED", "כב")],
                           [guess])
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[guessed])])

        def links(has_text):
            with mock.patch.object(lb, "target_has_text", side_effect=lambda ref: has_text or ref is not guess), mock.patch.object(
                    lb, "base_code_has_commentary_address", return_value=True):  # any rule that refuses it
                return [r.target_ref for r in lb.process_batch(
                    linker, lb.BookKey("DictaToOtzaria", "x"), [(5, text, None)], lambda *_: None,
                    context_ref_factory=Ref)[0]]
        self.assertEqual(links(False), ["Pirkei Avot 4:17"])
        self.assertEqual(links(True), [])


if __name__ == "__main__":
    unittest.main()
