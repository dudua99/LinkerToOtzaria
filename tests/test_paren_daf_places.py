"""Printed places of a daf-only bracket: a chapter after "ריש", an editor's corrections, a chapter's
number after its tractate, a commentary's own "פירקין", and a writer's own text on the page."""
import re
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS
from test_fused_daf_7720 import BOOKS, Chapter, DafRef
from test_printed_address_owner import SCRIPTURE, TABLE, WORKS

CHAPTERS = {
    'Shabbat': ((Chapter('Shabbat', 3, 40), frozenset({'פ"ק', 'פרק קמא', 'יציאות השבת'})),
                (Chapter('Shabbat', 40, 72), frozenset({'פ"ב', 'במה מדליקין'})),
                (Chapter('Shabbat', 252, 257), frozenset({'פ"ח', 'מפנין'}))),
    'Ketubot': ((Chapter('Ketubot', 3, 30), frozenset({'פ"ק', 'בתולה נשאת'})),
                (Chapter('Ketubot', 31, 60), frozenset({'פ"ב', 'האשה שנתארמלה'})),
                (Chapter('Ketubot', 61, 90), frozenset({'פ"ג', 'ואלו נערות'}))),
    'Pesachim': ((Chapter('Pesachim', 3, 41), frozenset({'פ"ק', 'אור לארבעה עשר'})),
                 (Chapter('Pesachim', 115, 130), frozenset({'פ"ב', 'תמיד נשחט'}))),
    'Sanhedrin': ((Chapter('Sanhedrin', 3, 35), frozenset({'פ"ק', 'דיני ממונות'})),
                  (Chapter('Sanhedrin', 149, 168), frozenset({'פ"ב', 'הנשרפין'}))),
}
CHAPTERED = tuple((title, aliases, CHAPTERS.get(title, chapters)) for title, aliases, chapters in BOOKS)


class Case(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        lb._TARGET_TEXT_CACHE.clear()
        for cached in (lb._fused_daf_books, lb._paren_daf_pattern, lb._paren_chapter_table, lb._writer_daf_tractate,
                       lb._paren_tractate_name_re, lb._pa_tractate_names, lb._pa_scripture_words):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)
        mock.patch.object(lb, '_bavli_chapter_books', return_value=CHAPTERED).start()
        chapters = {title: chapters for title, _, chapters in CHAPTERED}
        mock.patch.object(lb, '_book_chapters', side_effect=lambda title: chapters.get(title, ())).start()

    def cites(self, text, title='אחיעזר חלק ג'):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.paren_daf_citations(text, [], DafRef, source_title=title)]


