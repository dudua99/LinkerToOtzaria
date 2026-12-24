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
TANAKH = TORAH | {'Joshua', 'I Samuel', 'II Samuel', 'II Kings', 'I Kings', 'Isaiah', 'Jeremiah', 'Esther', 'Psalms'}
BAVLI = {'Berakhot', 'Yoma', 'Megillah', 'Yevamot', 'Chullin', 'Bava Kamma', 'Shabbat', 'Sanhedrin', 'Kiddushin', 'Niddah'}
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

TRACTATE_NAMES = lb._tractate_names  # the tests below stand NAMES in for it


class Ref:
    def __init__(self, text):
        match = re.fullmatch(r"(.+?)(?: (\d+)[ab]?(?::(\d+))?(?:-(\d+))?)?", text)
        title = match[1]
        known = (title in TANAKH or title in BAVLI or title.startswith((
            'Shulchan Arukh, ', 'Tur, ', 'Mishnah', 'Midrash Tehillim', 'Chayyei Adam', 'Jerusalem Talmud ',
            'Mishneh Torah, ', 'Rashi on ', 'Tosafot on ', 'Ran on ', 'Rosh on ')) or any(key.startswith(title + ' ') for key in TEXTS))
        if not known:
            raise type('InputError', (Exception,), {'__module__': 'sefaria.system.exceptions'})(text)
        bavli = title in BAVLI
        self.index = NS(title=title, dependence=None, base_text_titles=[], get_title=lambda _lang: '',
                        categories=['Tanakh', 'Torah' if title in TORAH else 'Writings'] if title in TANAKH
                        else ['Talmud', 'Bavli', 'Seder Moed'] if bavli else [title.split(' ')[0]])
        self.index.nodes = NS(addressTypes=['Talmud' if title.startswith('Ran on ') else 'Integer'])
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


class CutCommentatorTest(OtherWorkCase):
    def test_a_commentator_on_the_code_is_not_the_mishnah(self):
        for text, target, misread in (
                ('ראה מגיד משנה שבת יב ב', 'Mishnah Shabbat 12:2', True), ('והכסף משנה (שבת יב ב)', 'Mishnah Shabbat 12:2', True),
                ('ובלחם <b>משנה שבת יב ב</b>', 'Mishnah Shabbat 12:2', True), ('המגיד משנה (שבת ב. ב.)', 'Shabbat 2a', True),
                ('בדין לחם משנה (שבת קיז ע"ב)', 'Shabbat 117b', False), ('וראה משנה שבת יב ב', 'Mishnah Shabbat 12:2', False),
                ('ושתי הלחם משנה שבת יב ב', 'Mishnah Shabbat 12:2', False), ('מגיד משניות שבת יב ב', 'Mishnah Shabbat 12:2', False)):
            with self.subTest(text=text):
                self.assertEqual(lb.cut_commentator_misread(Ref(target), text, text.index('משני' if 'משני' in text else 'משנה'),
                                                            len(text)), misread)

    def test_the_model_tagged_the_address_alone(self):
        for text, anchor, target, misread in (
                ('(וראה כסף משנה תרומות ג ו)', 'תרומות ג ו', 'Mishnah Terumot 3:6', True),
                ('הכסף משנה (שבת יב ב)', 'שבת יב ב', 'Mishnah Shabbat 12:2', True), ('המגיד משנה (שבת ב. ב.)', 'שבת ב', 'Shabbat 2a', True),
                ('(כסף משנה; תרומות ג ו)', 'תרומות ג ו', 'Mishnah Terumot 3:6', False),
                ('ובכסף משנה (משנה תרומות ג ו)', 'משנה תרומות ג ו', 'Mishnah Terumot 3:6', False),
                ('וכתב בכסף משנה דבגמרא (שבת קיז ע"ב)', 'דבגמרא (שבת קיז ע"ב)', 'Shabbat 117b', False),
                ('כתב הכסף משנה (שבת דף קיז)', 'שבת דף קיז', 'Shabbat 117', False),  # the code has no pages
                ('בדין לחם משנה (שבת קיז ע"ב)', 'שבת קיז', 'Shabbat 117b', False), ('(ראה משנה תרומות ג ו)', 'תרומות ג ו', 'Mishnah Terumot 3:6', False)):
            with self.subTest(text=text):
                at = text.index(anchor)
                self.assertEqual(lb.cut_commentator_misread(Ref(target), text, at, at + len(anchor)), misread)


