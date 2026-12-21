"""Addresses the resolver gives to another work than the one printed beside them.

"חת"ס (יו"ד סי' פ"א)" is a responsum, "בפ"ה מ"ב" a mishnah and not II Kings, "בפרק בתרא |
דיבמות" a chapter of Yevamot and not of the tractate cited before, "(ב)" the second item of
a list and not side b. All sentences are library lines, shortened.
"""
import re
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS

TORAH = {'Genesis', 'Exodus', 'Leviticus', 'Numbers', 'Deuteronomy'}
TANAKH = TORAH | {'Joshua', 'II Kings', 'I Kings', 'Isaiah', 'Esther', 'Psalms'}
BAVLI = {'Berakhot', 'Yevamot', 'Bava Kamma', 'Shabbat', 'Sanhedrin', 'Kiddushin', 'Niddah'}
NAMES = {'ברכות': 'Berakhot', 'יבמות': 'Yevamot', 'ב"ק': 'Bava Kamma', 'שבת': 'Shabbat', 'חלה': 'Challah',
         'סנהדרין': 'Sanhedrin', 'קידושין': 'Kiddushin', 'קדושין': 'Kiddushin', 'סוטה': 'Sotah',
         'מגילה': 'Megillah', 'תרומות': 'Terumot', 'נדה': 'Niddah', 'מקואות': 'Mikvaot'}
TEXTS = {
    'Esther 1:12': 'ותמאן המלכה ושתי לבוא בדבר המלך אשר ביד הסריסים',
    'Esther 5:12': 'ויאמר המן אף לא הביאה אסתר המלכה עם המלך אל המשתה',
    'Joshua 14:12': 'ועתה תנה לי את ההר הזה אשר דבר יהוה ביום ההוא',
    'Leviticus 23:14': 'ולחם וקלי וכרמל לא תאכלו עד עצם היום הזה',
    'Leviticus 23:18': 'והקרבתם על הלחם שבעת כבשים תמימם בני שנה',
    'Leviticus 23:32': 'שבת שבתון הוא לכם ועניתם את נפשתיכם בתשעה לחדש בערב',
    'Tosefta Bava Metzia (Lieberman) 2': 'מצא מציאה וקנה בה הרי זו שלו',
    'Tosefta Kiddushin (Lieberman) 2': 'התקדשי לי במנה זה ונמצא מנה חסר דינר אינה מקודשת',
    'Tosefta Sotah (Lieberman) 2': 'היה מגלגל עליה',
}


class Ref:
    def __init__(self, text):
        match = re.fullmatch(r"(.+?)(?: (\d+)(?::(\d+))?(?:-(\d+))?)?", text)
        title = match[1]
        known = (title in TANAKH or title in BAVLI or title.startswith((
            'Shulchan Arukh, ', 'Tur, ', 'Mishnah', 'Midrash Tehillim', 'Chayyei Adam', 'Jerusalem Talmud ',
            'Mishneh Torah, ')) or any(key.startswith(title + ' ') for key in TEXTS))
        if not known:
            raise type('InputError', (Exception,), {'__module__': 'sefaria.system.exceptions'})(text)
        bavli = title in BAVLI
        self.index = NS(title=title, dependence=None, base_text_titles=[], get_title=lambda _lang: '',
                        categories=['Tanakh', 'Torah' if title in TORAH else 'Writings'] if title in TANAKH
                        else ['Talmud', 'Bavli', 'Seder Moed'] if bavli else [title.split(' ')[0]])
        self.sections = [int(n) for n in (match[2], match[3]) if n]
        self.toSections = list(self.sections[:-1]) + [int(match[4])] if match[4] else list(self.sections)
        self.text_ = text

    def normal(self):
        return self.text_

    def is_range(self):
        return False  # chapters of the stand-in library are one address

    def is_talmud(self):
        return self.index.title in BAVLI

    def is_empty(self):
        if self.index.title in TANAKH and len(self.sections) == 2:
            book, (chapter, verse) = self.index.title, self.sections
            chapters = [int(k.rsplit(' ', 1)[1].split(':')[0]) for k in TEXTS if k.startswith(book + ' ')]
            return self.text_ not in TEXTS and not (verse == 1 and chapter <= max(chapters, default=0))
        return False