class PlaceTest(Case):
    def each(self, cases, **kwargs):
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual([target for _, target in self.cites(text, **kwargs)], expected)

    def test_a_chapter_after_its_beginning_or_end(self):
        self.each((
            ('וכן מוכח בריש האשה שנתארמלה [דף ט"ז ע"ב] דאמר', ['Ketubot 16b']),
            ('כי ההיא דסוף במה מדליקין (דף ל"ה:) דתניא', ['Shabbat 35b']),
            ('כדאיתא שלהי במה מדליקין (דף ל"ה)', ['Shabbat 35']),
            ('וכן מוכח בריש האשה שנתארמלה [דף ק\' ע"ב] דאמר', []),  # the daf is in another chapter
            ('וכן מוכח בסוף הסוגיא (דף ל"ה:) דתניא', []),
            ('פירש רש"י בריש האשה שנתארמלה [דף ט"ז ע"ב] דאמר', []),
        ))

    def test_a_letter_the_editor_adds(self):
        self.each((
            ('אחד יבנה כו\' ו[ב]שבת [דף מ"ו ע"ב] אחד', ['Shabbat 46b']),
            ('דבר [ב]שבת [דף מ"ו ע"ב] אחד', ['Shabbat 46b']),
            ('ואנא שבת [דף מ"ו ע"ב] אחד', []),  # no prefix at all
            ('ויליף בריש האשה שנתארמלה [ט"ז ע"ב] (שהוא) [ש]מקום', ['Ketubot 16b']),
            ('ויליף בריש האשה שנתארמלה [ט"ז ע"ב] [י"ז] מקום', []),  # a corrected page
        ))

    def test_marks_that_print_nothing_change_nothing(self):
        for text in ('בשבת (דף מו.)', 'בשבת (דף מ\u05b7ו.)', 'בשבת (דף מו.</b>)', 'בשבת (<b>דף מו.</b>)', 'בשבת (דף <b>מו.</b>)',
                     'בשבת \u200f(דף \u200eמו.)', 'בשבת\u00ad (דף מו.)', 'בשבת&rlm; (דף מו.)'):
            line = f'איתא {text} דאמר'
            with self.subTest(text=text):
                self.assertEqual([target for _, target in self.cites(line)], ['Shabbat 46a'])
                [(start, end, open_at, tractate, _, _)] = lb.printed_bracket_sites(line, DafRef)
                self.assertEqual((line[open_at], line[end - 1], tractate), ('(', ')', 'Shabbat'))
        self.each((('איתא בשבת <sup class="footnote-marker">(מו)</sup> דאמר', []),  # a note's mark
                   ('איתא בשבת (דף מ’) דאמר', ['Shabbat 40'])))

    def test_the_printed_forms_of_a_chapters_name(self):
        self.each((
            ('דאמרינן בפ\' תמיד נשחט (ס"ב:) טמא', ['Pesachim 62b']),  # not the tractate Tamid
            ('דאמרינן בפרק אלו נערות (דף מ\') הכי', ['Ketubot 40']),
            ('דאמרינן בפרק אלו הן הנשרפין [ע"ז ע"ב] הכי', ['Sanhedrin 77b']),
            ('דאמרינן פרק האשה שנתארמלה, [ט"ז ע"א] הכי', ['Ketubot 16a']),
            ('דאמרינן בפרק האשה שנתארמלה או שנתגרשה [ט"ז ע"א] הכי', ['Ketubot 16a']),
            ('דאמרינן בפרק האשה שנתארמלה בתוספות (דף ט"ז ע"א)', []),
            ('דאמרינן לעיל בפרק האשה שנתארמלה (דף ט"ז ע"א) הכי', ['Ketubot 16a']),
            ('כמו שפירש רש"י לעיל בפרק האשה שנתארמלה (דף ט"ז ע"א) הכי', []),
            ('הביא הרא"ש ראיה מהא דאמרינן בפ"ק דשבת (ג:) ובפרק האשה שנתארמלה (ט"ז ע"א) הכי', ['Shabbat 3b', 'Ketubot 16a']),
            ('פ"ק דשבת <small>(דף י"ב)</small> ובפרק האשה שנתארמלה <small>(דף ט"ז)</small>', ['Shabbat 12', 'Ketubot 16']),
        ))

    def test_a_dalet_is_the_word_daf_or_the_number_four(self):
        """"(ד' ב')" is daf 4b or "דף ב'": without a quotation, "ריש" or the writer's own way it is not linked."""
        text = "וכן הוא בשבת (ד' ב') כיצד הרגל"
        on = lambda *pages: mock.patch.object(
            lb, '_paren_daf_quoted', side_effect=lambda content, start, end, ref, stop: ref.normal() in pages)
        for pages, expected in (((), []), (('Shabbat 2',), ['Shabbat 2']), (('Shabbat 4b',), ['Shabbat 4b']),
                                (('Shabbat 2', 'Shabbat 4b'), [])):
            with self.subTest(pages=pages), on(*pages):
                self.assertEqual([target for _, target in self.cites(text)], expected)
        with on():
            self.assertEqual([target for _, target in self.cites("כדאמרינן בריש שבת (ד' ב') הכי")], ['Shabbat 2'])
            self.assertEqual([target for _, target in self.cites("כדאמרינן בשבת (ד' ג') הכי")], ['Shabbat 3'])

    def test_a_page_in_running_words_without_its_word_needs_the_talmuds_words(self):
        """otzaria#8136: "בכתובות ע"ט שאני בהמה דאיכא עורה" is that page by its words; a number alone may be a chapter."""
        for text, target in (
            ('וכן אמרו בכתובות ע"ט שאני בהמה דאיכא עורה', 'Ketubot 79'),
            ("כדאיתא בשבת ט' הלכתא", 'Shabbat 9'),
            ('כדאיתא בשבת לא ע"א הלכתא', 'Shabbat 31a'),
        ):
            with self.subTest(text=text):
                with mock.patch.object(lb, '_paren_daf_quoted', return_value=False):
                    self.assertEqual(self.cites(text), [])
                with mock.patch.object(lb, '_paren_daf_quoted', return_value=True):
                    self.assertEqual([found for _, found in self.cites(text)], [target])
        with mock.patch.object(lb, '_paren_daf_quoted', return_value=False):  # a printed amud is a page
            self.assertEqual([found for _, found in self.cites('דהא דכתובות ע"ט ע"ב שאני בהמה')], ['Ketubot 79b'])
            self.assertEqual(self.cites('כתבו התוס\' כתובות ע"ט ע"ב שאני בהמה'), [])
        with mock.patch.object(lb, '_paren_daf_quoted', return_value=True):
            for text in ('ועיין בכתובות של זהב', 'ובשבת לא יעשה מלאכה', 'ובשבת לא. ועוד', 'רש"י בכתובות ע"ט שאני',
                         'בכתובות קצ"ט שאני', 'בכתובות פרק ע"ט'):
                with self.subTest(text=text):
                    self.assertEqual(self.cites(text), [])

    def test_the_way_the_line_prints_its_other_pages(self):
        """A writer whose side is a bare letter means daf 4b by "ד' ב'"; whose "ד'" is the word "דף" means daf 2."""
        for other, daf in (('סוכה (מ"ג א\')', 4), ('תוס\' סוכה מ"ג א\' ד"ה אינהו', 4), ('תוס\' סוכה מ"ג א\' בד"ה אינהו', 4), ('סוכה (ד\' א\')', 4),
                           ('סוכה (ד\' מ"ג ע"א)', 2), ('סוכה מ"ג א\' דהכי', None), ('פרק מ"ג א\' ד"ה אינהו', None),
                           ('סוכה (ד\' ב\')', None), ('ועוד', None)):
            with self.subTest(other=other):
                self.assertEqual(lb._daf_four_b_custom(f"וכן הוא בשבת (ד' ב') כיצד {other}", ''), daf)

    def test_the_words_around_a_dalet_speak_of_one_of_the_two_pages(self):
        text = "וכן הוא בשבת (ד' ב') כיצד הרגל"
        for two, four, expected in (((21, 2), (2, 1), ['Shabbat 2']), ((2, 1), (16, 4), ['Shabbat 4b']),
                                    ((9, 2), (5, 2), []), ((18, 1), (4, 1), [])):
            weights = lambda content, start, end, tractates, target, *_: [two if target['daf'] == 2 else four]
            with self.subTest(two=two, four=four), mock.patch.object(lb, '_paren_daf_quoted', return_value=False), \
                    mock.patch.object(lb, '_page_weights', side_effect=weights):
                self.assertEqual([target for _, target in self.cites(text)], expected)

    def test_a_record_opens_at_the_page_printed_in_it(self):
        mock.patch.object(lb, 'target_has_text', side_effect=lambda ref: ref.normal() != 'Shabbat 159b').start()
        names = {'שבת': 'Shabbat', 'ב"מ': 'Bava Metzia', 'ב"ק': 'Bava Kamma', 'בבא קמא': 'Bava Kamma', 'סוטה': 'Sotah',
                 'יבמות': 'Yevamot', 'סנהדרין': 'Sanhedrin', 'ע"ז': 'Avodah Zarah', 'ברכות': 'Berakhot', 'סנה"ד': 'Sanhedrin'}
        for anchor, ref, expected in (
                ('פ"ב דשבת [י"ט, ע"א', 'Shabbat 59b', 'Shabbat 19a'),
                ('פ״ב דשבת [<b>י״ט</b>, ע״א]', 'Shabbat 59b', 'Shabbat 19a'),
                ("שבת ד' ל\"ז, ע\"ב", 'Shabbat 22b', 'Shabbat 37b'),
                ('שבת (דף ע"א ע"א)', 'Shabbat 4a', 'Shabbat 71a'),
                ("ד' ס\"ז, ע\"א", 'Shabbat 37a', False),  # whose page is not printed
                ('שבת [י"ט, ע"א', 'Shabbat 19a', None),
                ("שבת ד' ע\"א", 'Shabbat 71a', None),  # daf 4 or 71
                ("שבת (ד' ע\"א)", 'Shabbat 71a', None),
                ('שבת דף ע"ב', 'Shabbat 72', None),
                ('שבת (דף י"ט ע"א - כ\' ע"ב)', 'Shabbat 21a', None),
                ('שבת [ב, מב:', 'Shabbat 43a', None),
                # The side as a bare letter, the tractate abbreviated, the word "דף" as one letter.
                ("שבת פ\"ב דף ל\"ט ב'", 'Shabbat 80b', 'Shabbat 39b'),
                ('ב"מ פ"ג דף ל"ט ב', 'Bava Metzia 80b', 'Bava Metzia 39b'),
                ("יבמות פ\"ד דל\"ו א'", 'Yevamot 77b', 'Yevamot 36a'),
                ("ביבמות שם (מ\"ז א'", 'Yevamot 97a', 'Yevamot 47a'),
                ("במס' סוטה פ' ב' (יט, א", 'Sotah 29b', 'Sotah 19a'),
                ('סנהדרין פרק זה בורר (לא, א', 'Sanhedrin 29a', 'Sanhedrin 31a'),
                # "שם" goes on with the tractate cited before it, when it has such a page.
                ("שם ד' פ\"ט ב'", 'Sanhedrin 48b', 'Sanhedrin 89b'),
                ('שם סד א', 'Berakhot 48b', 'Berakhot 64a'),
                ('שם קנט ב', 'Shabbat 110a', False),
                ('שם שם ט ב', 'Chullin 62b', None),
                # The side stands apart from the daf.
                ('שבת (דע"ב)', 'Shabbat 72', None),
                ('שבת דף קכ"א', 'Shabbat 121', None),
                ('שבת (בע"ב)', 'Shabbat 4', None),  # on its second side
                ('שבת סע"ב', 'Shabbat 60b', None),
                # Not one page, or not the page of the record.
                ("שבת ד' א' ב'", 'Shabbat 4', None),
                ("ב\"ק ד' ב א'", 'Bava Kamma 4b', None),
                ('סוטה ג ב (דף ב ב', 'Sotah 3b', None),
                ('שבת דף י"ז (ע"א ב', 'Shabbat 17b', None),
                ('בגמ\' (ע"ז ב', 'Avodah Zarah 2', None),
                ('בבא קמא ע"א', 'Bava Kamma 71', None),
                ("שם ע' א'", 'Yevamot 23a', None),
                ("ברכות מ, סנה\"ד עב, ב", 'Berakhot 41a', None)):
            with self.subTest(anchor=anchor, ref=ref):
                text = f'כדאיתא {anchor} ועוד'
                start = text.index(anchor)
                found = lb.printed_page_ref(DafRef(ref), text, start, start + len(anchor), DafRef, names)
                self.assertEqual(found and found.normal(), expected)

    def test_the_printed_side_of_a_right_daf(self):
        """LinkerToOtzaria#46: a right daf at the other side is not the page printed, unless its own words are there."""
        mock.patch.object(lb, 'target_has_text', return_value=True).start()
        names = {'שבת': 'Shabbat', 'כתובות': 'Ketubot'}

        def read(text, anchor, ref, quoted=()):
            start = text.index(anchor)
            with mock.patch.object(lb, '_paren_daf_quoted', side_effect=lambda c, s, e, r, stop: r.normal() in quoted):
                found = lb.whole_page_ref(DafRef(ref), text, start, start + len(anchor), None, DafRef, names)
            return found and found.normal()

        for text, anchor, ref, expected in (
                ('הנה (שבת לא ע"א) ועוד', 'שבת לא ע"א', 'Shabbat 31b', 'Shabbat 31a'),
                ('הנה (שבת לא.) ועוד', 'שבת לא.', 'Shabbat 31b', 'Shabbat 31a'),
                ('הנה (שבת לא:) ועוד', 'שבת לא:', 'Shabbat 31a', 'Shabbat 31b'),
                ('הנה (שבת דף לא עמוד א) ועוד', 'שבת דף לא עמוד א', 'Shabbat 31b', 'Shabbat 31a'),
                ('הנה בשבת ל"א ע"ב ועוד', 'בשבת ל"א ע"ב', 'Shabbat 31a', 'Shabbat 31b'),
                ('פסק (כתובות שם יט.) דהלוה', 'כתובות שם יט.', 'Ketubot 19b', 'Ketubot 19a'),
                ('ותנן (כתובות מב. נא.) אין', 'כתובות מב. נא.', 'Ketubot 51b', 'Ketubot 51a'),
                # Both sides are printed, or the whole daf is linked, or the side is right.
                ('עיין (שבת דף לא. - לא:) ועוד', 'שבת דף לא. - לא:', 'Shabbat 31a', None),
                ('עיין (שבת דף לא. - לא:) ועוד', 'שבת דף לא. - לא:', 'Shabbat 31b', None),
                ('הנה (שבת לא ע"א) ועוד', 'שבת לא ע"א', 'Shabbat 31', None),
                ('הנה (שבת לא ע"א) ועוד', 'שבת לא ע"א', 'Shabbat 31a', None),
                # "ב"מ ע"ה ב'", "(מנחות ז' א' ב') ... (שם ז' ב')": the whole daf was linked where side b alone is printed.
                ("הנה (שבת ע\"ה ב') ועוד", "שבת ע\"ה ב'", 'Shabbat 75', 'Shabbat 75b'),
                ("הנה (שם ז' ב') ועוד", "שם ז' ב'", 'Shabbat 7', 'Shabbat 7b'),
                ('הנה (שבת לא ע"ב) ועוד', 'שבת לא ע"ב', 'Shabbat 31', 'Shabbat 31b'),
                *((f'הנה (שבת {whole}) ועוד', f'שבת {whole}', 'Shabbat 31', None) for whole in (
                    "ל\"א א'—ב'", 'לא א–ב', "ל\"א א' ב'", 'לא. - לא ב', 'לא א - לא ב', 'לא:', 'לא', "ל\"א")),
                # "ב"מ כא. ב": the stop parts the daf from its side.
                ('הנה (שבת לא. ב) ועוד', 'שבת לא. ב', 'Shabbat 31b', None),
                ("הנה (שבת ל\"א. ב') ועוד", "שבת ל\"א. ב'", 'Shabbat 31b', None),
                ('הנה (שבת לא. ב) ועוד', 'שבת לא. ב', 'Shabbat 31a', None),
                ('הנה (שבת לא ע"א. ב\') ועוד', 'שבת לא ע"א. ב\'', 'Shabbat 31b', 'Shabbat 31a'),
                # "ל"א א' ב'": both sides are the whole daf; 31a opens where it begins.
                *((f'הנה (שבת {both}) ועוד', f'שבת {both}', f'Shabbat 31{side}', 'Shabbat 31' if side == 'b' else None)
                  for both in ("ל\"א א' ב'", 'לא א, ב', 'לא א וב', 'לא א,ב', 'לא ע"א, ב\'', 'לא., ב') for side in 'ab'),
                # The period may end the sentence.
                ('כדאיתא בשבת לא. ועוד', 'בשבת לא.', 'Shabbat 31b', None)):
            with self.subTest(text=text, ref=ref):
                self.assertEqual(read(text, anchor, ref), expected)
        # "ראש השנה (טז. ב) למה תוקעין": the words beside it are on side a, so "ב" was no side.
        self.assertEqual(read('הנה (שבת לא. ב) ועוד', 'שבת לא. ב', 'Shabbat 31b', quoted=('Shabbat 31a',)), 'Shabbat 31a')
        self.assertIsNone(read('הנה (שבת לא. ב) ועוד', 'שבת לא. ב', 'Shabbat 31b', quoted=('Shabbat 31a', 'Shabbat 31b')))
        # The whole daf stays where the words beside "ב" are on side a alone.
        self.assertIsNone(read("הנה (שבת ע\"ה ב') ועוד", "שבת ע\"ה ב'", 'Shabbat 75', quoted=('Shabbat 75a',)))
        self.assertEqual(read("הנה (שבת ע\"ה ב') ועוד", "שבת ע\"ה ב'", 'Shabbat 75', quoted=('Shabbat 75a', 'Shabbat 75b')), 'Shabbat 75b')
        # "במשנה סוף מס' ב"ב (דף קעה ב)": the mishnah that opens on 175a and goes on to 175b is linked whole.
        def passage(text):
            return NS(normal=lambda: text, index=NS(title='Shabbat', categories=['Talmud', 'Bavli']))
        for side in ('לא ע"א', 'לא ע"ב'):
            line = f'במשנה (שבת {side}) ועוד'
            with mock.patch.object(lb, '_paren_daf_quoted', return_value=False), mock.patch.object(lb, '_bavli_tractate_itself', return_value=True):
                self.assertIsNone(lb.whole_page_ref(passage('Shabbat 31a:10-31b:5'), line, line.index('שבת'), line.index(')'), None, DafRef, names))
        self.assertIsNone(read('הנה (שבת לא ע"א) ועוד', 'שבת לא ע"א', 'Shabbat 31b', quoted=('Shabbat 31b',)))
        self.assertEqual(read('הנה (שבת לא ע"א) ועוד', 'שבת לא ע"א', 'Shabbat 31b', quoted=('Shabbat 31a', 'Shabbat 31b')),
                         'Shabbat 31a')

    def test_a_whole_page_is_never_added_to_the_place_before_it(self):
        """The number of a printed page was counted from the citation before it, or from the chapter beside it."""
        def page(text):  # "Tosafot on Shabbat 41a" too
            work, on, gemara = text.rpartition(' on ')
            ref = DafRef(gemara)
            ref.index.title, ref.value = work + on + ref.index.title, work + on + ref.value
            if on:
                ref.index.dependence, ref.index.base_text_titles = 'Commentary', [ref.index.title[len(work + on):]]
            return ref

        mock.patch.object(lb, 'target_has_text', return_value=True).start()
        quoted = mock.patch.object(lb, '_paren_daf_quoted', return_value=False).start()
        names = {'שבת': 'Shabbat', 'ב"ק': 'Bava Kamma', 'ב"מ': 'Bava Metzia', 'יבמות': 'Yevamot', 'סנהדרין': 'Sanhedrin',
                 'ע"ז': 'Avodah Zarah', 'ברכות': 'Berakhot', 'כתובות': 'Ketubot', 'הפרה': 'Parah'}

        def read(anchor, ref):
            text = f'כדאיתא {anchor} ועוד'
            start = text.index(anchor)
            found = lb.whole_page_ref(page(ref), text, start, start + len(anchor), None, page, names)
            return found and found.normal()

        for anchor, ref, expected in (
                # "שם" beside it, before or after.
                ('שם (יבמות מו א', 'Yevamot 68a', 'Yevamot 46a'),
                ("ביבמות מ\"ו א' שם", 'Yevamot 79a', 'Yevamot 46a'),
                ('שם דף מ"ו סע"ב', 'Yevamot 79a', 'Yevamot 46b'),
                # The chapter beside it.
                ('כתובות פ"ה דף נט ב', 'Ketubot 101b', 'Ketubot 59b'),
                ('פ"ה דכתובות דנ"ט סע"א', 'Ketubot 101b', 'Ketubot 59a'),
                ('ביבמות פ"ט ב\'. שם', 'Yevamot 104b', 'Yevamot 89b'),
                # A bracket opens inside the record; two addresses are never read as one.
                ('בגמרא (שבת פ"ג דף מ"ו ב', 'Shabbat 87b', 'Shabbat 46b'),
                ('בשבת (פ"ג דף מ"ו ב', 'Shabbat 87b', 'Shabbat 46b'),
                ('ב)פ"ב דיבמות [כ"ג ע"א', 'Yevamot 44a', 'Yevamot 23a'),
                ('(שבת ב.) (נ"ג ע"ב)', 'Shabbat 54b', 'Shabbat 2a'),
                ('(שבת ב.) (נ"ג ע"ב)', 'Shabbat 53b', None),
                # A commentary on the page.
                ('תוס\' שבת קמא. בסופו', 'Tosafot on Shabbat 19b', 'Tosafot on Shabbat 141a'),
                # The tractate printed beside the page.
                ('בסנהדרין שם (כ"ח ע"א', 'Yevamot 30a', 'Sanhedrin 28a'),
                ('פ"ק דסנהדרין דף ז.', 'Tosafot on Yevamot 7a', 'Tosafot on Sanhedrin 7a'),
                ('ע"ז עד ב', 'Sanhedrin 77', 'Avodah Zarah 74b'),
                # A page of an unknown tractate, or of a volume.
                ('נ"ט ע"ב', 'Yevamot 79a', False),
                ('שם ר"פ ד [ב, מב:', 'Yevamot 43a', False),
                ('נ"ב א\' יבמות דף ע"ט', 'Yevamot 104b', False),
                # It opens at a page it prints, or prints none.
                ('יבמות מו א', 'Yevamot 46a', None),
                ('יבמות מ"ו, מ"ז א\'', 'Yevamot 46', None),
                ('יבמות פרק ב\' א\'', 'Yevamot 20a', None),
                ('יבמות פ"ב.', 'Yevamot 20a', None),
                ('כתובות קע"א', 'Ketubot 102a', None),
                ('ב"מ דף פ"ט ק"ג ע"א', 'Bava Metzia 89a', None),
                ('שבת (בע"ב)', 'Shabbat 4', None),
                ('שם ע"ב:', 'Shabbat 4b', None),
                # Two tractates, and a chapter's name that is a tractate's too.
                ('יבמות מו א, ברכות ח א', 'Yevamot 79a', None),
                ('בפ\' ב"מ (כג.', 'Shabbat 23a', None),
                ('בהפרה (דף נג.', 'Bava Kamma 53a', None)):
            with self.subTest(anchor=anchor, ref=ref):
                self.assertEqual(read(anchor, ref), expected)
        # The quoted words place a page that nothing beside it names.
        quoted.return_value = True
        self.assertEqual(read('נ"ט ע"ב', 'Yevamot 79a'), 'Yevamot 59b')

    def test_the_resolvers_whole_daf_two(self):
        """Sefaria reads "ביצה ד' ב'" as the whole daf 2."""
        mock.patch.object(lb, '_paren_daf_quoted', return_value=False).start()
        mock.patch.object(lb, 'target_has_text', return_value=True).start()

        def read(text, anchor, ref='Shabbat 2', book='תורה תמימה על התורה'):
            start = text.index(anchor)
            found = lb.daf_four_b_ref(DafRef(ref), text, start, start + len(anchor), None, DafRef,
                                      source_title=book, unknown='unknown')
            return getattr(found, 'normal', lambda: found)()
        for text, anchor, expected in (  # a book that prints the side as a bare letter
                ("כדאיתא שבת ד' ב' ועוד", "שבת ד' ב'", 'Shabbat 4b'),
                ("כדאיתא (שבת ד׳ ב׳) ועוד", "שבת ד׳ ב׳", 'Shabbat 4b'),
                ("כדאיתא בריש שבת (ד' ב') ועוד", "שבת (ד' ב'", 'Shabbat 2'),
                ("כדאיתא שבת (ד' ב) ועוד", "שבת (ד' ב", 'Shabbat 4b'),
                ("כדאיתא שבת ד' ב' ע\"א ועוד", "שבת ד' ב'", None),  # daf 2, side 1
                ("כדאיתא שבת ד' ב' וג' ועוד", "שבת ד' ב'", None),  # pages 2 and 3
                ("כדאיתא שבת דף ב' ועוד", "שבת דף ב'", None)):
            with self.subTest(text=text):
                self.assertEqual(read(text, anchor), expected)
        self.assertIsNone(read("כדאיתא שבת ד' ג' ועוד", "שבת ד' ג'", 'Shabbat 3'))
        # In another book only the other pages of the line can show it.
        for other, expected in (("(כ\"ב ב')", 'Shabbat 4b'), ("דף ח' א', ועוד", 'Shabbat 4b'), ('(כ"ב ע"ב)', 'unknown'),
                                ("(סי' ח' ב')", 'unknown'), ("(א' ב')", 'unknown'), ("ח' א' דברים", 'unknown'),
                                ("(ח' ב') (ד' כז)", 'Shabbat 2')):
            with self.subTest(other=other):
                self.assertEqual(read(f"כדאיתא שבת ד' ב' ועיין {other} ועוד", "שבת ד' ב'", book='ספר'), expected)
        self.assertEqual(read("כדאיתא בריש שבת (ד' ב') ועוד", "שבת (ד' ב'", book='ספר'), 'Shabbat 2')
        # A line whose other pages print "ד'" for "דף".
        for other, expected in (('ד\' כ"ב ע"ב', 2), ("(ד' כז)", 2), ("(ד' ל')", 2),
                                ('ד\' ג\' ע"ב', 2), ('(דף עב)', 2), ('(דף ע"ב ע"א)', '4b'),
                                ("ד' על ד' אמות", '4b'), ("ד' אבות", '4b'), ('כ"ד ב\'', '4b')):
            with self.subTest(other=other):
                self.assertEqual(read(f"כדאיתא שבת ד' ב' ועיין {other} ועוד", "שבת ד' ב'"), f'Shabbat {expected}')

    def test_an_editors_corrections(self):
        self.each((
            ('דאמרינן פ\'[רק] קמא דשבת (דף ג:) הכי', ['Shabbat 3b']),
            ('דאמרינן (בשבת) [בכתובות] [דף ט"ז ע"א] הכי', ['Ketubot 16a']),
            ('דאמרינן [פרק האשה שנתארמלה] (דף ט"ז.) הכי', ['Ketubot 16a']),
            ('דאמרינן בפרק האשה (שנתאלמנה) שנתארמלה [ט"ז ע"א] הכי', ['Ketubot 16a']),
        ))
        for text in ('בשבת [ס\'] (דף ג:)', 'א[ב]ג] [[ד] (', '[' * 50, 'פ\'[רק', '[דף ס] בשבת'):
            with self.subTest(text=text):
                self.assertEqual(len(lb._paren_daf_view(text)), len(text))
        self.assertEqual(lb._paren_daf_view('שבת [דף ס] [ס\']'), 'שבת [דף ס] [ס\']')

    def test_an_editors_chapter_name(self):
        """"[בפרק האשה שנתארמלה] (דף ט"ז:)": a name is no address of its own; "[בפרק ב']" is."""
        self.assertEqual(self.cites('וראייתי מדתנן [בפרק האשה שנתארמלה] [ט"ז ע"א] חתן')[0][1], 'Ketubot 16a')
        self.assertEqual(self.cites('וראייתי מדתנן [בפרק במה מדליקין] (דף ל"ה:) דתניא')[0][1], 'Shabbat 35b')  # "במה" is no 47
        self.assertEqual(lb._paren_daf_view('שבת [בפרק ב\'] דבר'), 'שבת [בפרק ב\'] דבר')

    def test_the_gemaras_rule_is_no_writer(self):
        """"כדקימ"ל בקדושין פ"א [ל"ב א']"."""
        for word in ('כדקימ"ל', 'וכדקימ"ל', 'דקימ"ל', 'וקימ"ל'):
            with self.subTest(word=word):
                self.assertEqual([target for _, target in self.cites(f'הוי רובא, {word} בכתובות (דף ז.) וכן')], ['Ketubot 7a'])

    def test_a_chapters_number(self):
        self.each((
            ('כדאמרינן פ"ב דשבת (דף ל:) הכי', ['Shabbat 30b']),
            ('כדאמרינן סופ"ק דשבת (דף י"ט:) הכי', ['Shabbat 19b']),
            ('כדאמרינן פ"ק דשבת (דף ל:) הכי', []),
            ('כדאמרינן בכתובות פ"ב [ט"ז ע"א] הכי', ['Ketubot 16a']),
            ('כדאמרינן במס\' כתובות פרק קמא (דף ג:) הכי', ['Ketubot 3b']),
            ('כדאמרינן בכתובות פרק בתרא (דף מ:) הכי', ['Ketubot 40b']),
            ('כדאמרינן בכתובות פ"ק [ט"ז ע"א] הכי', []),
            ('כדאמרינן בפ"ב [ט"ז ע"א] הכי', []),  # no tractate is known
            ('הרשב"א בכתובות פ"ב [ט"ז ע"א] הכי', []),
        ))

    def test_a_construct_before_the_tractate_is_the_talmuds(self):
        self.each((
            ('כאדמון ורבנן דכתובות (דף ז.)', ['Ketubot 7a']),
            ('ועיין בטרקלין דכתובות (דף ז.)', []),  # perhaps a book
            ('ומספקא להו כמבואר בד\' בכתובות (דף ז.) גבי הא', []),  # in the writers' words
            ('ויש ראיה לדבריהם מכתובות (דף ז.) גבי הא', ['Ketubot 7a']),
            ('ועיין מאירי (פ"ק דכתובות [דף ז.]) גבי הא', []),
            ('ובגמרא (פ"ק דכתובות [דף ז.]) גבי הא', ['Ketubot 7a']),
            ('דמפרש ר"ת הא דא"ר יוחנן בסוף כתובות (דף מ:) הכי', ['Ketubot 40b']),
            ('הקשה על הרמב"ם מסוגיא דכתובות (דף ז.) דמסיק', ['Ketubot 7a']),
            ('ופירש רש"י בסוגיא דכתובות (דף ז.) דמסיק', []),  # Rashi there
            ('כדאיתא בכתובות (דף ז.) ופירש רש"י', ['Ketubot 7a']),  # the Gemara, then Rashi on it
            ('כדאיתא בכתובות (דף ז.) פירש רש"י', []),
        ))

    def test_a_commentarys_own_chapter(self):
        own = 'חידושי פלוני על כתובות'
        with mock.patch.object(lb, '_commented_bavli_tractate', side_effect=lambda title, _: 'Ketubot' if title.endswith('כתובות') else None):
            self.each((
                ('כדאמרינן בריש פירקין (דף ט"ז:) הכי', ['Ketubot 16b']),
                ('כדאמר בהאי פירקין [דף ט"ז ע"א] הכי', ['Ketubot 16a']),
                ('כדאמרינן בפרק קמא דמכילתין (ד\' ג\') הכי', ['Ketubot 3']),
                ('כדאמרינן בפרק קמא דמכילתין (ד\' ב\') הכי', []),  # 4b or 2
                ('כדאמרינן בריש מכילתין (ד\' ב\') הכי', ['Ketubot 2']),
                ('כדאמרינן בפ"ק (ד\' ג ע"ב) הכי', ['Ketubot 3b']),
                ('כדאמרינן בפ"ק (דף ט"ז:) הכי', []),
                ('כדמשמע התם בריש פירקין (דף ט"ז:) הכי', []),
                ('ובשבת תנן הכי ואמרינן בריש פירקין (דף ט"ז:) הכי', []),
                ('פירש רש"י בריש פירקין (דף ט"ז:) הכי', []),
            ), title=own)
            # An anthology brings passages on other tractates: only their words prove the page.
            self.each((('כדאמרינן בריש פירקין (דף ט"ז:) הכי', []),), title='קובץ שיטות קמאי על כתובות')
            with mock.patch.object(lb, '_paren_daf_quoted', return_value=True):
                self.each((('כדאמרינן בריש פירקין (דף ט"ז:) הכי', ['Ketubot 16b']),), title='קובץ שיטות קמאי על כתובות')
            self.each((('כדאמרינן בריש פירקין (דף ט"ז:) הכי', []),))