class SamekhMisprintTest(OtherWorkCase):
    def test_a_final_mem_that_opens_a_numeral(self):
        for text, target, read in (
                ('ברכות ם, ב', 'Berakhot 40b', 'Berakhot 60b'), ('בראשית םו, ה', 'Genesis 46:5', False),
                ('יבמות דף ם"ד ע"א', 'Yevamot 44a', 'Yevamot 64a'), ('ברכות מ, ב', 'Berakhot 40b', None),
                ('הרמב"ם ברכות מ ב', 'Berakhot 40b', None), ('ברכות (ם, ב)', 'Berakhot 41b', None)):
            with self.subTest(text=text):
                ref = lb.samekh_misprint_ref(Ref(target), text, 0, len(text), Ref)
                self.assertEqual(ref and ref.normal(), read)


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
            'ומצאתי להמחבר בתשובתו יו"ד סי\' פ"א שכתב',
            'חי\' הגרי"ז (תמורה לא.), וחזו"א (יו"ד סי\' פ"א).',
            'מהני מעשה. ובחזון איש [יו"ד סי\' פ"א] תמה עליו',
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
            'כמו שכתב כנסת הגדולה בחלק יו"ד סי\' פ"א הגהת הטור',
            'ומרן בית יוסף בחלק יו"ד סי\' פ"א דקדק',
            'ומה שכתבתי בחלק יו"ד סי\' פ"א סעיף ב\' דאסור',
            'ועיין בפתחי תשובה יו"ד סי\' פ"א שהביא',
            'הביאו רבינו ב"י ז"ל בספרו ביו"ד סי\' פ"א וז"ל',
        ):
            anchor = re.search(r'[בו]?יו"ד סי\' פ"א(?: סעיף ב\')?', text).group()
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

    def test_the_name_of_chayyei_adam_in_a_book_on_the_code(self):
        def dropped(text, anchor, book=''):
            start = text.index(anchor)
            return lb.abbreviation_work_misread(NS(), Ref('Chayyei Adam 41'), text, start, start + len(anchor), None, book)
        on_code = 'דור המלקטים על אורח חיים'
        self.assertFalse(dropped('וזאת הברכה – "הח"א מא ד כתב', 'הח"א מא ד'))
        self.assertFalse(dropped('להקל רק בצירוף (ח"א).', 'ח"א', on_code))
        self.assertTrue(dropped('להקל רק בצירוף (ח"א).', 'ח"א'))
        self.assertTrue(dropped('ובשו"ת שב יעקב [ח"א] סימן ל"א', 'ח"א', on_code))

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

    def test_a_chapter_number_is_no_daf(self):
        text = 'למ"ש הר"ן פ"ב דכתובות לחלק'
        with mock.patch.dict(NAMES, {'כתובות': 'Ketubot'}):
            self.assertIs(self.read(text, 'הר"ן פ"ב', 'Ran on Yevamot 82'), False)
            self.assertEqual(self.read(text.replace('הר"ן', 'הרא"ש'), 'הרא"ש פ"ב', 'Rosh on Yevamot 2'),
                             'Rosh on Ketubot 2')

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
    def verse(self, text, anchor, target, source=None, previous=(), older=()):
        start = text.index(anchor)
        found = lb.untitled_verse_ref(NS(), Ref(target), text, start, start + len(anchor), source,
                                      [Ref(r) for r in previous], Ref, [Ref(r) for r in older])
        return found and found.normal()

    def test_a_verse_of_the_chapter_a_book_goes_over(self):
        jubilee, target, older = 'ועתה נאמר בענין היובל בפסוק י כך', 'Leviticus 25:10', ['Leviticus 25:9']
        with mock.patch.object(lb, '_scripture_index', lambda: NS(has_pair=lambda *_pair: False, places=lambda *_pair: ())):
            self.assertIsNone(self.verse(jubilee, 'בפסוק י', target, older=older))
            self.assertIs(self.verse(jubilee, 'בפסוק י', target), False)
            self.assertIs(self.verse(jubilee, 'בפסוק י', target, older=['Leviticus 23:9']), False)
            self.assertIs(self.verse(jubilee, 'בפסוק י', target, Ref('Esther 1:1'), older=older), False)  # a book on Esther
        # Words that may be a verse's stand beside it: it may be theirs, unless it is said to be of the passage.
        with mock.patch.object(lb, '_scripture_index', lambda: NS(has_pair=lambda *_pair: True, places=lambda *_pair: ())):
            for text, expected in ((jubilee, False), ('על הלאו הנאמר קודם לכן [בפסוק י] כך', None),
                                   ('כשהכתוב אומר בהמשך הפרשה, בפסוק י: כך', None)):
                with self.subTest(text=text):
                    self.assertIs(self.verse(text, 'בפסוק י', target, older=older), expected)
            listed = 'בן חכם: ויקרא כה פסוק ט, ופסוק י'
            self.assertIsNone(self.verse(listed, 'ופסוק י', target, Ref('Esther 1:1'), older, older))
            self.assertIs(self.verse(listed.replace('ט, ', 'ט דבר '), 'ופסוק י', target, Ref('Esther 1:1'), older, older), False)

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
        # two words that no other verse 18 has prove it; a pair found everywhere does not
        self.assertIsNone(self.verse('נקרא כאן (פסוק יח) "שבעת כבשים", ואילו', 'פסוק יח', 'Leviticus 23:18'))
        self.assertIs(self.verse('נקרא כאן (פסוק יד) "היום הזה", ואילו', 'פסוק יד', 'Leviticus 23:14'), False)
        self.assertIsNone(self.verse('(ויקרא כג פסוק יח) ואילך', 'ויקרא כג פסוק יח', 'Leviticus 23:18'))

    def test_no_chapter_is_looked_up_where_nothing_is_quoted(self):
        index = lb._skeleton_index_from({'Leviticus': [('Leviticus 23:18', ' '.join(map(
            lb._skeleton_word, TEXTS['Leviticus 23:18'].split())))]})
        with mock.patch.object(lb, '_scripture_index', return_value=index), \
                mock.patch.object(lb, '_tanakh_chapter_exists_by', return_value=False) as looked:
            self.assertIs(self.verse('ועוד (פסוק יח) ואילך הכי', 'פסוק יח', 'Leviticus 23:18'), False)
            looked.assert_not_called()
            self.assertIsNone(self.verse('הכי )פסוק יח) שבעת כבשים', 'פסוק יח', 'Leviticus 23:18'))  # the bracket misprinted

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
        with mock.patch.object(lb, 'tosefta_edition_ref', return_value=None):  # the edition is chosen after it
            self.assertEqual(self.links(text, ('בתוספתא פ"ב', [('NAMED', 'בתוספתא'), ('NUMBERED', 'פ"ב')],
                                               'Tosefta Bava Metzia (Lieberman) 2')),
                             [('בתוספתא פ"ב', 'Tosefta Kiddushin (Lieberman) 2')])


class LineQuotesTest(OtherWorkCase):
    """What the line quotes, away from the address: "שהושמט בקיום דברי ה' [פסוק כח]" in a line that quotes Exodus 14:28."""

    def setUp(self):
        super().setUp()
        verses = {}
        for normal, text in TEXTS.items():
            if normal.rpartition(' ')[0] in TANAKH:
                verses.setdefault(normal.rpartition(' ')[0], []).append((normal, ' '.join(map(lb._skeleton_word, text.split()))))
        index = lb._skeleton_index_from(verses)
        mock.patch.object(lb, '_scripture_index', return_value=index).start()
        pages = {23: 'שלשה גנבים הן הראשון שבכולם גונב דעת הבריות', 24: 'אמר רבי יוחנן הלכה כדברי המכריע',
                 41: 'אמר רבי יוחנן הלכה כדברי המכריע'}
        pages = {at: [lb._page_word(word) for word in text.split()] for at, text in pages.items()}
        mock.patch.object(lb, '_tractate_page_words', lambda _title: (pages, {})).start()
        lb._tractate_dapim.cache_clear()
        self.addCleanup(lb._tractate_dapim.cache_clear)

    def quotes(self, text, target):
        start = text.index('[')
        return lb._line_quotes(Ref(target), text, start, text.index(']') + 1)

    def test_four_words_of_the_place_alone(self):
        for text, target, expected in (
            ('שבעת כבשים תמימם בני שנה, ולכן נאמר בזה הרבה [פסוק יח]', 'Leviticus 23:18', True),
            ('נאמר בזה הרבה [פסוק יח] ולכן הביאו שבעת כבשים תמימם בני שנה', 'Leviticus 23:18', True),
            ('שבעת כבשים תמימם ועוד, ולכן נאמר בזה [פסוק יח]', 'Leviticus 23:18', False),  # three words
            ('שבעת כבשים (עיין) תמימם בני שנה, ולכן נאמר [פסוק יח]', 'Leviticus 23:18', False),  # not across a bracket
            ('שבעת כבשים תמימם בני שנה ' + 'ועוד דברים ' * 80 + '[פסוק יח]', 'Leviticus 23:18', False),  # too far
            ('שבעת כבשים תמימם בני שנה, ולכן נאמר [פסוק יד]', 'Leviticus 23:14', False),
            ('הראשון שבכולם גונב דעת הבריות, ולכן אמרו [י"ב ע"א]', 'Chullin 12a', True),
            ('הראשון שבכולם גונב דעת הבריות, ולכן אמרו [י"ב ע"ב]', 'Chullin 12b', False),
            ('אמר רבי יוחנן הלכה כדברי המכריע, ולכן אמרו [י"ב ע"ב]', 'Chullin 12b', False),  # also on daf 21
        ):
            with self.subTest(text=text[:60], target=target):
                self.assertIs(self.quotes(text, target), expected)

    def test_a_denied_address_that_the_line_quotes_stands(self):
        for quoted, expected in (('הביאו שבעת כבשים תמימם בני שנה', None), ('הביאו כבשים', False)):
            text = f'{quoted}, ולכן נאמר בזה הרבה [פסוק יח] ואילך'
            at = text.index('פסוק')
            with self.subTest(quoted=quoted), mock.patch.object(lb, '_other_work_ref', return_value=False):
                self.assertIs(lb.other_work_ref(NS(), Ref('Leviticus 23:18'), text, at, at + 8, None, 'אחיעזר', [], Ref), expected)

    def test_the_tosefta_whose_chapter_the_line_quotes(self):
        """"ובתוספתא (רפ"ב) תני עלה דהא מתני' ... <words of the chapter>", which may be of either tractate."""
        metzia, kiddushin = 'Tosefta Bava Metzia (Lieberman) 2', 'Tosefta Kiddushin (Lieberman) 2'
        words = 'ובתוספתא (רפ"ב) תני עלה דהא. ואמרו {} בזה'
        for said, candidates, expected in (
            ('התקדשי לי במנה זה ונמצא מנה חסר', (metzia, kiddushin), kiddushin), ('מצא מציאה וקנה בה הרי זו שלו', (metzia, kiddushin), metzia),
            ('הלכה פסוקה', (metzia, kiddushin), None), ('התקדשי לי במנה', (metzia, kiddushin), None),
            ('התקדשי לי במנה זה ונמצא מנה. מצא מציאה וקנה בה', (metzia, kiddushin), None),  # both
            ('התקדשי לי במנה זה ונמצא מנה חסר', (kiddushin,), None), ('התקדשי לי במנה זה ונמצא מנה חסר', ('Berakhot 2', kiddushin), None)):
            text = words.format(said)
            anchor = 'ובתוספתא (רפ"ב)'
            rr = citation(text, anchor, [('NAMED', 'ובתוספתא'), ('NUMBERED', 'רפ"ב')], [Ref(one) for one in candidates])
            with self.subTest(said=said, candidates=candidates):
                found = lb.quoted_tosefta_candidate(rr, text, 0, len(anchor))
                self.assertEqual(found and found.normal(), expected)

    def test_an_untitled_tosefta_that_the_line_quotes(self):
        for said, expected in (('התקדשי לי במנה זה ונמצא מנה חסר', None), ('הלכה פסוקה', False)):
            text = f'ואמרו {said} בזה. וכן הוא בתוספתא פ"ב ע"ש'
            at = text.index('בתוספתא')
            with self.subTest(said=said):
                self.assertIs(lb.untitled_tosefta_ref(Ref('Tosefta Kiddushin (Lieberman) 2'), text, at, at + 12, None, '', Ref), expected)