def fixed(name):
    return lambda normal: tuple(TEXTS.get(normal, '').split())


CHAPTERS = {title: ((Ref(f'{title} 2-13'), frozenset({'פ"ק', 'פרק קמא', 'פ"א'})),
                    (Ref(f'{title} 14-20'), frozenset({'פ"ב', 'פרק שני'})),
                    (Ref(f'{title} 21-30'), frozenset({'פרק בתרא'}))) for title in BAVLI}


class OtherWorkCase(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        self.addCleanup(lb._TARGET_TEXT_CACHE.clear)
        self.addCleanup(mock.patch.stopall)
        for name, value in (('_tanakh_ref_words', fixed('t')), ('_tosefta_words', fixed('s')),
                            ('_tractate_names', lambda: NAMES),
                            ('_book_chapters', lambda title: CHAPTERS.get(title, ()))):
            mock.patch.object(lb, name, side_effect=value).start()

    def links(self, text, *ner, book='אחיעזר חלק ג'):
        """(anchor, target) of one line; ``ner`` is (anchor, parts, target or None) in order."""
        cits = [citation(text, anchor, parts, [Ref(target)] if target else [], failed=target is None)
                for anchor, parts, target in ner]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', book), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=Ref)[0]
        return [(text[r.start:r.end], r.target_ref) for r in records]


def siman(anchor, part, number):
    return anchor, [('NAMED', part), ('NUMBERED', number)]


class ResponsaTest(OtherWorkCase):
    def misread(self, text, anchor, target="Shulchan Arukh, Yoreh De'ah 81"):
        start = text.index(anchor)
        return lb.responsa_code_misread(Ref(target), text, start, start + len(anchor))

    def test_a_responsum_is_not_a_siman_of_the_code(self):
        for text in (
            'ב) <u>חת"ס</u> (יו"ד סי\' פ"א) – אין נראה להמציא היתר',
            'דברי המהרי"ט בחלק יו"ד סי\' פ"א שכתב',
            'ועי\' בדברי חיים ח"ב יו"ד סי\' פ"א ולפענ"ד',
            'וכתב הרב מהרשד"ם ז"ל יו"ד סי\' פ"א וז"ל',
            'ומצאתי בשו"ת זרע אמת חלק יו"ד סי\' פ"א שהאריך',
            'ועיין נודע ביהודה <small>[תניינא חלק יו"ד סי\' פ"א]</small>',
            'והח״ס יו״ד סי׳ פ״א כתב',
        ):
            anchor = re.search(r'יו["״]ד סי[\'׳] פ["״]א', text).group()
            with self.subTest(text=text):
                self.assertTrue(self.misread(text, anchor))

    def test_the_code_and_its_commentators_keep_their_siman(self):
        for text in (
            'כמבואר ביו"ד סי\' פ"א דאסור',
            'וכתב הרמ"א ז"ל יו"ד סי\' פ"א דמותר',
            'והכנסת הגדולה (יו"ד סי\' פ"א) הביא',
            'כמ"ש הבית מאיר יו"ד סי\' פ"א שם',
            'כמו שפסק בשו"ע חלק יו"ד סי\' פ"א דאין',
            'תשובת הרא"ש הובא ביו"ד סי\' פ"א דאסור',
            'מחתנו ח"ס ועיין יו"ד סי\' פ"א דאסור',
            'חת"ס ועיין טור ויו"ד סי\' פ"א דאסור',
        ):
            anchor = re.search(r'[בו]?יו"ד סי\' פ"א', text).group()
            with self.subTest(text=text):
                self.assertFalse(self.misread(text, anchor))

    def test_the_next_siman_of_the_list_is_dropped_with_it(self):
        part, code = "Shulchan Arukh, Yoreh De'ah", 'יו"ד סי\' פ"א'
        text = 'חת"ס (יו"ד סי\' פ"א, סי\' צ"ב), ועיין יו"ד סי\' ק"ג'
        self.assertEqual(self.links(
            text, (code, [('NAMED', 'יו"ד'), ('NUMBERED', 'סי\' פ"א')], f'{part} 81'),
            ('סי\' צ"ב', [('NUMBERED', 'סי\' צ"ב')], f'{part} 92'),
            ('יו"ד סי\' ק"ג', [('NAMED', 'יו"ד'), ('NUMBERED', 'סי\' ק"ג')], f'{part} 103')),
            [('יו"ד סי\' ק"ג', f'{part} 103')])


class AbbreviationTest(OtherWorkCase):
    def misread(self, text, anchor, target, source=None):
        start = text.index(anchor)
        return lb.abbreviation_work_misread(NS(), Ref(target), text, start, start + len(anchor), source)

    def test_abbreviations_of_other_things(self):
        for text, anchor, target in (
            ('אמוראי דלקמן פ\' יוצא דופן [מ"ב, ע"א] גבי', 'מ"ב, ע"א', 'Mishnah Berurah 71'),
            ('ובתשו\' מ"ב סי\' ס"ז העלה', 'מ"ב סי\' ס"ז', 'Mishnah Berurah 67'),
            ('ראיתי לפקפק שמפקפק הנוב"י במ"ב סימן מ"ו לומר', 'במ"ב סימן מ"ו', 'Mishnah Berurah 46'),
            ('ובהדי\' תנן בפ"ה מ"ב גבי אבן', 'בפ"ה מ"ב', 'II Kings 5'),
            ('וכן טבליות (כפט"ו מ״א) ה"נ', 'כפט"ו מ״א', 'I Kings 15'),
            ('(עמ"ש ח"א)', 'ח"א', 'Chayyei Adam'),
            ('במקור ברוך [ח"א ב] נקט', 'ח"א ב', 'Chayyei Adam 2'),
            ('בפרק ד\' מיתות גרסינן', 'בפרק ד\'', 'Leviticus 4'),
            ('יום ב\' בראשית כ"ט בו ר\' אליעזר', 'בראשית כ"ט', 'Genesis 29'),
        ):
            with self.subTest(anchor=anchor):
                self.assertTrue(self.misread(text, anchor, target))

    def test_the_works_themselves_stay(self):
        sa = NS(index=NS(base_text_titles=['Shulchan Arukh, Orach Chayim']))
        for text, anchor, target, source in (
            ('ועיין מ"ב סי\' ע"א ס"ק ב\'', 'מ"ב סי\' ע"א ס"ק ב\'', 'Mishnah Berurah 71:2', None),
            ('וכ"כ המ"ב סימן רל"א דמותר', 'המ"ב סימן רל"א', 'Mishnah Berurah 231', None),
            ('שנאמר (מ"ב ה) ונעמן', 'מ"ב ה', 'II Kings 5', None),
            ('עיין ח"א כלל כ סי\' ד שכתב', 'ח"א כלל כ סי\' ד', 'Chayyei Adam 20', None),
            ('חוזר לתכנת שבת [ח"א]', 'ח"א', 'Chayyei Adam', sa),
            ('בפרק ד\' דלויקרא', 'בפרק ד\'', 'Leviticus 4', None),
            ('שנאמר בראשית כ"ט וירא', 'בראשית כ"ט', 'Genesis 29', None),
        ):
            with self.subTest(anchor=anchor):
                self.assertFalse(self.misread(text, anchor, target, source))

    def test_the_midrash_on_psalms_and_the_yerushalmi_list(self):
        def read(rule, text, anchor, target):
            start = text.index(anchor)
            found = rule(Ref(target), text, start, start + len(anchor), Ref)
            return found and found.normal()
        self.assertEqual(read(lb.midrash_on_book_ref, 'ר\' הונא בשמו מד\' תהלים פ"קו.', 'תהלים פ"קו', 'Psalms 106'),
                         'Midrash Tehillim 106')
        self.assertIsNone(read(lb.midrash_on_book_ref, 'במדרש דרש, תהלים ק"ו הודו', 'תהלים ק"ו', 'Psalms 106'))
        listed = '(ירושלמי פאה א א, וסוטה ט טו), שבח'
        self.assertEqual(read(lb.yerushalmi_list_ref, listed, 'וסוטה ט טו', 'Mishnah Sotah 9:15'),
                         'Jerusalem Talmud Sotah 9:15')
        self.assertIsNone(read(lb.yerushalmi_list_ref, listed.replace(',', ';'), 'וסוטה ט טו', 'Mishnah Sotah 9:15'))

    def test_a_mishnah_number_makes_no_record(self):
        text = 'ובהדי\' תנן בפ"ה מ"ב גבי אבן היוצא'
        self.assertEqual(self.links(text, ('בפ"ה מ"ב', [('NUMBERED', 'בפ"ה'), ('NAMED', 'מ"ב')], 'II Kings 5')), [])


class NamedTractateTest(OtherWorkCase):
    def read(self, text, anchor, target, parts=(('NUMBERED', ''),)):
        start = text.index(anchor)
        found = lb.chapter_of_named_tractate(citation(text, anchor, [('NUMBERED', anchor)], []), Ref(target),
                                             text, start, start + len(anchor), Ref)
        return found and found.normal()

    def test_the_tractate_after_the_anchor_owns_the_chapter(self):
        for text, anchor, target, expected in (
            ('(ב"ק מ\') ועוד ראייתם מפרק בתרא דיבמות', 'מפרק בתרא', 'Bava Kamma 21-30', 'Yevamot 21-30'),
            ('ובירושלמי פ"ג דחלה גבי', 'ובירושלמי פ"ג', 'Jerusalem Talmud Terumot 3', 'Jerusalem Talmud Challah 3'),
            ('והוא משנה בפרק ו\' דמקואות אם היה', 'בפרק ו\'', 'Mishnah Niddah 6', 'Mishnah Mikvaot 6'),
            ('ובפרק קמא</b> דברכות אמרינן', 'ובפרק קמא', 'Shabbat 2-13', 'Berakhot 2-13'),
            ('וכן אמרו בפ״ב דמגילה', 'בפ״ב', 'Mishnah Niddah 2', 'Mishnah Megillah 2'),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, anchor, target), expected)

    def test_the_target_stands(self):
        for text, anchor, target in (
            ('ובפרק קמא דברכות אמרינן', 'ובפרק קמא', 'Berakhot 2-13'),
            ('בפרק קמא דרש רבי', 'בפרק קמא', 'Berakhot 2-13'),
            ('בפרק קמא. דיבמות', 'בפרק קמא', 'Berakhot 2-13'),
            ('בפרק קמא דברכות ובפרק בתרא', 'ובפרק בתרא', 'Berakhot 21-30'),
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.read(text, anchor, target))

    def test_through_the_batch(self):
        text = '(ב"ק מ\') ועוד ראייתם מפרק בתרא דיבמות'
        self.assertEqual(self.links(text, ('מפרק בתרא', [('NUMBERED', 'מפרק בתרא')], 'Bava Kamma 21-30')),
                         [('מפרק בתרא', 'Yevamot 21-30')])