# (work, amud index) -> the headings of its comments there; a page not listed has one plain comment.
HEADINGS = {('Tosafot on Ketubot', 14): ('שליח קידושין אינו נאמן', 'כדרב כהנא אמר'), ('Rashi on Ketubot', 14): ('שלא ברצון', 'תנא קמא'),
            ('Tosafot on Ketubot', 13): ('איתמר נמי הכי',)}
NODE = NS(addressTypes=['Talmud'], sectionNames=['Daf'])


class PageRef:
    """A page of the Talmud, or of a commentary laid out by its pages, with the comments on it."""
    index_node = NODE

    def __init__(self, text):
        match = re.fullmatch(r'(?:(\w+) on )?(.+?) (\d+)([ab])?', text)
        if match is None:
            raise ValueError(text)
        page = DafRef(f'{match[2]} {match[3]}{match[4] or ""}')
        self.base, self.sections, self.toSections = match[2], page.sections, page.toSections
        title = f'{match[1]} on {match[2]}' if match[1] else match[2]
        self.index = NS(title=title, categories=page.index.categories, dependence='Commentary' if match[1] else None,
                        base_text_titles=[match[2]] if match[1] else [])
        self.value = text

    def normal(self):
        return self.value

    def is_empty(self):
        return False

    def is_range(self):
        return False

    def is_talmud(self):
        return True

    def all_segment_refs(self):
        found = []
        for n, heading in enumerate(HEADINGS.get((self.index.title, self.sections[0]), ('דבר אחר',)), 1):
            segment = PageRef(self.value)
            segment.sections = segment.toSections = [self.sections[0], n]
            segment.value, segment.heading = f'{self.value}:{n}', heading
            found.append(segment)
        return found

    def text(self, _lang):
        return NS(as_string=lambda: self.heading)