class PageFourTest(OtherWorkCase):
    PAGES = {
        7: 'לא שנא צמר בפשתים סמוכין מן התורה מנין שנאמר סמוכים לעד לעולם', 8: 'הכנף מין כנף ציצית תכלת',
        141: 'ערל שמלו ולא פרע כאילו לא מל', 142: 'לא ניתנה פריעת מילה לאברהם אבינו', 143: 'משוך צריך שימול',
        **{section: 'אמר רבי יוחנן הלכה כדברי המכריע' for section in range(20, 60)}}

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(lb, '_tractate_names', lambda: {'ב"ב': 'Bava Batra', 'יבמות': 'Yevamot'})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_longer_run_decides_between_equal_words(self):
        for four, other, expected in (((2.0, 1), (2.0, 3), None), ((2.0, 1), (2.0, 2), False), ((2.0, 2), (2.0, 3), False),
                                      ((0, 0), (0, 3), False), ((2.0, 3), (2.0, 1), False)):
            with self.subTest(four=four, other=other), mock.patch.object(
                    lb, '_page_evidence', lambda words, pages, held, section: four if section < 100 else other):
                self.assertEqual(self.read('וכן מוכח יבמות ד\' ע"א', 'יבמות ד\' ע"א'), expected)

    def read(self, text, anchor, target='Yevamot 71'):
        held = lb.collections.Counter()
        pages = {n: [lb._page_word(word) for word in words.split()] for n, words in self.PAGES.items()}
        for words in pages.values():
            held.update(set(words))
        start = text.index(anchor)
        found = lb.page_four_misread(Ref(target), text, start, start + len(anchor), Ref, lambda _t: (pages, held))
        return found and found.normal()

    def test_the_words_beside_it_tell_page_four_from_daf_71(self):
        for text, anchor, expected in (
            ('שהרי אמרינן (יבמות ד\' ע"א) סמוכין מן התורה מנין שנאמר', 'יבמות ד\' ע"א', 'Yevamot 4a'),
            ('סמוכין מן <b>התורה</b> מנין שנאמר [יבמות ד׳ ע״א] וכו\'', 'יבמות ד׳ ע״א', 'Yevamot 4a'),
            ('ילפינן ביבמות (ד\' ע"א) לא ניתנה פריעת מילה לאברהם', 'ביבמות (ד\' ע"א', None),
            ('וכן מוכח [יבמות ד\' ע"א], ובסוכה [ו\' ע"ב]', 'יבמות ד\' ע"א', 'Yevamot 4a'),
            ('וכן מוכח יבמות ד\' ע"א, וגיטין ד\' נ"ח ע"א', 'יבמות ד\' ע"א', None),
            ('וכן מוכח יבמות ד\' ע"א, ובגיטין דף כ\'', 'יבמות ד\' ע"א', False),
            ('וכן מוכח יבמות ד\' ע"א', 'יבמות ד\' ע"א', False),
            ('וכמש"כ תוס\' בב"ב ד\' ל"א, וביבמות ד\' ע"א', 'ביבמות ד\' ע"א', None),  # his "ד'" is "daf"
            ('כדתנן בב"ב ד\' מ"ח, וביבמות ד\' ע"א', 'ביבמות ד\' ע"א', False),  # chapter 4, mishnah 8
            ('עיין בסימן ד\' ל"א, וביבמות ד\' ע"א', 'ביבמות ד\' ע"א', False),
            ('סמוכין מן התורה מנין (יבמות ע"א)', 'יבמות ע"א', None),
            ('סמוכין מן התורה מנין (יבמות דע"א)', 'יבמות דע"א', None),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, anchor), expected)

    def test_the_chapter_named_beside_it_tells_page_four_from_daf_71(self):
        chapters = {'הערל': (70, 84), 'חמש עשרה נשים': (2, 17)}

        def named(lead, ref):
            return tuple(NS(overlaps=lambda page, first=first, last=last: first <= int(re.search(r'\d+', page.normal())[0]) <= last)
                         for name, (first, last) in chapters.items() if lead.endswith('פרק ' + name))
        with mock.patch.object(lb, 'named_chapters', named):
            for text, anchor, expected in (
                    ('וכן מוכח ובפרק הערל (יבמות ד\' ע"א)', 'יבמות ד\' ע"א', None), ('ובפרק הערל (יבמות ד\' ע"א)', 'ובפרק הערל (יבמות ד\' ע"א', None),
                    ('וכן מוכח בפרק חמש עשרה נשים (יבמות ד\' ע"א)', 'יבמות ד\' ע"א', 'Yevamot 4a'),
                    ('וכן מוכח בפרק אחר (יבמות ד\' ע"א)', 'יבמות ד\' ע"א', False)):
                with self.subTest(text=text):
                    self.assertEqual(self.read(text, anchor), expected)

    def test_the_side_of_the_page_cited_before(self):
        def dropped(text, anchor, target):
            start = text.index(anchor)
            return lb.ibid_side_misread(Ref(target), text, start, start + len(anchor))
        with mock.patch.dict(TEXTS, {'Psalms 72': 'יהי שמו לעולם לפני שמש ינון שמו'}):
            self.assertTrue(dropped('גמר\' [שם ע"ב] אמר רב הלכה', 'שם ע"ב', 'Shabbat 72'))
            self.assertTrue(dropped('בגמ\' [שם ע"ב] ואע"ג', 'בגמ\' [שם ע"ב', 'Shabbat 72'))
            self.assertTrue(dropped('(שם ע״ב) ואקדיח מבחוץ', 'שם ע״ב', 'Psalms 72'))
            self.assertFalse(dropped('שנאמר (שם ע"ב) יהי שמו לעולם', 'שם ע"ב', 'Psalms 72'))
            self.assertFalse(dropped('(שבת ע"ב) אמר רב', 'שבת ע"ב', 'Shabbat 72'))

    def test_through_the_batch(self):
        text = 'גמר\' [שם ע"ב] אמר רב הלכה'
        self.assertEqual(self.links(text, ('שם ע"ב', [('IBID', 'שם'), ('NUMBERED', 'ע"ב')], 'Shabbat 72')), [])
        text = 'ואמרינן [שבת ד\' ע"א] אין אומרים, ובסוכה [ו\' ע"ב]'
        with mock.patch.object(lb, '_tractate_page_words', lambda _t: ({}, {})):
            self.assertEqual(self.links(text, ('שבת ד\' ע"א', [('NAMED', 'שבת'), ('NUMBERED', 'ד\' ע"א')], 'Shabbat 71')),
                             [('שבת ד\' ע"א', 'Shabbat 4a')])