class UntitledAddressTest(OtherWorkCase):
    def verse(self, text, anchor, target, source=None, previous=()):
        start = text.index(anchor)
        found = lb.untitled_verse_ref(NS(), Ref(target), text, start, start + len(anchor), source,
                                      [Ref(r) for r in previous], Ref)
        return found and found.normal()

    def test_an_untitled_verse(self):
        esther, leviticus = Ref('Esther 1:1'), Ref('Leviticus 23:14')
        quoted = 'ואמר "אף לא הביאה אסתר וגו\'" (פסוק יב), כלומר'
        self.assertEqual(self.verse(quoted, 'פסוק יב', 'Joshua 14:12', esther), 'Esther 5:12')
        self.assertIs(self.verse(quoted, 'פסוק יב', 'Joshua 14:12'), False)
        self.assertIsNone(self.verse(quoted, 'פסוק יב', 'Esther 5:12'))
        self.assertIsNone(self.verse('כאמור (פסוק יח) ואילך', 'פסוק יח', 'Leviticus 23:18', leviticus))
        self.assertIsNone(self.verse('ועוד (פסוק יח) ואילך', 'פסוק יח', 'Leviticus 23:18', None, ['Leviticus 23:14']))
        self.assertIs(self.verse('ועוד (פסוק יח) ואילך', 'פסוק יח', 'Leviticus 23:18'), False)
        self.assertIs(self.verse('כאמור (פסוק ט) ואילך', 'פסוק ט', 'Psalms 9'), False)
        self.assertIsNone(self.verse('(ויקרא כג פסוק יח) ואילך', 'ויקרא כג פסוק יח', 'Leviticus 23:18'))

    def tosefta(self, text, anchor, target, book=''):
        start = text.index(anchor)
        found = lb.untitled_tosefta_ref(Ref(target), text, start, start + len(anchor), None, book, Ref)
        return found and found.normal()

    def test_an_untitled_tosefta(self):
        text = 'והכי נמי איתא בתוספתא [פ"ב ה"י] התקדשי לי במנה זה ונמצא מנה חסר'
        anchor, wrong = 'בתוספתא [פ"ב ה"י', 'Tosefta Bava Metzia (Lieberman) 2:10'
        self.assertEqual(self.tosefta(text, anchor, wrong), 'Tosefta Kiddushin (Lieberman) 2:10')
        self.assertIsNone(self.tosefta(text, anchor, 'Tosefta Kiddushin (Lieberman) 2:10'))
        bare, sotah = 'וכן הוא בתוספתא פ"ב ע"ש', 'Tosefta Sotah (Lieberman) 2'
        self.assertIs(self.tosefta(bare, 'בתוספתא פ"ב', sotah), False)
        self.assertIsNone(self.tosefta(bare, 'בתוספתא פ"ב', sotah, 'חידושים על סוטה'))
        self.assertIsNone(self.tosefta('בסוטה (ז.) ' + bare, 'בתוספתא פ"ב', sotah))
        self.assertIsNone(self.tosefta('בתוספתא דסוטה פ"ב', 'בתוספתא דסוטה פ"ב', sotah))

    def test_through_the_batch(self):
        text = 'ואמר "אף לא הביאה אסתר וגו\'" (פסוק יב), כלומר'
        self.assertEqual(self.links(text, ('פסוק יב', [('NUMBERED', 'פסוק יב')], 'Joshua 14:12')), [])
        text = 'והכי נמי איתא בתוספתא פ"ב התקדשי לי במנה זה ונמצא מנה חסר'
        self.assertEqual(self.links(text, ('בתוספתא פ"ב', [('NAMED', 'בתוספתא'), ('NUMBERED', 'פ"ב')],
                                           'Tosefta Bava Metzia (Lieberman) 2')),
                         [('בתוספתא פ"ב', 'Tosefta Kiddushin (Lieberman) 2')])