class DroppedCitationTest(Case):
    """A reading that a rule drops does not hide the page printed there, unless that page itself was refused."""

    def links(self, text, anchor, target):
        cits = [citation(text, anchor, [('NAMED', anchor)], [DafRef(target)])]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'x'), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=DafRef)[0]
        return [(text[r.start:r.end], r.target_ref) for r in records]

    def setUp(self):
        super().setUp()
        mock.patch.object(lb, 'target_has_text', return_value=True).start()

    def test_a_dropped_reading(self):
        text, anchor, page = 'כדאמרינן בכתובות (דף ז.) דאין', 'בכתובות (דף ז.', [('בכתובות (דף ז.)', 'Ketubot 7a')]
        for rule in ('hundred_note_misread', 'other_work_ref'):
            with self.subTest(rule=rule), mock.patch.object(lb, rule, return_value=False):
                self.assertEqual(self.links(text, anchor, 'Sotah 7a'), page)
        with mock.patch.object(lb, 'is_implausible_citation_target', return_value=True):
            self.assertEqual(self.links(text, anchor, 'Sotah 7a'), page)
            self.assertEqual(self.links('וראיתי בכתובות (ז) דאין', 'בכתובות (ז', 'Sotah 7a'), [])  # read by no pass

    def test_an_editor_who_names_the_tractate(self):
        """"[בשבועות] (מ"א, ב)" that the resolver read in another book."""
        for text, expected in (('וראיתי [בשבת] (מ"א, ב) אבל הכא', [('בשבת] (מ"א, ב)', 'Shabbat 41b')]),
                               ('וראיתי בשבת (מ"א, ב) אבל הכא', [])):  # it may be the day
            anchor = text[text.index('בשבת'):text.index(')')]
            with self.subTest(text=text), mock.patch.object(lb, '_qe_holds_run', return_value=False):
                self.assertEqual(self.links(text, anchor, 'Sotah 7b'), expected)

    def test_a_refused_page(self):
        text, anchor = 'וראיתי בכתובות (דף ז.) דאין', 'בכתובות (דף ז.'
        with mock.patch.object(lb, 'printed_tractate_decision', return_value='drop'):
            self.assertEqual(self.links(text, anchor, 'Sotah 7a'), [])
        with mock.patch.object(lb, 'daf_four_b_ref', return_value=False):
            self.assertEqual(self.links("כדאמרינן בכתובות (ד' ב') דאין", "בכתובות (ד' ב'", 'Ketubot 2'), [])