class ProseTractateTest(OtherWorkCase):
    NAMES = {'חולין': 'Chullin', 'יומא': 'Yoma', 'מגילה': 'Megillah', 'ברכות': 'Berakhot', 'ע"ז': 'Avodah Zarah', 'שבת': 'Shabbat', 'ב"ק': 'Bava Kamma'}
    WORDS = {'Chullin': 'שלשה גנבים הן הראשון שבכולם גונב דעת הבריות', 'Bava Kamma': 'הגוזל עצים ועשאן כלים משלם כשעת הגזלה'}

    def pages(self, title):
        words = [lb._page_word(word) for word in self.WORDS.get(title, 'אמר מר').split()]
        filler = {n: [lb._page_word('הלכה')] for n in range(1, 60)}
        return {**filler, 187: words}, lb.collections.Counter({**dict.fromkeys(words, 1), lb._page_word('הלכה'): 59})

    def read(self, text, anchor, target='Bava Kamma 94a', parts=()):
        start = text.index(anchor)
        rr = citation(text, anchor, [*parts] or [('NUMBERED', anchor)], [])
        found = lb.prose_tractate_ref(rr, Ref(target), text, start, start + len(anchor), Ref, self.NAMES, self.pages)
        return found and found.normal()

    def test_the_tractate_of_the_sentence_and_not_of_the_citation_before(self):
        for text, expected in (
            ('[ב"ק פ"ז] ומייתי לה בחולין בגיד הנשה [צ"ד א\'] ג\' גנבים הן הראשון שבכולם גונב דעת', 'Chullin 94a'),
            ('ומייתי לה <b>בחולין</b> בגיד הנשה (צ"ד א\') הראשון שבכולם גונב דעת הבריות', 'Chullin 94a'),
            ('וכן מבואר בברכות (צ"ד א\') ועוד', 'Berakhot 94a'),
            ('וכן מבואר בחולין פרק גיד הנשה [צ"ד א\'] ועוד', 'Chullin 94a'),
            # the resolver's page has the words
            ('ואכלו חולין (צ"ד א\') הגוזל עצים ועשאן כלים', None),
            # nothing decides: a common word, or a name that is not plainly the one cited
            ('ולענין מלאכה בשבת (צ"ד א\') ועוד', False),
            ('ואכלו חולין על השלחן (צ"ד א\') ועוד', False),
            ('מה שכתב הר"ן בחולין (צ"ד א\') ועוד', False),  # a page of the Rif
            ('והיה משכיר מעות כל יומא (צ"ד א\') ועוד', None),
            ('בפרק הקורא את המגילה עומד (צ"ד א\') ועוד', 'Megillah 94a'),
            # no tractate in the sentence, its own tractate, or no bracket
            ('בחולין. ועוד שם (צ"ד א\') ועוד', None),
            ('וכן מבואר בב"ק (צ"ד א\') ועוד', None),
            ('וכן מבואר בברכות צ"ד א\' ועוד', None),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, 'צ"ד א\''), expected)

    def test_a_printed_title_or_ibid_is_not_touched(self):
        text = 'וכן מבואר בברכות (צ"ד א\') ועוד'
        self.assertIsNone(self.read(text, 'צ"ד א\'', parts=[('NAMED', 'צ"ד')]))
        self.assertIsNone(self.read(text, 'צ"ד א\'', parts=[('IBID', 'צ"ד')]))
        self.assertIsNone(self.read(text, 'צ"ד א\'', target="Shulchan Arukh, Yoreh De'ah 94"))

    def test_through_the_batch(self):
        text = 'וכן מבואר בברכות (מ"ג ע"א) ועוד'
        with mock.patch.object(lb, '_tractate_page_words', lambda _t: ({}, {})), \
                mock.patch.object(lb, '_tractate_names', lambda: self.NAMES):
            self.assertEqual(self.links(text, ('מ"ג ע"א', [('NUMBERED', 'מ"ג ע"א')], 'Kiddushin 43a')),
                             [('מ"ג ע"א', 'Berakhot 43a')])


