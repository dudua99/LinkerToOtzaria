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