class PlacedChapter(Chapter):
    """A chapter as Sefaria gives it: a Ref over its amudim."""
    dependence, categories, base_text_titles = None, ['Talmud', 'Bavli', 'Seder Moed'], []

    def __init__(self, title, first, last):
        super().__init__(title, first, last)
        self.index, self.sections, self.toSections = NS(title=title, **{name: getattr(self, name) for name in (
            'dependence', 'categories', 'base_text_titles')}), [first], [last]

    def normal(self):
        amud = lambda n: f'{(n + 1) // 2}{"a" if n % 2 else "b"}'
        return f'{self.title} {amud(self.first)}-{amud(self.last)}'

    def is_empty(self):
        return False

    is_talmud = is_range = lambda self: True


class ChapterRecordTest(Case):
    """A record on a whole chapter whose printed words go on: a longer name, or the page."""
    NAMES = {
        'Gittin': (('הזורק', 3, 17), ('המביא תניין', 18, 40)),
        'Shabbat': (('כל כתבי', 3, 40), ('כל כתבי הקדש', 41, 72), ('יום טוב שחל', 73, 90)),
        'Ketubot': (('בתולה נשאת', 3, 30), ('האשה שנתארמלה', 31, 60), ('שני דייני גזירות', 61, 90)),
        'Chullin': (('השוחט', 3, 52), ('הכל שוחטין', 53, 84)),
        'Sanhedrin': (('דיני ממונות', 3, 35), ('השוחט והמעלה', 36, 60)),
        'Bava Kamma': (('כיצד', 3, 20),),
        'Bava Metzia': (('כיצד הרגל', 3, 20),),
        'Kiddushin': (('כיצד הרגל', 3, 20),),
        'Sotah': (('יום טוב', 3, 20),),
    }

    def setUp(self):
        super().setUp()
        self.books = tuple((title, aliases, tuple(
            (PlacedChapter(title, first, last), frozenset({name})) for name, first, last in self.NAMES.get(title, ())))
            for title, aliases, _ in BOOKS)
        mock.patch.object(lb, '_bavli_chapter_books', return_value=self.books).start()
        mock.patch.object(lb, '_book_chapters', side_effect={title: c for title, _, c in self.books}.get).start()
        mock.patch.object(lb, '_tractate_names', return_value={
            alias: title for title, aliases, _ in self.books for alias in aliases}).start()
        mock.patch.object(lb, 'target_has_text', return_value=True).start()
        lb._chapter_full_names.cache_clear()
        self.addCleanup(lb._chapter_full_names.cache_clear)

    def place(self, text, anchor, target):
        start = text.index(anchor)
        found = lb.completed_chapter_name(text, start, start + len(anchor), target)
        return found and (found[0] if found[0] == 'drop' else found[0].normal(), text[found[1]:found[2]])

    def test_a_name_that_goes_on(self):
        for text, anchor, target, expected in (
            ("כדאיתא בפ' השוחט והמעלה דאמר", "בפ' השוחט", 'Chullin 2a:1-26b:3', ('Sanhedrin 18b-30b', "בפ' השוחט והמעלה")),
            ("כדאיתא בפ' <b>השוחט</b> והמעלה דאמר", 'השוחט', 'Chullin 2a:1-26b:3', ('Sanhedrin 18b-30b', 'השוחט</b> והמעלה')),
            ('כתובות פרק שני דייני גזירות אמר', 'כתובות פרק שני', 'Ketubot 16a:1-30b:3',
             ('Ketubot 31a-45b', 'כתובות פרק שני דייני גזירות')),
            ("בפ' השוחט והמעלה תנן", "בפ' השוחט", 'Mishnah Chullin 1', ('Sanhedrin 18b-30b', "בפ' השוחט והמעלה")),
            ("תוס' פ' השוחט והמעלה תנן", "תוס' פ' השוחט", 'Tosafot on Chullin 2a:1:1-26b:3:2', ('drop', "תוס' פ' השוחט")),
            ("ירושלמי כתובות פ' שני דייני גזירות", "ירושלמי כתובות פ' שני", 'Jerusalem Talmud Ketubot 2:1:1-10:8',
             ('drop', "ירושלמי כתובות פ' שני")),
            ("בפ' כיצד הרגל מועדת", "בפ' כיצד", 'Bava Kamma 2a-10b', ('drop', "בפ' כיצד")),  # two chapters
        ):
            with self.subTest(text=text):
                self.assertEqual(self.place(text, anchor, target), expected)

    def test_a_name_that_does_not(self):
        for text, anchor, target in (
            ("כדאיתא בפ' השוחט והמוכר דאמר", "בפ' השוחט", 'Chullin 2a:1-26b:3'),
            ("כדאיתא בפ' השוחט, והמעלה דאמר", "בפ' השוחט", 'Chullin 2a:1-26b:3'),
            ("כדאיתא בפ' השוחט והמעלה דאמר", "בפ' השוחט", 'Sanhedrin 18b:4-30b:2'),  # that chapter already
            ("כדאיתא בפ' השוחט והמעלה דאמר", "בפ' השוחט", 'Mishnah Sanhedrin 2'),
            ("תוס' פ' השוחט והמעלה תנן", "תוס' פ' השוחט", 'Tosafot on Sanhedrin 18b:1:1-30b:3:2'),
            ("ירושלמי פ' שני דייני גזירות", "ירושלמי פ' שני", 'Jerusalem Talmud Ketubot 3:1:1-10:8'),
            ("סוטה פרק יום טוב שחל להיות בשבת", "סוטה פרק יום טוב", 'Sotah 2a:1-10b:3'),  # its tractate is printed
            ("כדאיתא התם השוחט והמעלה דאמר", "השוחט", 'Chullin 2a:1-26b:3'),  # not said to be a chapter
        ):
            with self.subTest(text=text, target=target):
                self.assertIsNone(self.place(text, anchor, target))

    def links(self, text, *cited):
        """The records of a line with the model's citations [(anchor, Ref or None when it failed, ambiguous)]."""
        cits = []
        for anchor, ref, *ambiguous in cited:
            cits.append(citation(text, anchor, [('NAMED', anchor)], [ref] if ref is not None else []))
            cits[-1].is_ambiguous, cits[-1].resolution_failed = bool(ambiguous), ref is None
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'x'), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=DafRef)[0]
        units = text.encode('utf-16-le')
        return sorted((units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref) for r in records)

    def test_through_the_batch(self):
        chapter = PlacedChapter('Chullin', 3, 52)
        for text, expected in (
            ("\U0001F600 בפ' השוחט והמעלה דאמר", [("בפ' השוחט והמעלה", 'Sanhedrin 18b-30b')]),
            ("\U0001F600 בפ' השוחט והמעלה [כ' ע\"א] דאמר", [("בפ' השוחט והמעלה [כ' ע\"א]", 'Sanhedrin 20a')]),
            ("\U0001F600 בפ' השוחט [כ' ע\"א] דאמר", [("בפ' השוחט [כ' ע\"א]", 'Chullin 20a')]),
            ("\U0001F600 בפ' השוחט דאמר", [("בפ' השוחט", 'Chullin 2a-26b')]),
            ("\U0001F600 בפ' השוחט, ובשבת [כ' ע\"א] דאמר", [("בפ' השוחט", 'Chullin 2a-26b'), ("ובשבת [כ' ע\"א]", 'Shabbat 20a')]),
            ("\U0001F600 בפ' השוחט [סימן כ'] דאמר", [("בפ' השוחט", 'Chullin 2a-26b')]),
            ("\U0001F600 בפ' כיצד הרגל דאמר", []),
        ):
            anchor = re.match(r".*?(בפ' [א-ת]+)", text)[1]
            with self.subTest(text=text):
                self.assertEqual(self.links(text, (anchor, chapter)), expected)

    def test_the_page_was_tagged_by_itself(self):
        chapter, text = PlacedChapter('Chullin', 3, 52), "כדאמרינן בפ' השוחט [כ' ע\"א] דאמר"
        anchor, page = "בפ' השוחט", "כ' ע\"א"
        whole = [("בפ' השוחט [כ' ע\"א]", 'Chullin 20a')]
        self.assertEqual(self.links(text, (anchor, chapter), (page, None)), whole)
        self.assertEqual(self.links(text, (anchor, chapter), (page, DafRef('Sotah 20a'), True)), whole)
        self.assertEqual(self.links(text, (anchor, chapter), (page, DafRef('Chullin 20a'))),
                         [(anchor, 'Chullin 2a-26b'), (page, 'Chullin 20a')])