class OwnTractateTest(OtherWorkCase):
    NAMES = {'קידושין': 'Kiddushin', 'כתובות': 'Ketubot', 'ב"ק': 'Bava Kamma', 'נדה': 'Niddah', 'שבת': 'Shabbat'}
    WORDS = {'Kiddushin': 'המקדש בשטר שכתבו על דבר האסור בהנאה', 'Bava Kamma': 'המניח את הכד ברשות הרבים ובא אחר ונתקל'}

    def pages(self, title):
        words = [lb._page_word(word) for word in self.WORDS.get(title, 'אמר מר').split()]
        filler = {n: [lb._page_word('הלכה')] for n in range(1, 80)}
        return {**filler, 53: words}, lb.collections.Counter({**dict.fromkeys(words, 1), lb._page_word('הלכה'): 79})

    def read(self, text, anchor, target, book='ציונים והערות ב"ק'):
        start = text.index(anchor)
        found = lb.own_tractate_page(Ref(target), text, start, start + len(anchor), book, Ref, self.NAMES, self.pages)
        return found and found.normal()

    def test_a_bare_page_in_a_book_on_a_tractate(self):
        own = 'כדאמרינן [כ"ז ע"א] המניח את הכד ברשות הרבים'
        for text, target, expected in (
            (own, 'Kiddushin 27a', 'Bava Kamma 27a'),
            (own, 'Bava Kamma 27a', None),
            ('כדאמרינן בקידושין וכן [כ"ז ע"א] המניח את הכד ברשות הרבים', 'Kiddushin 27a', None),
            ('כדאמרינן [כ"ז ע"א] המקדש בשטר שכתבו על דבר', 'Kiddushin 27a', None),
            ('וכן פסק [כ"ז ע"א] להלכה', 'Kiddushin 27a', False),
            # "there" is the tractate cited last in the line, however far; not one cited before another
            ('בפרק [קידושין כ\' ע"א] ' + 'ועוד דברים ' * 30 + 'כדתנן התם [כ"ז ע"א] להלכה', 'Kiddushin 27a', None),
            ('בפרק [קידושין כ\' ע"א] ועוד [כתובות כ\' ע"א] ' + 'ועוד דברים ' * 30 + 'כדתנן התם [כ"ז ע"א] להלכה',
             'Kiddushin 27a', False),
            # an editor's correction and "[שם ...]" are no other source; a bracket is read with the name before it
            ('בפרק [קידושין כ\' ע"א] ' + 'ועוד דברים ' * 30 + '(לו) [לה] (ב) כדתנן התם [כ"ז ע"א] להלכה', 'Kiddushin 27a', None),
            ('בפרק [קידושין כ\' ע"א] ' + 'ועוד דברים ' * 30 + '[שם כ"ב ע"א] כדתנן התם [כ"ז ע"א] להלכה', 'Kiddushin 27a', None),
            ('בפ\' בתרא דקידושין (כ\' ע"א) ' + 'ועוד דברים ' * 30 + 'כדתנן התם [כ"ז ע"א] להלכה', 'Kiddushin 27a', None),
        ):
            with self.subTest(text=text, target=target):
                self.assertEqual(self.read(text, 'כ"ז ע"א', target), expected)
        for book in ('שו"ת חתם סופר', 'תלמוד ירושלמי על נדה', 'משנה ב"ק', None):
            self.assertIsNone(self.read(own, 'כ"ז ע"א', 'Kiddushin 27a', book))
        self.assertEqual(self.read(own, 'כ"ז ע"א', 'Kiddushin 27a', 'קובץ שיטות על ב"ק חלק ב'), 'Bava Kamma 27a')

    def test_a_chapter_of_the_tractate_named_before_it(self):
        chapters = (('Kiddushin', frozenset(), ((NS(overlaps=lambda ref: ref.normal() == 'Kiddushin 27a'), ()),)),)
        with mock.patch.object(lb, '_bavli_chapter_books', lambda: chapters), mock.patch.object(
                lb, '_paren_chapter_table', lambda: {'האשה נקנית': frozenset({('Kiddushin', 0)}), 'המניח': frozenset({('Bava Kamma', 0)})}):
            for name, page, expected in (('האשה נקנית', 'כ"ז ע"א', None), ('המניח', 'כ"ז ע"א', 'Bava Kamma 27a'),
                                         ('האשה נקנית', 'כ"ח ע"א', False)):
                with self.subTest(name=name, page=page):
                    self.assertEqual(self.read(f'והיא משנה בפרק {name} [{page}] המניח את הכד ברשות הרבים', page, {
                        'כ"ז ע"א': 'Kiddushin 27a', 'כ"ח ע"א': 'Kiddushin 28a'}[page]), expected)

    def test_page_seventy_seven_is_no_avodah_zarah(self):
        """"[ע"ז ע"ב]", which the resolver reads as page 72 of Avodah Zarah."""
        def amud(tractate, daf, side, _factory):
            return Ref(f"{tractate} {daf}{'ab'['אב'.index(side)]}")
        zarah = NS(index=NS(title='Avodah Zarah', categories=['Talmud', 'Bavli', 'Seder Nezikin'], dependence=None, base_text_titles=[]))
        for text, side, title, held, expected in (
            ('וכן פסק [ע"ז ע"ב] הכי', 'b', 'ציונים והערות ב"ק', True, 'Bava Kamma 77b'),
            ('וכן פסק [ע"ז ע"א] הכי', 'a', 'ציונים והערות ב"ק', True, 'Bava Kamma 77a'),
            ('וכן פסק [ע"ז ע"ב] הכי', 'b', 'ציונים והערות ב"ק', False, False),  # his tractate is shorter
            ('וכן פסק [ע"ז ע"ב] הכי', 'b', 'שו"ת חתם סופר', True, False),
            ('בפר\' כל הזבחים שנתערבו [ע"ז ע"ב] הכי', 'b', 'ציונים והערות ב"ק', True, False),  # that chapter's
        ):
            zarah.normal = lambda side=side: f"Avodah Zarah {71 + (side == 'b')}"
            at = text.index('ע"ז')
            with self.subTest(text=text, title=title), mock.patch.object(lb, '_amud_ref', amud), \
                    mock.patch.object(lb, 'target_has_text', return_value=held):
                found = lb.own_tractate_page(zarah, text, at, text.index(']'), title, Ref, self.NAMES, self.pages)
                self.assertEqual(found and found.normal(), expected)

    def test_a_writers_page_in_the_chapter_named_before_it(self):
        """"ועי' בפ' יוצא דופן בתוס' דף מ"ד", in a book on another tractate."""
        chapters = (('Kiddushin', frozenset(), ((NS(overlaps=lambda ref: ref.normal() == 'Kiddushin 27a'), ()),)),)
        with mock.patch.object(lb, '_bavli_chapter_books', lambda: chapters), mock.patch.object(
                lb, '_paren_chapter_table', lambda: {'האשה נקנית': frozenset({('Kiddushin', 0)}), 'המניח': frozenset({('Bava Kamma', 0)})}), \
                mock.patch.object(lb, '_pa_ref', lambda name, factory: factory(name)):
            for name, expected in (('האשה נקנית', None), ('המניח', 'Tosafot on Bava Kamma 27a')):
                with self.subTest(name=name):
                    self.assertEqual(self.read(f'ועי\' בפרק {name} בתוס\' דף כ"ז ע"א דמותר', 'בתוס\' דף כ"ז ע"א', 'Tosafot on Kiddushin 27a'), expected)

    def test_a_third_tractate_named_beside_it(self):
        with mock.patch.dict(self.NAMES, {'כלים': 'Kelim'}):
            self.assertEqual(self.read('בענין כלים [כ"ז ע"א] המניח את הכד ברשות', 'כ"ז ע"א', 'Kiddushin 27a'),
                             'Bava Kamma 27a')
            self.assertIs(self.read('כדאמרינן בשבת [כ"ז ע"א] הכד ברשות', 'כ"ז ע"א', 'Kiddushin 27a'), False)

    def test_a_title_without_a_gemara_has_no_pages(self):
        model = NS(Ref=Ref, library=None)
        with mock.patch.dict('sys.modules', {'sefaria': NS(model=model), 'sefaria.model': model}):
            lb._tractate_page_words.cache_clear()
            self.addCleanup(lb._tractate_page_words.cache_clear)
            for title in ('Avot', 'Mishnah Kelim'):  # no such title; a title without dapim
                self.assertEqual(lb._tractate_page_words(title), ({}, {}))

    def test_an_abbreviated_word_is_no_tractate(self):
        books = [NS(title='Mishnah Eruvin', nodes=NS(all_node_titles=lambda _lang: ['משנה עירובין']))]
        model = NS(library=NS(get_indexes_in_category=lambda *_args, **_kw: books))
        with mock.patch.dict('sys.modules', {'sefaria': NS(model=model), 'sefaria.model': model}), \
                mock.patch.object(lb, '_dh_tractate_aliases',
                                  lambda: ({"עי'": 'Eruvin', "עירו'": 'Eruvin', "סנ'": 'Sanhedrin'}, '')):
            TRACTATE_NAMES.cache_clear()
            self.addCleanup(TRACTATE_NAMES.cache_clear)
            self.assertEqual(TRACTATE_NAMES(), {'עירובין': 'Eruvin', "עירו'": 'Eruvin', "סנ'": 'Sanhedrin'})

    def test_a_commentary_page(self):
        for text, anchor, target, expected in (
            ('שי\' רש"י מח: דגם לרבה', 'רש"י מח:', 'Rashi on Kiddushin 48b', 'Rashi on Bava Kamma 48b'),
            ('וכ"כ <b>בתוס\'</b> (דף מ"א) דאף', 'בתוס\'</b> (דף מ"א', 'Tosafot on Kiddushin 41', 'Tosafot on Bava Kamma 41'),
            ('ודברי התוס\' צ"ב דהא', 'התוס\' צ"ב', 'Tosafot on Kiddushin 92', False),
            ('ועיין בתוס\' י"ט שתירץ', 'בתוס\' י"ט', 'Tosafot on Kiddushin 19', False),
            ('בקידושין מז. ורש"י מח: דגם', 'רש"י מח:', 'Rashi on Kiddushin 48b', None),
            ('עי\' שבת מז: ורש"י מח: דגם', 'רש"י מח:', 'Rashi on Kiddushin 48b', False),
            ('פי\' רש"י בע"ב דגם', 'רש"י בע"ב', 'Rashi on Kiddushin 48b', None),
            ('ועי\' חגי\' (מח:) דגם', 'חגי\' (מח:', 'Tosafot on Kiddushin 48b', None),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, anchor, target), expected)
        text = 'ודברי התוס\' צ"ב דהא'  # needs explaining, in any book
        self.assertIs(self.read(text, 'התוס\' צ"ב', 'Tosafot on Kiddushin 92', 'שו"ת חתם סופר'), False)

    def test_through_the_batch(self):
        text = 'כדאמרינן [כ"ז ע"א] המניח את הכד ברשות הרבים'
        with mock.patch.object(lb, '_tractate_page_words', self.pages), \
                mock.patch.object(lb, '_tractate_names', lambda: self.NAMES):
            self.assertEqual(self.links(text, ('כ"ז ע"א', [('NUMBERED', 'כ"ז ע"א')], 'Kiddushin 27a'),
                                        book='קובץ שיטות קמאי על ב"ק'), [('כ"ז ע"א', 'Bava Kamma 27a')])


    def test_the_quotation_may_still_prove_another_tractate(self):
        # "מפרק כל הבשר (ק"ו ע"א) דאמרינן ...": undecided here, so the quotation is asked first.
        text = 'ראייה מפרק כל הבשר (כ"ז ע"א) דאמרינן כי אתא רב דימי'
        cite = ('כ"ז ע"א', [('NUMBERED', 'כ"ז ע"א')], 'Kiddushin 27a')
        with mock.patch.object(lb, '_tractate_page_words', lambda _t: ({}, {})), \
                mock.patch.object(lb, '_tractate_names', lambda: self.NAMES), \
                mock.patch.object(lb, 'quote_untitled_address', lambda _rr: True):
            for proven, expected in ((Ref('Chullin 27a'), [('כ"ז ע"א', 'Chullin 27a')]), (None, [])):
                with self.subTest(proven=proven), mock.patch.object(lb, 'quote_sibling_ref', lambda *_a: proven):
                    self.assertEqual(self.links(text, cite, book='קובץ שיטות קמאי על ב"ק'), expected)

    def test_a_weighed_tractate_is_not_replaced_again(self):
        text = 'כדאמרינן [כ"ז ע"א] המניח את הכד ברשות הרבים'
        with mock.patch.object(lb, '_tractate_page_words', self.pages), \
                mock.patch.object(lb, '_tractate_names', lambda: self.NAMES), \
                mock.patch.object(lb, 'quote_untitled_address', lambda _rr: True), \
                mock.patch.object(lb, '_quote_family', lambda _index: 'bavli'), \
                mock.patch.object(lb, 'quote_sibling_ref', lambda *_a: Ref('Chullin 27a')):
            self.assertEqual(self.links(text, ('כ"ז ע"א', [('NUMBERED', 'כ"ז ע"א')], 'Kiddushin 27a'),
                                        book='קובץ שיטות קמאי על ב"ק'), [('כ"ז ע"א', 'Bava Kamma 27a')])

    def test_a_page_its_own_words_prove_is_never_dropped(self):
        text = 'וכן פסק [כ"ז ע"א] הכי'
        cite = ('כ"ז ע"א', [('NUMBERED', 'כ"ז ע"א')], 'Kiddushin 27a')
        with mock.patch.object(lb, '_tractate_page_words', self.pages), \
                mock.patch.object(lb, '_tractate_names', lambda: self.NAMES):
            for proven, expected in ((False, []), (True, [('כ"ז ע"א', 'Kiddushin 27a')])):
                with self.subTest(proven=proven), mock.patch.object(lb, '_paren_daf_quoted', return_value=proven):
                    self.assertEqual(self.links(text, cite, book='קובץ שיטות קמאי על ב"ק'), expected)

    def test_a_tractate_corrected_by_a_quotation_goes_on(self):
        # "[נ"ז ע"ב] <words of Chullin> ... [נ"ח ע"א]": the second page is of the tractate proved for the first.
        text = 'ראייה (כ"ז ע"א) דאמרינן כי אתא רב דימי ... ועוד (כ"ח ע"א) הכי'
        cites = [(page, [('NUMBERED', page)], target) for page, target in (
            ('כ"ז ע"א', 'Kiddushin 27a'), ('כ"ח ע"א', 'Kiddushin 28a'))]
        with mock.patch.object(lb, '_tractate_page_words', lambda _t: ({}, {})), \
                mock.patch.object(lb, '_tractate_names', lambda: self.NAMES), \
                mock.patch.object(lb, '_quote_family', lambda _index: 'bavli'), \
                mock.patch.object(lb, 'quote_inherits_work', lambda *_a: True), \
                mock.patch.object(lb, 'quoted_at_target', lambda ref, *_a: ref.normal() == 'Chullin 28a' and proven), \
                mock.patch.object(lb, 'quote_same_address', lambda ref, title, _f: Ref(ref.normal().replace(ref.index.title, title))), \
                mock.patch.object(lb, 'quote_sibling_ref', lambda _t, _rr, ref, _f: (
                    Ref('Chullin 27a') if ref.normal() == 'Kiddushin 27a' else None)):
            for proven, second in ((True, [('כ"ח ע"א', 'Chullin 28a')]), (False, [])):
                with self.subTest(proven=proven):
                    self.assertEqual(self.links(text, *cites, book='קובץ שיטות קמאי על ב"ק'), [('כ"ז ע"א', 'Chullin 27a'), *second])

    def test_the_books_own_page_before_a_word_that_is_a_tractates_name(self):
        text = 'משומד לע"ז או מחלל שבתות, דתניא (כ"ז ע"א) המניח את הכד ברשות הרבים'
        rr, start = citation(text, 'כ"ז ע"א', [('NUMBERED', 'כ"ז ע"א')], []), text.index('כ"ז')
        names = {**self.NAMES, 'ע"ז': 'Shabbat'}
        for book, expected in (('קובץ שיטות קמאי על ב"ק', None), (None, False)):
            with self.subTest(book=book):
                self.assertIs(lb.prose_tractate_ref(rr, Ref('Kiddushin 27a'), text, start, start + 7, Ref, names, self.pages,
                                                    book_title=book), expected)

    def test_three_words_of_one_daf_alone(self):
        pages = {1: ['אמר', 'רבא', 'המחה'], 2: ['את', 'חלב', 'וגמע'], 3: ['אמר', 'רבא', 'הכא'], 4: ['כי', 'לא', 'גמע']}
        lb._tractate_dapim.cache_clear()
        self.addCleanup(lb._tractate_dapim.cache_clear)
        with mock.patch.object(lb, '_tractate_page_words', lambda _t: (pages, {})), \
                mock.patch.object(lb, '_page_word', lambda word: word):
            for text, target, expected in (
                ('בתורת חיים (כ"ז) גבי המחה את חלב', 'Chullin 1', True),  # on both sides of the daf
                ('בתורת חיים (כ"ז) את חלב וגמע', 'Chullin 1b', True),
                ('בתורת חיים (כ"ז) את חלב וגמע', 'Chullin 1a', False),  # on the other side of it
                ('בתורת חיים (כ"ז) ובחולין (ל) את חלב וגמע', 'Chullin 1', False),  # of the next citation
                ('בתורת חיים (כ"ז) גבי המחה את חלב', 'Chullin 2a', False),
                ('בתורת חיים (כ"ז) אמר רבא', 'Chullin 1', False),  # two words
                ('את חלב וגמע בתורת חיים (כ"ז)', 'Chullin 1b', True),
                ('את חלב [כ"ז] וגמע', 'Chullin 1', False),  # not adjoining
                ('המחה את חלב (כ"ז)', 'Genesis 1', False),
            ):
                with self.subTest(text=text, target=target):
                    start = text.index('כ"ז')
                    self.assertIs(lb.quoted_on_daf_alone(text, start, start + 4, Ref(target)), expected)

    def test_the_one_daf_of_two_that_is_quoted(self):
        def found(anchor, parts, candidates, quoted):
            rr = citation(anchor, anchor, parts, [Ref(one) for one in candidates])
            with mock.patch.object(lb, 'quoted_on_daf_alone', lambda _c, _s, _e, ref, _stop, **_more: ref.normal() in quoted):
                ref = lb.quoted_daf_candidate(rr, anchor, 0, len(anchor))
            return ref and ref.normal()

        page = 'דף כא ע"ב', [('NUMBERED', 'דף כא ע"ב')]
        both = ['Niddah 21b', 'Shabbat 21b']
        self.assertEqual(found(*page, both, {'Niddah 21b'}), 'Niddah 21b')
        self.assertIsNone(found(*page, both, set()))
        self.assertIsNone(found(*page, both, set(both)))
        self.assertEqual(found('שם (כא ב', [('IBID', 'שם'), ('NUMBERED', 'כא ב')], ['Niddah 21b', 'Shabbat 2b'], {'Niddah 21b'}),
                         'Niddah 21b')
        # The quotation is of the citation before it.
        self.assertIsNone(found('ובפירושו שם', [('IBID', 'שם')], ['Shabbat 94a', 'Shabbat 139a'], {'Shabbat 139a'}))
        self.assertIsNone(found('ש"ס לא', [('NAMED', 'ש"ס'), ('NUMBERED', 'לא')], ['Niddah 25b', 'Shabbat 31a'], {'Niddah 25b'}))

    def test_an_abbreviated_bava_is_no_bare_page(self):
        for anchor in ('ב"ק עב', 'וב"ק עב', '(ב"מ ע"ב', 'ר"ה יז.', 'מ"ק ח:'):
            self.assertIsNone(lb._BARE_PAGE_RE.fullmatch(anchor), anchor)
        for anchor in ('ע"ז ע"א', 'ק"ב ע"א', '[כ"ז ע"ב]', "ד' ע\"ב", 'דף עב'):
            self.assertIsNotNone(lb._BARE_PAGE_RE.fullmatch(anchor), anchor)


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


