"""Brackets that hold an address in Mishneh Torah, the Tur, the Shulchan Arukh or a writer on them."""
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_recovery_evidence import NS, lb

TEXTS = {
    "Mishneh Torah, Marriage 15:6": "ולא ישא אדם עקרה וזקנה ואיילונית וקטנה שאינה ראויה לילד",
    "Mishneh Torah, Marriage 15:7": "לא ישא אדם אשה ודעתו לגרשה ולא תהיה יושבת תחתיו ומשמשתו",
    "Chayyei Adam 67:5": "המשתחוה לקבלת התורה ביום השבועות יאמר הלל שלם בציבור",
    "Chayyei Adam, Shabbat and Festivals 67:5": "המנורה שהדליקו בו נר שבת נעשה בסיס לנרות ואסור לטלטל המנורה",
    "Minchat Chinukh 251:10": "אפילו בתולש בידו שער פיאות הראש יהא חייב והביא ראיה מתוספתא",
}
SIMANIM = {"Orach": 697, "Yoreh": 403, "Even": 178, "Choshen": 427}


class Ref:
    """An address of a work laid out by two numbers; the first is bounded by the section of the code."""

    def __init__(self, name):
        found = re.fullmatch(r"(\D+?) (\d+)(?::(\d+))?(?:-(\d+))?", name)
        if found is None:
            raise ValueError(name)
        title = found[1]
        self.name = name
        self.index = NS(title=title, categories=[], dependence=None, base_text_titles=[])
        self.sections = [int(n) for n in found.groups()[1:3] if n]
        self.toSections = self.sections[:-1] + [int(found[4] or self.sections[-1])]
        part = next((last for word, last in SIMANIM.items() if f"{word} " in title), 0)
        if "Mishneh Torah" in title:
            part, second = 31, 40
        else:
            second = 70 if title.startswith("Shulchan Arukh,") else 160
        if self.sections[0] > (part or 700) or self.sections[1:] and self.toSections[1] > second:
            raise ValueError(name)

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


def target(ref):
    held = [(name, lb.hebrew_quote_words(text)) for name, text in TEXTS.items()
            if name == ref.name or name.startswith(ref.name + ":")]
    return lb._QuoteTarget(held) if held else None


class PrintedHalachaAddressTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, "_PA_FAMILIES", (lb._pa_halacha,)).start()
        mock.patch.object(lb, "_qe_target", side_effect=target).start()
        mock.patch.object(lb, "clause_names_a_work", return_value=False).start()
        for name in ("_pa_tractate_names", "_pa_scripture_words"):
            mock.patch.object(lb, name, return_value=frozenset()).start()
        mock.patch.object(lb, "_pa_commentaries", return_value=({}, frozenset(), frozenset())).start()

    def cites(self, text, **kwargs):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.printed_address_citations(text, [], Ref, **kwargs)]

    def check(self, cases, **kwargs):
        for text, *expected in cases:
            with self.subTest(text):
                self.assertEqual([target for _, target in self.cites(text, **kwargs)], expected)

    def test_mishneh_torah(self):
        self.check([
            ('וכן פסק הרמב"ם (פ"א מה\' חגיגה) דהוא מן התורה', "Mishneh Torah, Festival Offering 1"),
            ('וכן פסק הרמב"ם (פי"ד מהל\' מלוה ה"י) דסובר', "Mishneh Torah, Creditor and Debtor 14:10"),
            ('דעת הרמב"ם ז"ל [הל\' שבת פ"ב ה"ג] דפקוח נפש', "Mishneh Torah, Sabbath 2:3"),
            ('ועיין (רמב"ם הלכות תשובה פ"ג ה"ב) דכל אחד', "Mishneh Torah, Repentance 3:2"),
            ('ועיין (רמב"ם הלכות תשובה ג, ד) דכל אחד', "Mishneh Torah, Repentance 3:4"),
            ('והרמב"ם (פי"א ממכירה הט"ו) כתב', "Mishneh Torah, Sales 11:15"),
            ('והרמב"ם (מכירה פי"א הט"ו) כתב', "Mishneh Torah, Sales 11:15"),
            ('פסק הרמב"ם (פרק ג\' מהלכות תשובה הלכה א\', ב\') שאין', "Mishneh Torah, Repentance 3:1",
             "Mishneh Torah, Repentance 3:2"),
            ('פסק הרמב"ם (פ"א מה\' אישות ה"ד ופט"ו מה\' מכירה ה"ה) דכל', "Mishneh Torah, Marriage 1:4",
             "Mishneh Torah, Sales 15:5"),
            ('ועיין ברמב"ם (פ"ז מהל\' בכורות הל\' ז\' ח\') דהוי', "Mishneh Torah, Firstlings 7:7-8"),
            ('וכן מבואר ברמב"ם (פ"א ה"א מהלכות חו"מ) לענין', "Mishneh Torah, Leavened and Unleavened Bread 1:1"),
            ('דעת הרמב"ם (פ"ח מה\' תמורה הנ"ל) דהניח', "Mishneh Torah, Substitution 8"),
            ('כתב הרמב"ם (הל\' יו"ט פ"ו הי"ד-ט"ו) אבל היום', "Mishneh Torah, Rest on a Holiday 6:14-15"),
        ])

    def test_an_inquiry_and_the_half_shekel_are_no_writers(self):
        self.check((
            ('כתב הדרישה (יו"ד סי\' קי"ט) דבר', "Drisha, Yoreh De'ah 119"), ('וצריכין חקירה ודרישה (יו"ד סימן קי"ט) דבר',),
            ('כתב במחצית השקל (או"ח סי\' תרצ"ד) דבר', 'Machatzit HaShekel on Orach Chayim 694'),
            ('שלא תשתכח תורת מחצית השקל (או"ח סי\' תרצ"ד) דבר',)))

    def test_a_final_letter_is_its_number(self):
        self.check((('דבר (שו"ע או"ח סי\' ך ס"ב)', "Shulchan Arukh, Orach Chayim 20:2"),
                    ('דבר (שו"ע או"ח סי\' ק"ן סעיף ג\')', "Shulchan Arukh, Orach Chayim 150:3"),
                    ('דבר (שו"ע או"ח סי\' ש"ם)', "Shulchan Arukh, Orach Chayim 340"),
                    ('כתב הרמב"ם (פ"ך מהל\' שבת ה"ד)', "Mishneh Torah, Sabbath 20:4"),
                    ('דבר (שו"ע או"ח סי\' שם)',), ('דבר (שו"ע או"ח סי\' ק"נ סעיף)',)))

    def test_an_amud_is_no_note(self):
        """"ב"ש [מ"ה ע"ב]" is a page of the chapter Beit Shammai."""
        self.check((('כדאמר לעיל ב"ש [מ"ה ע"ב] דבר',), ('כדאמר לעיל ב"ש [מ"ה ע"א] דבר',),
                    ('כדאמר לעיל ב"ש [מ"ה ע"ג] דבר', "Beit Shmuel 45:73"),
                    ('כדאמר לעיל ב"ש [סי\' מ"ה ס"ק ע"ב] דבר', "Beit Shmuel 45:72")))

    def test_the_code_before_the_bracket_governs_the_models_numbers(self):
        """"בשו"ע או"ח (סי' ז' סעי' ד')", of which the model tagged the numbers and the resolver read them elsewhere."""
        def governed(text, *old):
            start, end = text.index("(") + 1, text.index(")")
            readings = lb.named_before_readings(text, Ref)
            return [found and found[2].normal() for found in (
                lb.named_book_ref(text, start, end, Ref(name), readings) for name in old)]
        orach_chayim, tur = "Shulchan Arukh, Orach Chayim 7:4", "Tur, Orach Chayim 7"
        for text in ('איתא בשו"ע או"ח (סי\' ז\' סעי\' ד\') דבר', 'איתא בשולחן ערוך אורח חיים (סימן ז\' סעיף ד\') דבר'):
            with self.subTest(text):
                self.assertEqual(governed(text, "Sotah 27", tur, "Shulchan Arukh, Yoreh De'ah 7:4", orach_chayim),
                                 [orach_chayim] * 3 + [None])
        # No such siman: of the code certainly, of what is not known.
        self.assertEqual(governed('איתא בשו"ע או"ח (סי\' תש"כ) דבר', "Sotah 27", orach_chayim), [False, None])
        # "בח"מ" is Choshen Mishpat as well as the Chelkat Mechokek; "הח"מ" is only he.
        choshen = "Shulchan Arukh, Choshen Mishpat 28"
        self.assertEqual(governed('ועיין בח"מ (סי\' כ"ח) דבר', choshen), [None])
        self.assertEqual(governed('וכתב הח"מ (סי\' כ"ח) דבר', choshen), ["Chelkat Mechokek 28"])
        # The code is another than the resolver's: the Tur, not the Shulchan Arukh.
        self.assertEqual(governed('וכתב הטור (חו"מ סי\' כ"ח) דבר', choshen), ["Tur, Choshen Mishpat 28"])
        self.assertEqual(governed('וכתב הדרישה (חו"מ סי\' כ"ח) דבר', choshen), ["Drisha, Choshen Mishpat 28"])
        for text in ('וצריכין חקירה ודרישה (חו"מ סי\' כ"ח) דבר', 'שלא תשתכח תורת מחצית השקל (חו"מ סי\' כ"ח) דבר'):
            with self.subTest(text):
                self.assertEqual(governed(text, choshen), [None])
        # The bracket names its own work, or names none and is no siman.
        for text in ('וכתב החת"ס (שבת כד:) דבר', 'כמש"כ (דה"א ג ה) דבר', 'כתב הש"ך (נדה יח.) דבר'):
            with self.subTest(text):
                self.assertEqual(governed(text, "Shabbat 24"), [None])

    def test_bare_hilkhot_need_rambam(self):
        self.check([
            ('כמבואר בסוגיא (פי"א ממכירה הט"ו) ע"ש',),
            ('כתב הרמב"ם בפיהמ"ש (פ"ג מ"א) דטעם חזקת',),  # a mishnah, not "ממאכלות אסורות"
            ('בפרק שני ממסכת זו (הל\' ת"ת פ"א ה"ד) איתא',),  # also in the Shulchan Arukh HaRav
        ])

    def test_a_halakhah_whose_number_is_also_the_name_of_hilkhot(self):
        self.check([
            ('הרמב"ם ז"ל בה\' גרושין (פ"ו ה\' י"ט) כתב להיפך',),  # halakhah 19, not the laws of Yom Tov
            ('כתב הרמב"ם (פ"ט ה\' מ"א) דכל',),
            ('כתב הרמב"ם (הל\' גירושין פ"ו ה\' י"ח, פ"ז ה\' י"ט) דכל', "Mishneh Torah, Divorce 6:18",
             "Mishneh Torah, Divorce 7:19"),
            ('כתב הרמב"ם (פ"ו ה\' י"ט מהל\' גירושין) דכל', "Mishneh Torah, Divorce 6:19"),
            ('כתב הרמב"ם (פ"ו מה\' י"ט) דכל', "Mishneh Torah, Rest on a Holiday 6"),
            ('כתב הרמב"ם (פ"ו הל\' י"ט) דכל', "Mishneh Torah, Rest on a Holiday 6"),
            ('כתב הרמב"ם (ה\' י"ט פ"ו הי"ד) דכל', "Mishneh Torah, Rest on a Holiday 6:14"),
            ('כתב הרמב"ם (פ"ו ה\' יו"ט) דכל', "Mishneh Torah, Rest on a Holiday 6"),
            ('כתב הה"מ (פ"ב ה\' מ"א ה"א) דכל', "Maggid Mishneh on Mishneh Torah, Forbidden Foods 2:1"),
        ])

    def test_writers_on_rambam(self):
        self.check([
            ('יעוי\' בכס"מ (פ"ה מהלכות מעילה ה"ו), ומשמע', "Kessef Mishneh on Mishneh Torah, Trespass 5:6"),
            ('ועי\' במל"מ (פ"ו מה\' מתנות עניים) שהאריך', "Mishneh LaMelech on Mishneh Torah, Gifts to the Poor 6"),
            ('ונעלם ממנו לשון ה"ה (פ"ה מה\' יו"ט ה"ו) שכתב', "Maggid Mishneh on Mishneh Torah, Rest on a Holiday 5:6"),
            ('ותמה על הרמב"ם (פ"ט מה\' תרומות ה"ב) דבת כהן', "Mishneh Torah, Heave Offerings 9:2"),
            # Not in the library, or not his own words there: nothing.
            ('ובחי\' ר"ח הלוי (פ"י מהל\' שבת ה"ב) כתב',),
            ('ועיין במרכבת המשנה (פ"ח מהלכות שבת הל"ד) ע"ש',),
            ('פרי האדמה (הל\' מגילה פ"ב הי"ד) - לענין פורים',),
            ('וכ"מ (פ"ב מהל\' שבת ה"ג) דמותר',),
            ('ועיין בהגהות על הרמב"ם (פ"ב מהל\' שבת ה"ג) ע"ש',),
        ])

    def test_a_name_between_quotation_marks(self):
        self.check([
            ('וכתב ה"לחם משנה" (פי"ח מהל\' עדות ה"ב) דמותר', "Lechem Mishneh on Mishneh Torah, Testimony 18:2"),
            ('וב"משנה למלך" (פרק כ"ד מהלכות שבת הלכה ז)', "Mishneh LaMelech on Mishneh Torah, Sabbath 24:7"),
            ('כתב ה״מגן אברהם״ (סי׳ ש״ח ס״ק ה׳)', "Magen Avraham 308:5"),
            ('כתב ה"<b>מגן אברהם</b>" (סי\' ש"ח ס"ק ה\')', "Magen Avraham 308:5"),
            ('דבר (ה"מגן אברהם" סי\' ש"ח ס"ק ה\')', "Magen Avraham 308:5"),
            ('ביאר ב"קצות החושן" [רנה ב]', "Ketzot HaChoshen on Shulchan Arukh, Choshen Mishpat 255:2"),
            ('"קצות החושן" [רנה ב]', "Ketzot HaChoshen on Shulchan Arukh, Choshen Mishpat 255:2"),
            # A book that is not in the library keeps its address from the Rambam.
            ('וכתב ה"מרכבת המשנה" (פ"ח מהלכות שבת הל"ד) ע"ש',),
        ])

    def test_a_quotation_moves_the_halakhah(self):
        self.check([('וכתב הרמב"ם (פט"ו מהל\' אישות ה"ו) לא ישא אדם אשה ודעתו לגרשה ולא תהיה יושבת תחתיו',
                     "Mishneh Torah, Marriage 15:7")])

    def test_the_codes(self):
        self.check([
            ('מבואר (שו"ע או"ח סי\' ש"ח סעיף ב) דכלי', "Shulchan Arukh, Orach Chayim 308:2"),
            ('וכן פסק הרמ"א (יו"ד קכ"ז ס"ד) דנאמן', "Shulchan Arukh, Yoreh De'ah 127:4"),
            ('כתב המחבר (חו"מ סימן כ"ה סי"ב בהגה) דאם', "Shulchan Arukh, Choshen Mishpat 25:12"),
            ('ועיין (טוש"ע יו"ד סי\' א\' ס"ט) דאשה', "Shulchan Arukh, Yoreh De'ah 1:9"),
            ('כתב הטור (או"ח סי\' ער"ב ס"ג) דמקדשין', "Tur, Orach Chayim 272"),
            ('וכן הוא בטור ושו"ע (אה"ע סי\' ש"ן) דכל',),  # no such siman
            ('כמבואר בש"ע אה"ע (סי\' ה\' סעי\' י"ב) דאסור', "Shulchan Arukh, Even HaEzer 5:12"),
            ('הביאו הב"י (או"ח סי\' של"ג ד"ה כתב) ולא', "Beit Yosef, Orach Chayim 333"),
            ('ועי\' ב"ח (א"ח סי\' תל"א) שכתב', "Bach, Orach Chayim 431"),
            ('כתב הטור (חו"מ סי\' ש"ן) בשם', "Tur, Choshen Mishpat 350"),
            ('פסק הרמ"א (או"ח סי\' תע"ג ס"ג וס"ה, סי\' תע"ו ס"ב) דאין', "Shulchan Arukh, Orach Chayim 473:3",
             "Shulchan Arukh, Orach Chayim 473:5", "Shulchan Arukh, Orach Chayim 476:2"),
        ])

    def test_a_heading_ends_where_the_next_address_begins(self):
        self.check([
            ('כתב המג"א (סי\' ש"ח סק"ה ד"ה כתב, סי\' ש"ט סק"ג ד"ה אבל) דכל', "Magen Avraham 308:5", "Magen Avraham 309:3"),
            ('כתב הב"י (או"ח סי\' ש"ח ד"ה כתב, ויו"ד סי\' ג) דכל', "Beit Yosef, Orach Chayim 308", "Beit Yosef, Yoreh De'ah 3"),
            ('כתב הב"י (או"ח סי\' ש"ח ד"ה כתב. שו"ע יו"ד סי\' ג ס"ב) דכל', "Beit Yosef, Orach Chayim 308",
             "Shulchan Arukh, Yoreh De'ah 3:2"),
            ('כתב המג"א (סי\' ש"ח סק"ה, "דכל שאין בו, אסור", סי\' ש"ט סק"ג) דכל', "Magen Avraham 308:5", "Magen Avraham 309:3"),
            ('כתב הב"י (או"ח סי\' ש"ח ד"ה כתב, ג) דכל', "Beit Yosef, Orach Chayim 308"),
            ('כתב הב"י (או"ח סי\' ש"ח ד"ה כתב עוד, דמותר) דכל', "Beit Yosef, Orach Chayim 308"),
            # What the citing book has in a siman of its own, and a series the list changed to.
            ('כתב הב"י (או"ח סי\' ש"ח ד"ה כתב, הובא בסימן ב\' אות ס"ו) דכל', "Beit Yosef, Orach Chayim 308"),
            ('כתב הנוב"ק (יו"ד סי\' מ"ו ד"ה ואתחיל, תנינא סי\' צ"א, סי\' צ"ב) דכל', "Noda BiYehudah I, Yoreh Deah 46"),
        ])

    def test_a_section_and_siman_alone_name_no_work(self):
        self.check([
            ('ולא מצינו בזה שום חילוק בין איש לאשה (או"ח סי\' ש"ח) דכולם',),
            ('בשו"ת חכם צבי (או"ח סי\' ש"ח ס"ב) כתב',),
            ('בירור הלכה (יו"ד סי\' קצ"ה סעי\' ה\').',),
            ('ואסור לפנות גם על ידי עכו"ם - הוספות למנחת פתים (או"ח סי\' ש"ז סעי\' כ"ב).',),
            ('וכדברי החות יאיר פסקו כולם להלכה בברכי יוסף (יו"ד סי\' רצ"ב סעיף ח) דאסור',),
            ('וסיום המאמר ביאר הרב בעל התניא (או"ח סימן א\' ס"ח) כלפי הא דחצות',
             "Shulchan Arukh HaRav, Orach Chayim 1:8"),
            ('ולאותו עדות אינו נפסל כלל לפני ההכרזה דקיי"ל (חו"מ סי\' ל"ד ס"ב) דצריך',
             "Shulchan Arukh, Choshen Mishpat 34:2"),
            ('כתב הט"ז (סי\' ב\' ס"ק א\') דאם',),  # four sections
            ('כתב הט"ז (יו"ד סי\' שם ס"ק א\') דאם',),  # "there", not 340
            ('כתב הט"ז (יו"ד ס"ט) דאם',),
        ])

    def test_the_commentators(self):
        self.check([
            ('כתב הש"ך (יו"ד סי\' ק"ב ס"ק ח\') דבכלים', "Siftei Kohen on Shulchan Arukh, Yoreh De'ah 102:8"),
            ('ש"ך (יו"ד קכז סקי"ד)', "Siftei Kohen on Shulchan Arukh, Yoreh De'ah 127:14"),
            ('ועיין (מג"א סי\' ש"ח ס"ק ה) דמוקצה', "Magen Avraham 308:5"),
            ('ועיין (ט"ז יו"ד סי\' פ"ז סק"א) דחלב', "Turei Zahav on Shulchan Arukh, Yoreh De'ah 87:1"),
            ('ובמשנ"ב <small>(תצח, עז)</small> כתב', "Mishnah Berurah 498:77"),
            ('וכן בנתיבות (חו"מ סי\' שס"ג ס"ק ג\') כתב',
             "Netivot HaMishpat, Beurim on Shulchan Arukh, Choshen Mishpat 363:3"),
            ('כמבואר (או"ח סי\' ש"ח במג"א סק"ה) דמותר', "Magen Avraham 308:5"),
            ('עיין (מג"א סי\' ש"ח ס"ק ה, ובמ"ב ס"ק י) דמותר', "Magen Avraham 308:5", "Mishnah Berurah 308:10"),
            ('א"ר (סי\' ש"ו ס"ק ה\', "ונראה לי דמי שאוכל, מותר"), פוסקים', "Eliyah Rabbah on Shulchan Arukh, Orach Chayim 306:5"),
            ('כתב הש"ך ביו"ד (סי\' רנ"ח ס"ק י"ד) דהקדש', "Siftei Kohen on Shulchan Arukh, Yoreh De'ah 258:14"),
            # The code's se'if is not his note, and his note is not the code's se'if.
            ('כתב הב"ש (אה"ע סי\' ד\' סעיף ב) דכהן', "Beit Shmuel 4"),
            ('כתב השו"ע (חו"מ סי\' מ"ו ס"ק ל"ז) דעד',),
            ('קושיית הט"ז ז"ל (ש"ע או"ח סי\' א\' סק"ג) דכל', "Turei Zahav on Shulchan Arukh, Orach Chayim 1:3"),
        ])

    def test_whose_words(self):
        self.check([
            ('הט"ז והש"ך (יו"ד סי\' פ"ז ס"ק ה) כתבו',),
            ('הט"ז והש"ך (יו"ד סי\' פ"ז) כתבו', "Siftei Kohen on Shulchan Arukh, Yoreh De'ah 87"),
            ('ובאור דוד על מג"א (סי\' א\' ס"ק א\') כתב',),
            ('וכתב המג"א בשם הב"י (או"ח סי\' רמ"ח) דמותר',),
            ('והקשה על הט"ז (או"ח סי\' תפ"א ס"ק ב) דלמה', "Turei Zahav on Shulchan Arukh, Orach Chayim 481:2"),
            ('במחצית השקל (מג"א סי\' ב\' ס"ק ג) כתב',),
            ('כבר כתב הנוב"י (מובא בפ"ת יו"ד סי\' קפ"ד סק"ג) דהיינו', "Pitchei Teshuva on Shulchan Arukh, Yoreh De'ah 184:3"),
            ('ובב"י (בטור יו"ד סי\' קכ"ז) כתב', "Beit Yosef, Yoreh De'ah 127"),
            ('כתב הש"ך (בח"מ סי\' כ"ח ס"ק ג\') דגם', "Siftei Kohen on Shulchan Arukh, Choshen Mishpat 28:3"),
            ('כמו שכתב הפר"ח (הובא בקצוה"ח סי\' רמ"א ס"ק ד) דגבי', "Ketzot HaChoshen on Shulchan Arukh, Choshen Mishpat 241:4"),
            ('וכן כתב בפרי חדש (בשו"ע אה"ע סי\' קכ"ד סעיף ח\') בישוב',),
            ('במשובב נתיבות (סי\' ל"ח ס"ק ב) כתב',),
            ('הדב"ח (יו"ד סי\' ל\') כתב',),  # Divrei Chaim
            ('שו"ת הב"ח (יו"ד סי\' ל\') כתב',),
            ('שהביא הש"ך ח"מ (סי\' ל\' ס"ק ב) דעד', "Siftei Kohen on Shulchan Arukh, Choshen Mishpat 30:2"),
            ('כתב השערי משפט בח"מ (סי\' ל"ה) דעד',),
            ('כדאיתא בש"ע (ח"מ סי\' ס"ו ס"ב) דעד', "Shulchan Arukh, Choshen Mishpat 66:2"),
            ('כמבואר (ח"מ סי\' ס"ו) דעד',),
            ('ובח"מ (סי\' ס"ו סעיף י"ז) דאם',),
            ('וכתב הלח"מ (פ"ד מה\' אישות) דאשה', "Lechem Mishneh on Mishneh Torah, Marriage 4"),
            ('כתב בשערי תשובה (רנ, ב) דהזיעה', "Sha'arei Teshuvah on Shulchan Arukh, Orach Chayim 250"),
            ('וכתב הח"מ (סי\' ל"ה ס"ק ב) דאשה', "Chelkat Mechokek 35:2"),
            ('כתב רבינו יונה בשערי תשובה (א\' ט\') לכל',),
            ('ובתשובות הגאונים [שערי תשובה סימן רל"ט] כתבו',),
            ('כתב השע"ת (סי\' ר"ה ס"ק ז\') דשומשמין', "Sha'arei Teshuvah on Shulchan Arukh, Orach Chayim 205"),
            ('כדאיתא סימן ט"ז (או"ח סי\' ל\') דכתב',),
        ])

    def test_kings_is_no_mishnah_berurah(self):
        self.check([('כדכתיב (מ"ב ה, ב) וארם יצאו',), ('שנאמר (מ"א יז, א) ויאמר',),
                    ('כתב (מ"ב רמ"ב, ה) דכבוד', "Mishnah Berurah 242:5")])

    def test_a_number_that_may_be_a_page_or_a_chapter_is_no_siman(self):
        self.check([
            ('כתיב "ושלשים אמה קומתו" (מ"א מ\', ב\') וכתיב',),
            ('דכתיב (מ"ב לג א) בן שתים עשרה שנה מנשה',),
            ('כדאיתא בריש פרקין (מ"א סח,א). ונראה',),
            ('דוד וכו\' (יחזקאל מ, ג; מ"א לג, ח)',),
            # A note's label, a section, a siman no page reaches, or his full name: the writer.
            ('כתב דמותר (מ"א ע"ו סק"ד) להרהר', "Magen Avraham 76:4"),
            ('כתב דמותר (מ"א או"ח מ\', ב\') להרהר', "Magen Avraham 40:2"),
            ('כתב דמותר (מ"ב רפ"ה, ו\') לקרות', "Mishnah Berurah 285:6"),
            ('כתב דמותר (מ"א קי"ט ה\') דאם', "Magen Avraham 119:5"),
            ('כתב דמותר (מג"א מ\', ב\') להרהר', "Magen Avraham 40:2"),
            ('כתב המ"ב (נ"א, ח\') דמותר', "Mishnah Berurah 51:8"),
        ])
        self.check([('וכל מה שנזכר בפוסקים (מ"ב נ"א, ח\') היינו', "Mishnah Berurah 51:8")],
                   source_title='דור המלקטים על אורח חיים')

    def test_a_unit_of_a_chapter_is_no_mishnah_berurah(self):
        self.check([('דאי משום הקושיא מפ"י מ"ב [סי\' ז\'] לא קשה',), ('כתב המ"ב [סי\' ז\'] דמותר', "Mishnah Berurah 7")])

    def test_the_gates_of_repentance(self):
        self.check([('יבין זאת (שערי תשובה ש"ב אות יז). ועוד',), ('יבין זאת (שערי תשובה ש"ג, כז). ועוד',),
                    ('כתב דמותר (שערי תשובה סי\' ש"ב אות יז) ועוד', "Sha'arei Teshuvah on Shulchan Arukh, Orach Chayim 302"),
                    ('כתב דמותר (שערי תשובה ש"ב ס"ק יז) ועוד', "Sha'arei Teshuvah on Shulchan Arukh, Orach Chayim 302"),
                    ('כתב דמותר (שערי תשובה ש"ו אות יז) ועוד', "Sha'arei Teshuvah on Shulchan Arukh, Orach Chayim 306")])

    def test_a_place_in_the_citing_book_ends_the_list(self):
        shach = "Siftei Kohen on Shulchan Arukh, Choshen Mishpat"
        self.check([('וכן כתב הש"ך (חו"מ סי\' שס"ג סק"ג, הובא בסימן ב\' אות ו\') ועוד', f"{shach} 363:3"),
                    ('וכן כתב הש"ך (חו"מ סי\' שס"ג סק"ג, ובסימן שס"ד סק"ו) ועוד', f"{shach} 363:3", f"{shach} 364:6")])

    def test_the_chapter_before_the_bracket(self):
        self.check([('דהרמב"ם כתב בפ"ח (מה\' תשובה ה\' ג\') דפסק', "Mishneh Torah, Repentance 8:3"),
                    ('דהרמב"ם כתב בפ"ח (מהל\' תשובה ה"ג) דפסק', "Mishneh Torah, Repentance 8:3"),
                    ('דהרמב"ם כתב (הל\' תשובה ה\' ג\') דפסק', "Mishneh Torah, Repentance 5:3"),
                    ('דהרמב"ם כתב בפ"ח (מה\' תשובה פ"ה ה"ג) דפסק', "Mishneh Torah, Repentance 5:3")])

    def test_his_commentary_on_the_mishnah_is_not_the_code(self):
        self.check([('כתב הרמב"ם בפיה"מ (שבת פ"ג) דמותר',), ('בפירוש המשניות לרמב"ם (שבת סוף פ"ב) כתב',),
                    ('כתב בפיה"מ להרמב"ם (פי"ט משבת) דמותר',), ('כתב הרמב"ם (שבת פ"ג) דמותר', "Mishneh Torah, Sabbath 3"),
                    ('כתב הרמב"ם בפיה"מ (ובהל\' שבת פ"ג) דמותר', "Mishneh Torah, Sabbath 3"),
                    ('שפסק כן בפיה"מ, וכן כתב הרמב"ם (פ"ג משבת) דמותר', "Mishneh Torah, Sabbath 3"),
                    ('כמבואר במשנה, וכתב הרמב"ם (פ"ג משבת) דמותר', "Mishneh Torah, Sabbath 3")])

    def test_a_seif_joined_to_its_mark(self):
        code = "Shulchan Arukh, Yoreh De'ah"
        self.check([('וכן פסק בש"ע (יו"ד סימן רלט סע"א) ועוד', f"{code} 239:1"), ('וכן פסק בש"ע (יו"ד סימן רלט סע"ח) ועוד', f"{code} 239:8"),
                    ('וכן פסק בש"ע (יו"ד סימן רלט סי"א) ועוד', f"{code} 239:11"), ('כתב הש"ך (יו"ד סימן רלט סע"ק ח) ועוד',)])

    def test_books_of_numbered_rules(self):
        self.check([
            ('כתב החינוך (מצוה תצ"ז) דנוהג', "Sefer HaChinukh 497"),
            ('ועי\' (ספר החינוך מצוה ק"פ) דנוהג', "Sefer HaChinukh 180"),
            ('חכ"א (כלל נ"ח סעי\' א\') - לענין', "Chokhmat Adam 58:1"),
            ('קיצור שו"ע (סי\' ק"מ סעי\' ג\') - לענין', "Kitzur Shulchan Arukh 140:3"),
            ('בשו"ת חת"ס (או"ח סי\' ק"פ) דייק', "Responsa Chatam Sofer, Orach Chayim 180"),
            ('ילקוט יוסף (קיצור שו"ע סי\' ח\') - לענין',),
            ('נוב"ת (יו"ד סי\' נ"ו) - אם היה', "Noda BiYehudah II, Yoreh Deah 56"),
            ('בנוב"י (יו"ד סי\' נ"ו) כתב',),  # of its two series, which?
            ('והנוב"י (מהדו"ק אה"ע סי\' ס"ב ד"ה ואחר) הביא', "Noda BiYehudah I, Even HaEzer 62"),
            ('נוב"י (תניינא יו"ד סי\' נ"ז) - ואף', "Noda BiYehudah II, Yoreh Deah 57"),
            ('חת"ס (תניינא יו"ד סי\' נ"ז) - ואף',),
        ])

    def test_numberings_a_quotation_must_settle(self):
        self.check([
            ('ח"א (כלל ס"ז סעי\' ה\') - "המנורה שהדליקו בו נר שבת נעשה בסיס לנרות"',
             "Chayyei Adam, Shabbat and Festivals 67:5"),
            ('ח"א (כלל ס"ז סעי\' ה\') - לענין',),
            ('ח"א (כלל ק"ל סעי\' ה\') - לענין', "Chayyei Adam, Shabbat and Festivals 130:5"),
            ('במנחת חינוך (מצוה רנ"א אות י\') אפילו בתולש בידו שער פיאות הראש יהא חייב והביא ראיה מתוספתא', "Minchat Chinukh 251:10"),
            ('במנחת חינוך (מצוה רנ"א אות י\') האריך', "Minchat Chinukh 251"),
        ])

    def test_the_section_of_a_source_commentary(self):
        source = NS(index=NS(title="Pitchei Teshuva on Shulchan Arukh, Yoreh De'ah", base_text_titles=None))
        self.check([('ועיין בט"ז (סי\' קי"ח ס"ק ג) דכתב', "Turei Zahav on Shulchan Arukh, Yoreh De'ah 118:3"),
                    ('ועיין בשו"ת חת"ס (סי\' קי"ח) דכתב',)], source_ref=source)

    def test_other_print_and_what_blocks(self):
        expected = "Siftei Kohen on Shulchan Arukh, Yoreh De'ah 102:8"
        self.check([
            ('כתב הש״ך (יו״ד סי׳ ק״ב ס״ק ח׳) דבכלים', expected),
            ('כתב הש\'\'ך [יו\'\'ד סי\' ק\'\'ב ס\'\'ק ח] דבכלים', expected),
            ('כתב ה<b>ש"ך</b> (יו"ד  סי\'  ק"ב <small>ס"ק ח</small>.) דבכלים', expected),
            ('כתב הש"ך (יו"ד סי\' ק"ב ס"ק ח ע"ש) דבכלים', expected),
            ('כתב הש"ך (יו"ד סי\' ק"ב ס"ק ח דלא כמנהג) דבכלים',),
            ('כתב הש"ך (יו"ד סי\' ק"ב, ואולי ח) דבכלים',),
            ('כתב הש"ך (יו"ד סי\' תתק"ב ס"ק ח) דבכלים',),
            ('כתב הש"ך (יו"ד סי\' ) דבכלים',), ('כתב הש"ך (", \') דבכלים',), ('הש"ך (יו"ד סי\' ק"ב',),
        ])

    def test_the_span_is_the_address(self):
        text = 'כתב הש"ך (עיין יו"ד סי\' ק"ב <b>ס"ק ח</b>, ע"ש) דבכלים'
        self.assertEqual([found for found, _ in self.cites(text)], ['יו"ד סי\' ק"ב <b>ס"ק ח'])

    def test_through_process_batch(self):
        text = '\U0001F600 כתב הש"ך (יו"ד סי\' ק"ב ס"ק ח) וברמב"ם (פ"א מה\' חגיגה) דכל'
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[])])
        units = text.encode("utf-16-le")
        records = lb.process_batch(linker, lb.BookKey("DictaToOtzaria", "x"), [(5, text, None)], lambda *_: None,
                                   context_ref_factory=Ref)[0]
        self.assertEqual([(units[2 * r.start:2 * r.end].decode("utf-16-le"), r.target_ref) for r in records], [
            ('יו"ד סי\' ק"ב ס"ק ח', "Siftei Kohen on Shulchan Arukh, Yoreh De'ah 102:8"),
            ('פ"א מה\' חגיגה', "Mishneh Torah, Festival Offering 1")])


if __name__ == "__main__":
    unittest.main()