class WriterTest(Case):
    def setUp(self):
        super().setUp()
        mock.patch.object(lb, '_pa_commentaries', return_value=(TABLE, WORKS, SCRIPTURE)).start()
        mock.patch.object(lb, 'target_has_text', return_value=True).start()
        mock.patch.object(lb, '_bavli_tractate_itself',
                          side_effect=lambda index: [index.title] if index is not None and not index.dependence else []).start()

    def owned(self, text, taken=()):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.writer_daf_citations(text, taken, PageRef)]

    def test_a_writers_page(self):
        for text, expected in (
            ('כתבו התוס\' בכתובות (דף ז.) דאין', [('בכתובות (דף ז.)', 'Tosafot on Ketubot 7a')]),
            ('כתבו התוס\' בכתובות (דף ז) דאין', [('בכתובות (דף ז)', 'Tosafot on Ketubot 7')]),
            ('כתבו התוס׳ בכתובות [ז׳ ע״א] דאין', [('בכתובות [ז׳ ע״א]', 'Tosafot on Ketubot 7a')]),
            ('ועיין ה<b>ריטב"א</b> כתובות  <small>(ז ע"ב)</small> דאין', [('כתובות  <small>(ז ע"ב)', 'Ritva on Ketubot 7b')]),
            ('ופירש"י במס\' שבת (סג.). ומה', [('במס\' שבת (סג.)', 'Rashi on Shabbat 63a')]),
            ('כתבו התוס\' בפ"ק דכתובות (דף ז:) דאין', [('דכתובות (דף ז:)', 'Tosafot on Ketubot 7b')]),
            ('כתבו התוס\' בפ"ב דכתובות (דף ז:) דאין', []),  # the chapter does not hold the page
            ('כתבו התוס\' בפרק האשה שנתארמלה (דף כ:) דאין', [('בפרק האשה שנתארמלה (דף כ:)', 'Tosafot on Ketubot 20b')]),
            ('כתבו התוס\' בפרק האשה שנתארמלה (דף מ:) דאין', []),
            ('רש"י ותוס\' כתובות (דף ז.) דאין', []),  # two writers
            ('הקשו התוס\' מהא דתנן בכתובות (דף ז.) דאין', []),  # the Gemara's page
            ('כדאמרינן בכתובות (דף ז.) דאין', []),
            ('הקשו התוס\' מכתובות (דף ז.) דאין', []),  # from the Gemara
            ('ובתוס\' שם כתבו דבכתובות (דף ז.) יליף', []),
            ('היה קשה לרש"י דבכתובות (דף ז.) קתני', []),  # what the Gemara says there
            ('היה קשה לתוס\' דכתובות (דף ז.) מה', [('דכתובות (דף ז.)', 'Tosafot on Ketubot 7a')]),
            ('פירש רש"י ז"ל ובמס\' כתובות (דף ז.) אוקימנא', []),
            ('מוכח מהתוס\' דכתובות (דף ז.) דאין', [('דכתובות (דף ז.)', 'Tosafot on Ketubot 7a')]),
            ('וכתבו התוס\' מציעא (דף ז.) דאין', [('מציעא (דף ז.)', 'Tosafot on Bava Metzia 7a')]),  # no "from"
            ('פירש"י כאן ובכתובות (דף ז.) דאין', [('ובכתובות (דף ז.)', 'Rashi on Ketubot 7a')]),
            ('פירש"י כאן ובכתובות (דף ז.) תנן', []),
            ('כמו שכתבתי בכתובות (דף ז.) דאין', []),
            ('עמש"כ בס"ד בכתובות (דף ז.) דאין', []),
            ('כתב הרי"ף בכתובות (דף ז.) דאין', []),  # his own pages
            ('כתבו התוס\' בכתובות (ז) דאין', []),  # perhaps a note's mark
            ('כתבו התוס\' בכתובות (דף ש.) דאין', []),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.owned(text), expected)

    def test_a_heading_narrows_the_page(self):
        for text, expected in (
            ('כתבו התוס\' בכתובות (דף ז ע"ב ד"ה כדרב כהנא) דאין', 'Tosafot on Ketubot 7b:2'),
            ('כתבו התוס\' בכתובות (דף ז ע"ב) ד"ה כדרב כהנא דאין', 'Tosafot on Ketubot 7b:2'),
            ('כתבו התוס\' בכתובות (דף ז ד"ה כדרב כהנא) דאין', 'Tosafot on Ketubot 7b:2'),  # the side of the daf
            ('כתבו התוס\' בכתובות (דף ז.) ד"ה איתמר נמי, דאין', 'Tosafot on Ketubot 7a:1'),
            ('ועיין בכתובות (דף ז:) בתוס\' ד"ה כדרב כהנא, דאין', 'Tosafot on Ketubot 7b:2'),
            ('ועיין בכתובות (דף ז:) תוד"ה כדרב כהנא, דאין', 'Tosafot on Ketubot 7b:2'),
            ('ועיין בכתובות (ז) תוד"ה כדרב כהנא, דאין', 'Tosafot on Ketubot 7b:2'),
            ('ועיין בכתובות (דף ז:) ובתוד"ה כדרב כהנא, דאין', None),  # the Gemara, and Tosafot on it
            ('ועיין בכתובות (דף ז ע"ב ותד"ה כדרב כהנא) דאין', None),
            ('מבואר בדבריהם בכתובות (דף ז:) ד"ה כדרב כהנא, דאין', 'Tosafot on Ketubot 7b:2'),
            ('וראיתי בהפלאה בכתובות (דף ז:) בתוס\' ד"ה כדרב כהנא, דאין', None),  # a book on that Tosafot
            ('דברי הירושלמי הובא בתוס\' כתובות (דף ז:) ד"ה כדרב כהנא, דאין', 'Tosafot on Ketubot 7b:2'),
            ('דברי הירושלמי הובא בתוס\' כתובות (דף ז) ד"ה כדרב כהנא, דאין', 'Tosafot on Ketubot 7b:2'),
            ('דברי הירושלמי הובא בתוס\' כתובות (דף ז:) ד"ה אין כאן, דאין', None),
            ('רש"י ותוס\' כתובות (דף ז:) ד"ה כדרב כהנא, דאין', None),
            ('כתבו התוס\' בכתובות (דף ז:) ד"ה אין כאן, דאין', None),  # no such heading there
            ('כתבו התוס\' בכתובות (דף ז) ד"ה אין כאן, דאין', None),
        ):
            with self.subTest(text=text):
                self.assertEqual([target for _, target in self.owned(text)], [expected] if expected else [])

    def test_a_taken_span_and_odd_input(self):
        text = 'כתבו התוס\' בכתובות (דף ז.) דאין'
        self.assertEqual(self.owned(text, [(11, 18)]), [])
        for text in ('(דף ז.)', 'תוס\' (דף ז.', 'תוס\' כתובות (דף ז. ד"ה )', '(' * 300, 'תוס\' כתובות (דף ז.)' * 3, 'תוס״ <b>(ז.)</b> \U0001F600'):
            with self.subTest(text=text):
                self.owned(text)
                self.cites(text)

    def test_the_whole_batch(self):
        text = '\U0001F600 כתבו התוס\' בכתובות (דף ז:) ד"ה כדרב כהנא, וכדאמרינן בריש האשה שנתארמלה [דף ט"ז ע"ב] דתנן'
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[])])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'x'), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=PageRef)[0]
        units = text.encode('utf-16-le')
        self.assertEqual(sorted((units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref) for r in records), [
            ('בכתובות (דף ז:)', 'Tosafot on Ketubot 7b:2'), ('בריש האשה שנתארמלה [דף ט"ז ע"ב]', 'Ketubot 16b')])

    def test_a_record_of_the_gemara_moves_to_the_writers_page(self):
        def links(text, anchor, parts, target):
            cits = [citation(text, anchor, parts, [PageRef(target)])]
            linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
            return [r.target_ref for r in lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'x'), [(5, text, None)],
                                                           lambda *_: None, context_ref_factory=PageRef)[0]]
        parts = [('NAMED', 'בכתובות'), ('NUMBERED', 'דף ז:')]
        for text, target, expected in (
            ('כתבו התוס\' בכתובות (דף ז:) דאין', 'Ketubot 7b', 'Tosafot on Ketubot 7b'),
            ('כתבו התוס\' בכתובות (דף ז:) דאין', 'Tosafot on Ketubot 7b', 'Tosafot on Ketubot 7b'),
            ('כתבו התוס\' בכתובות (דף ז:) דאין', 'Rashi on Ketubot 7b', 'Rashi on Ketubot 7b'),
            ('כתבו התוס\' בכתובות (דף ז:) דאין', 'Shabbat 7b', 'Tosafot on Ketubot 7b'),
            ('כדאמרינן הכא בכתובות (דף ז:) דאין', 'Ketubot 7b', 'Ketubot 7b'),
            ('הקשו התוס\' מהא דתנן בכתובות (דף ז:) דאין', 'Ketubot 7b', 'Ketubot 7b'),
        ):
            with self.subTest(text=text, target=target):
                self.assertEqual(links(text, 'בכתובות (דף ז:', parts, target), [expected])