class ListedNumberTest(OtherWorkCase):
    """The second number of a list: the listed place, False where there is none, None where it is no such number."""

    def read(self, text, anchor, target, kind='IBID', ref_factory=Ref):
        start = text.index(anchor)
        ref = Ref(target)
        found = lb.listed_number_ref(citation(text, anchor, [(kind, anchor)], [ref]), ref, text, start,
                                     start + len(anchor), ref_factory)
        return found and found.normal()

    def test_the_listed_number(self):
        for kind in ('NUMBERED', 'IBID'):  # the model tags "ויח" as a "שם" too
            self.assertEqual(self.read('(ויקרא כג יד ויח)', 'ויח', 'Leviticus 23:14', kind), 'Leviticus 23:18')
        self.assertEqual(self.read('(אסתר א וה)', 'וה', 'Esther 1'), 'Esther 5')

    def test_a_number_the_chapter_does_not_have(self):
        self.assertIs(self.read('(ויקרא כג יד וצט)', 'וצט', 'Leviticus 23:14'), False)

    def test_other_words_stay(self):
        for text, anchor, target in (
            ('(ויקרא כג יד ושם)', 'ושם', 'Leviticus 23:14'), ('(אסתר ה וכו)', 'וכו', 'Esther 5'),
            ('(ויקרא כג יח ויד)', 'ויד', 'Leviticus 23:18'),  # goes back
            ('(ויקרא כג יד ויח)', 'ויח', 'Leviticus 23:32'),  # read from another place than the number before it
            ('(דמאי ב ב וג)', 'וג', 'Mishnah Demai 2'),  # halakhot 2 and 3 of chapter 2
            ('(ברכות כא וכב)', 'וכב', 'Berakhot 21'),
        ):
            with self.subTest(text=text, target=target):
                self.assertIsNone(self.read(text, anchor, target))

    def test_a_failure_that_is_no_missing_place_is_raised(self):
        def broken(_text):
            raise ConnectionError
        with self.assertRaises(ConnectionError):
            self.read('(ויקרא כג יד ויח)', 'ויח', 'Leviticus 23:14', ref_factory=broken)

    def test_the_records_of_a_list(self):
        first = 'ויקרא כג יד', [('NAMED', 'ויקרא'), ('NUMBERED', 'כג'), ('NUMBERED', 'יד')], 'Leviticus 23:14'
        for text, second, expected in (('(ויקרא כג יד ויח)', 'ויח', [('ויח', 'Leviticus 23:18')]), ('(ויקרא כג יד וצט)', 'וצט', [])):
            with self.subTest(text=text):
                self.assertEqual(self.links(text, first, (second, [('IBID', second)], 'Leviticus 23:14')),
                                 [('ויקרא כג יד', 'Leviticus 23:14'), *expected])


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