class BareLetterTest(OtherWorkCase):
    def misread(self, text, anchor, target, kind='NUMBERED'):
        start = text.index(anchor)
        rr = citation(text, anchor, [(kind, anchor)], [])
        return lb.bare_letter_misread(rr, Ref(target), text, start, start + len(anchor))

    def test_list_marks_and_words(self):
        for text, anchor, target in (
            ('(ברכות כא) (ב) השיב רבי', 'ב', 'Berakhot 21'),
            ('מב) אבל במתנה', 'מב', 'Berakhot 2'),
            ('אם (לא) ימות', 'לא', 'Berakhot 31'),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.misread(text, anchor, target), target != 'Berakhot 31')

    def test_addresses_stay(self):
        for text, anchor, target in (
            ('(ברכות כז א וב)', 'וב', 'Berakhot 27'), ('(ברכות יא. יז)', 'יז', 'Berakhot 17'),
            ('(ברכות ב. כב.)', 'כב', 'Berakhot 22'), ('(כב:)', 'כב', 'Berakhot 3'),
        ):
            with self.subTest(text=text):
                self.assertFalse(self.misread(text, anchor, target))

    def test_a_list_mark_leaves_no_record(self):
        text = '(ברכות כא) (ב) השיב רבי'
        self.assertEqual(self.links(text, ('ברכות כא', [('NAMED', 'ברכות'), ('NUMBERED', 'כא')], 'Berakhot 21'),
                                    ('ב', [('NUMBERED', 'ב')], 'Berakhot 21')), [('ברכות כא', 'Berakhot 21')])