class PrintedScriptureTest(OtherWorkCase):
    """An address given to a chapter or a verse of Tanakh that its print does not mean."""
    VERSES = {
        'I Samuel 17:4': 'ויצא איש הבנים ממחנות פלשתים גלית שמו מגת',
        'I Samuel 17': 'ויצא איש הבנים ממחנות פלשתים גלית שמו מגת',
        'II Samuel 10': 'וישלח דוד לנחמו ביד עבדיו אל אביו',
        'Exodus 40': 'ויקם משה את המשכן ויתן את אדניו',
        'Genesis 1': 'בראשית ברא אלהים את השמים ואת הארץ',
        'Leviticus 1': 'ויקרא אל משה וידבר יהוה אליו מאהל מועד',
        'Leviticus 15': 'וכי יטהר הזב מזובו וספר לו שבעת ימים',
        'Shemot Rabbah 40': 'ראה קראתי בשם בצלאל', 'Bereshit Rabbah 1': 'אמון פדגוג אמון מכוסה',
        'Bereshit Rabbah 81': 'קום עלה בית אל', 'Bereshit Rabbah 12': 'אלה תולדות השמים בהבראם',
        'Genesis 12': 'לך לך מארצך וממולדתך ומבית אביך',
        'Jeremiah 5:17': 'ואכל קצירך ולחמך יאכלו בניך ובנותיך', 'Jeremiah 17:5': 'ארור הגבר אשר יבטח באדם',
        'I Kings 5:16': 'וישלח שלמה אל חירם לאמר', 'I Kings 16:5': 'ויתר דברי בעשא ואשר עשה וגבורתו',
        'Psalms 80:2': 'רעה ישראל האזינה נהג כצאן יוסף', 'Psalms 2': 'למה רגשו גוים ולאמים יהגו ריק',
        'Psalms 80:14': 'יכרסמנה חזיר מיער וזיז שדי ירענה', 'Psalms 14': 'כי יהוה מחסהו',
        'Psalms 62': 'אך אל אלהים דומיה נפשי', 'Psalms 9:15': 'למען אספרה כל תהלתיך בשערי בת ציון',
        'Psalms 89:15': 'צדק ומשפט מכון כסאך חסד ואמת יקדמו פניך',
        'Genesis 20:8': 'וישכם אבימלך בבקר ויקרא לכל עבדיו', 'Genesis 28': 'ויצא יעקב מבאר שבע וילך חרנה',
        'I Kings 20:7': 'כי שלח אלי לנשי ולבני ולכספי ולזהבי',
    }

    def setUp(self):
        super().setUp()
        mock.patch.dict(TEXTS, self.VERSES).start()

    def read(self, text, anchor, target):
        start = text.index(anchor)
        found = lb.printed_scripture_ref(Ref(target), text, start, start + len(anchor), Ref)
        return found and found.normal()

    def check(self, *cases):
        for text, anchor, target, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.read(text, anchor, target), expected)

    def test_a_gate_is_not_samuel(self):
        self.check(
            ('בס\' ש"ש ש"א פי"ז כתב', 'ש"א פי"ז', 'I Samuel 17', False),
            ('ועיין נפה"ח (ש"ב פ"י) היטב', 'ש"ב פ"י', 'II Samuel 10', False),
            ('ובשערי יושר [ש"א י"ז ד\'] ביאר', 'ש"א י"ז ד\'', 'I Samuel 17:4', False),
            ('כמ"ש לעיל בש"א פי"ז ע"ש', 'בש"א פי"ז', 'I Samuel 17', False),
            ('ויצא איש הבנים ממחנות פלשתים (ש"א פי"ז)', 'ש"א פי"ז', 'I Samuel 17', None),
            ('יתחלל ש"ש בפרהסיא. (ש"א י"ז ד\')', 'ש"א י"ז ד\'', 'I Samuel 17:4', None),
            ('כמו שכתוב (ש"א י"ז)', 'ש"א י"ז', 'I Samuel 17', None))

    def test_the_midrash_named_before_the_book(self):
        self.check(
            ('וברבה שמות פ"מ איתא', 'שמות פ"מ', 'Exodus 40', 'Shemot Rabbah 40'),
            ('במדרש רבה (בראשית פי"ב) איתא', 'בראשית פי"ב', 'Genesis 12', 'Bereshit Rabbah 12'),
            ('במדרש רבה (בראשית פ"א) איתא', 'בראשית פ"א', 'Genesis 1', False),
            ('בת"כ ויקרא פ"א איתא', 'ויקרא פ"א', 'Leviticus 1', False),
            ('בתורת כהנים (ויקרא טו) וכי יטהר', 'ויקרא טו', 'Leviticus 15', None),
            ('בבראשית רבה (בראשית יב) לך לך', 'בראשית יב', 'Genesis 12', None),
            ('אהבה רבה (שמות מ)', 'שמות מ', 'Exodus 40', None),
            ('ויקם משה את המשכן במדרש רבה (שמות מ)', 'שמות מ', 'Exodus 40', None))

    def test_a_chapter_and_a_verse_marked_with_pe(self):
        self.check(
            ('כדכתיב ירמיה י"ז פ"ה', 'ירמיה י"ז פ"ה', 'Jeremiah 5:17', 'Jeremiah 17:5'),
            ('ואכל קצירך ולחמך (ירמיה י"ז פ"ה)', 'ירמיה י"ז פ"ה', 'Jeremiah 5:17', None),
            ('כדכתיב ירמיה פ"ה י"ז', 'ירמיה פ"ה י"ז', 'Jeremiah 5:17', None),
            ('כדכתיב מלכים א\' ט"ז פ"ה', 'מלכים א\' ט"ז פ"ה', 'I Kings 5:16', 'I Kings 16:5'),
            ('כדכתיב מלכים א\' פ"ה ט"ז', 'מלכים א\' פ"ה ט"ז', 'I Kings 5:16', None),
            ('כמו שפירש רש"י ירמיה י"ז פ"ה', 'רש"י ירמיה י"ז פ"ה', 'Rashi on Jeremiah 5:17', 'Rashi on Jeremiah 17:5'))

    def test_psalm_eighty_or_the_word_chapter(self):
        self.check(
            ('רעה ישראל האזינה (תהלים פ\' ב\')', 'תהלים פ\' ב\'', 'Psalms 2', 'Psalms 80:2'),
            ('רעה ישראל האזינה (תהלים פ\' ב\')', 'תהלים פ\' ב\'', 'Psalms 80:2', None),
            ('למה רגשו גוים (תהלים פ\' ב\')', 'תהלים פ\' ב\'', 'Psalms 2', None),
            ('וכמו שנאמר (תהלים פ\' ב\')', 'תהלים פ\' ב\'', 'Psalms 2', False),
            ('וכמו שנאמר (תהלים פ\' ס"ב)', 'תהלים פ\' ס"ב', 'Psalms 62', None))

    def test_the_quotation_after_a_bracket_the_anchor_cuts(self):
        self.check(
            ('ובתהלים (פ\' ב\') רעה ישראל האזינה', 'ובתהלים (פ\' ב\'', 'Psalms 2', 'Psalms 80:2'),
            ('רעה ישראל האזינה [נהג כצאן יוסף] (תהלים פ\' ב\')', 'תהלים פ\' ב\'', 'Psalms 2', 'Psalms 80:2'),
            ('ויחזקאל (כ"ג כ"ד) ומגן - יכרסמנה (תהלים פ\' י"ד)', 'תהלים פ\' י"ד', 'Psalms 14', False))

    def test_a_geresh_inside_a_number(self):
        self.check(
            ('צדק ומשפט (תהלים פט\' טו\')', 'תהלים פט\' טו\'', 'Psalms 9:15', 'Psalms 89:15'),
            ('כמו שנאמר (בראשית כ\'ח)', 'בראשית כ\'ח', 'Genesis 20:8', 'Genesis 28'),
            ('כי שלח אלי לנשי ולבני (מלכים א\' כ\'ז)', 'מלכים א\' כ\'ז', 'I Kings 20:7', None),
            ('כמו שנאמר (בראשית כ\' ח\')', 'בראשית כ\' ח\'', 'Genesis 20:8', None))

    def test_through_the_batch(self):
        part = [('NAMED', 'ירמיה'), ('NUMBERED', 'י"ז'), ('NUMBERED', 'פ"ה')]
        self.assertEqual(self.links('כדכתיב ירמיה י"ז פ"ה ע"ש', ('ירמיה י"ז פ"ה', part, 'Jeremiah 5:17')),
                         [('ירמיה י"ז פ"ה', 'Jeremiah 17:5')])
        self.assertEqual(self.links('בס\' ש"ש ש"א פי"ז כתב',
                                    ('ש"א פי"ז', [('NAMED', 'ש"א'), ('NUMBERED', 'פי"ז')], 'I Samuel 17')), [])