class MarkedPortionTest(OtherWorkCase):
    NAMES = {'כי תצא': 'Deuteronomy 21', 'אחרי מות': 'Leviticus 16', 'ויצא': 'Genesis 28'}
    PORTIONS = {'Deuteronomy 21': 'לא תחבול בגד אלמנה וזכרת כי עבד היית', 'Leviticus 16': 'כתנת בד קדש ילבש ומכנסי בד',
                'Genesis 28': 'ויחלום והנה סלם מוצב ארצה וראשו מגיע השמימה'}

    def read(self, text, anchor):
        start = text.index(anchor)
        found = lb.marked_portion_ref(citation(text, anchor, [('NAMED', anchor)], []), text, start,
                                      start + len(anchor), Ref, self.NAMES,
                                      lambda ref: lb.bare_portion_words(self.PORTIONS[ref]))
        return found and (text[found[1]:found[2]], found[0].normal())

    def test_a_quotation_beside_it_links_the_portion(self):
        for text, anchor, expected in (
            ('צוה בפ\' כי תצא לא תחבול בגד אלמנה ותנן', 'בפ\' כי תצא', ('בפ\' כי תצא', 'Deuteronomy 21')),
            ('וכתיב בפרשת אחרי מות כתנת בד קדש ילבש', 'בפרשת אחרי', ('בפרשת אחרי מות', 'Leviticus 16')),
            ('דכתיב ויחלום והנה סולם מוצב ארצה (פ\' ויצא) ופירש', 'פ\' ויצא', ('פ\' ויצא', 'Genesis 28')),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, anchor), expected)

    def test_another_works_section_and_unproven_marks_stay_unlinked(self):
        for text, anchor in (
            ('בספרי פ\' כי תצא לא תחבול בגד אלמנה', 'פ\' כי תצא'),
            ('בקול אליהו פרשת כי תצא שביאר הענין', 'פרשת כי תצא'),
            ('כלי חמדה פר\' כי תצא עמ\' קפ"ח לא תחבול בגד אלמנה', 'פר\' כי תצא'),
            ('יום ד\' לסדר ויצא', 'לסדר ויצא'), ('פרשת הדברים לא תחבול בגד אלמנה', 'פרשת הדברים'),
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.read(text, anchor))

    def test_two_words_of_another_verse(self):
        for text, anchor, target, wrong in (
            ('כי תצא אש ומצאה קוצים', 'כי תצא', 'Deuteronomy 21', True),
            ('ויהי אחרי מות משה עבד', 'אחרי מות', 'Leviticus 16', True),
            ('אחרי מות שני בני אהרן', 'אחרי מות', 'Leviticus 16', False),
            ('כי תצא מחנה על אויביך', 'כי תצא', 'Deuteronomy 21', False),
        ):
            ref = Ref(target)
            ref.toSections = [ref.sections[0] + 2]
            with self.subTest(text=text):
                start = text.index(anchor)
                self.assertEqual(lb.bare_portion_name_misread(ref, text, start, start + len(anchor)), wrong)


if __name__ == '__main__':
    unittest.main()
