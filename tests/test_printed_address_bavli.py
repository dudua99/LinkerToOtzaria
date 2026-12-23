"""A tractate and a page inside one bracket: "(שבת לא ע"א)", "[ב"ק ל.]", "(ברכות ה, א)".

The page is read only when the whole bracket is addresses, nothing around it gives the page
to another work, and the print cannot be a chapter with its mishnah.
"""
import re
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS
from test_fused_daf_7720 import Chapter, DafRef
from test_paren_daf_zparen import CHAPTERED

HAMAKIF = (Chapter('Berakhot', 107, 127), frozenset({'פ"ט', 'הרואה', 'פרק הרואה'}))
BOOKS = tuple((title, (*aliases, "סנהד'") if title == 'Sanhedrin' else (*aliases, 'מגילה') if title == 'Megillah'
               else aliases, (*chapters, HAMAKIF) if title == 'Berakhot' else chapters)
              for title, aliases, chapters in CHAPTERED)
CHAPTERS = {title: chapters for title, _, chapters in BOOKS}


class PageRef(DafRef):
    """A daf, an amud or a range of them; a mishnah ("Mishnah Berakhot 5:1") exists as well."""

    def __init__(self, text):
        unit = re.fullmatch(r'(?:Mishnah|Jerusalem Talmud) (.+) \d+:\d+', text)
        pages = re.fullmatch(r'(.+) (\d+[ab]?)-(\d+[ab]?)', text)
        if unit:
            self.index = NS(title=text.rsplit(' ', 1)[0], categories=['Mishnah'], dependence=None, base_text_titles=[])
            self.sections, self.toSections, self.value = [5, 1], [5, 1], text
        elif pages:
            first, last = DafRef(f'{pages[1]} {pages[2]}'), DafRef(f'{pages[1]} {pages[3]}')
            self.index, self.sections, self.toSections = first.index, first.sections, last.toSections
            self.value = text
        else:
            super().__init__(text)


class PrintedPageTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        for cached in (lb._fused_daf_books, lb._paren_daf_pattern, lb._paren_chapter_table, lb._pa_bavli_names):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_PA_FAMILIES', (lb._pa_bavli,)).start()
        mock.patch.object(lb, '_bavli_chapter_books', return_value=BOOKS).start()
        mock.patch.object(lb, '_book_chapters', side_effect=lambda title: CHAPTERS.get(title, ())).start()
        self.quoted = {}  # target -> 2 proven, 1 a run of its words
        mock.patch.object(lb, '_pa_bavli_quoted',
                          side_effect=lambda bracket, ref: self.quoted.get(ref.normal(), 0)).start()

    def cites(self, text, title='שו"ת אחיעזר', **more):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.printed_address_citations(
            text, (), PageRef, source_title=title, **more)]

    def targets(self, text, title='שו"ת אחיעזר', **more):
        return [target for _, target in self.cites(text, title, **more)]

    def assertLinks(self, cases, **more):
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.targets(text, **more), expected.split('; ') if expected else [])

    def test_a_dalet_and_a_bet(self):
        """"(שבת ד' ב')" is 4b or "דף ב'": decided as beside a bracket (daf_four_b_ref)."""
        text = "אמרו (שבת ד' ב') דבר"
        self.assertEqual(self.targets(text), [])
        self.assertEqual(self.targets(text, title='תורה תמימה על התורה'), ['Shabbat 4b'])
        self.assertEqual(self.targets(text + " ועוד (סוטה ח' א')"), ['Shabbat 4b', 'Sotah 8a'])

    def test_a_final_letter_is_its_number(self):
        self.assertLinks((('אמרו (שבת ך.) דבר', 'Shabbat 20a'), ('אמרו (שבת דף ך\' ע"ב) דבר', 'Shabbat 20b'),
                          ('אמרו (שבת קך:) דבר', 'Shabbat 120b'), ('אמרו (שבת ק"ם.) דבר', 'Shabbat 140a'),
                          ('אמרו (שבת ם, ב) דבר', 'Shabbat 60b'),  # a misprinted samekh
                          ('אמרו (שבת שם.) דבר', ''), ('אמרו (שבת שם ע"ב) דבר', '')))

    def test_page_forms(self):
        self.assertLinks((
            ('אמרו חז"ל (שבת לא ע"א) דבר', 'Shabbat 31a'), ('אמרו (שבת ל"א ע״ב)', 'Shabbat 31b'),
            ('אמרו [שבת לא.]', 'Shabbat 31a'), ('אמרו (שבת לא:).', 'Shabbat 31b'),
            ('אמרו (שבת  דף  לא)', 'Shabbat 31'), ("אמרו (שבת ד' ל\"א)", 'Shabbat 31'),
            ("אמרו (שבת דף ל״א ב')", 'Shabbat 31b'), ('אמרו (שבת לא, א)', 'Shabbat 31a'),
            ("אמרו (<b>שבת</b> ל''א א׳)", 'Shabbat 31a'), ('אמרו (שבת ל"א עמוד ב)', 'Shabbat 31b'),
            ('אמרו (שבת ל"א ריש ע"ב)', 'Shabbat 31b'), ('אמרו (שבת יו"ד ע"ב)', 'Shabbat 10b'),
            ('אמרו (שבת דף לא ע"א וע"ב)', 'Shabbat 31'), ('אמרו (שבת לא, א-ב)', 'Shabbat 31'),
            ('אמרו (שבת לא)', 'Shabbat 31'), ('אמרו (שבת ל:-לא.)', 'Shabbat 30b-31a'),
            ('אמרו (שבת ל"ג ע"ב – ל"ד ע"א)', 'Shabbat 33b-34a'), ('אמרו (שבת דף לא-לב)', 'Shabbat 31-32'),
        ))

    def test_names_and_lead_words(self):
        self.assertLinks((
            ("אמרו (מס' שבת לא.)", 'Shabbat 31a'), ('אמרו (במסכת שבת לא.)', 'Shabbat 31a'),
            ("אמרו (עי' סנהד' צט.)", 'Sanhedrin 99a'), ('אמרו (בגמ\' שבת לא.)', 'Shabbat 31a'),
            ('אמרו (ע"ז כד.)', 'Avodah Zarah 24a'), ('אמרו (עכו"ם כד ע"א)', 'Avodah Zarah 24a'),
            ('אמרו (ב"ק ל. במשנה)', 'Bava Kamma 30a'), ('אמרו (שבת לא. וש"נ)', 'Shabbat 31a'),
            ('אמרו (שבת לא א, וראה שם עוד)', 'Shabbat 31a'),
            ('אמרו (סוף ברכות סד.)', 'Berakhot 64a'), ('אמרו (סוף ברכות כ.)', ''),
        ))

    def test_lists_and_continued_tractate(self):
        self.assertEqual(self.cites('אמרו (שבת לא ע"א, לג ע"ב)'),
                         [('שבת לא ע"א', 'Shabbat 31a'), ('לג ע"ב', 'Shabbat 33b')])
        self.assertLinks((
            ('אמרו (שבת לא. וצג. ושם צז:)', 'Shabbat 31a; Shabbat 93a; Shabbat 97b'),
            ('אמרו (ברכות נח., ב"ב צא.)', ''),  # Bava Batra is not in this fixture: the bracket is not read
            ('אמרו (ברכות נח. סוטה ז:)', 'Berakhot 58a; Sotah 7b'),
            ('אמרו (שבת לא ע"א, לג)', ''),  # a page, or a note's number
            ('אמרו (שבת קיג, א. ב.)', ''),  # the two amudim of 113, not daf 2
        ))

    def test_two_pages_are_no_chapter_and_mishnah_of_the_tractate(self):
        """"(סנהדרין נג. נד.)": there is no chapter 53."""
        def exists(text):
            if text.startswith('Mishnah '):
                chapter, _, unit = text.rpartition(' ')[2].partition(':')
                if int(chapter) > 24 or int(unit or 1) > 12:
                    raise ValueError(text)
            return PageRef(text)
        for text, expected in (
                ('אמרו (שבת נג. נד.)', ['Shabbat 53a', 'Shabbat 54a']), ('אמרו (שבת נג: ס.)', ['Shabbat 53b', 'Shabbat 60a']),
                ('אמרו (שבת כא: לג:)', ['Shabbat 21b', 'Shabbat 33b']),  # chapter 21 has no mishnah 33
                ('אמרו (שבת ב. ג)', [])):  # mishnah 2:3 as well
            with self.subTest(text=text):
                self.assertEqual([ref.normal() for *_, ref in lb.printed_address_citations(
                    text, (), exists, source_title='שו"ת אחיעזר')], expected)

    def test_a_quotation_after_a_list_is_of_one_of_its_pages(self):
        with mock.patch.object(lb, 'paren_daf_misnumbered', side_effect=lambda content, start, end, ref, *_: ref.normal() == 'Shabbat 21b'):
            self.assertLinks((('אמרו (שבת כא:, לג:) דבר', 'Shabbat 21b; Shabbat 33b'), ('אמרו (שבת כא:) דבר', '')))

    def test_a_space_alone_joins_only_another_tractate(self):
        self.assertLinks((
            ('אמרו (שבת לז סוטה טו)', 'Shabbat 37; Sotah 15'), ("אמרו (שבת ל\"ז א' סוטה ט\"ו ב')", 'Shabbat 37a; Sotah 15b'),
            ('אמרו (שבת לז שבת מא)', ''), ('אמרו (שבת לז מא)', ''), ('אמרו (שבת לז דבר)', ''), ('אמרו (שבת לז סוטה)', ''),
        ))

    def test_daf_and_amud_in_one_word(self):
        self.assertLinks((('וכדאמרינן [פסחים לג"ב] משקין', 'Pesachim 33b'), ('אמרו [שבת קכה"א]', 'Shabbat 125a'),
                          ('אמרו [שבת קי"א]', 'Shabbat 111'), ('אמרו [שבת לג"ד]', '')))

    def test_what_blocks_the_whole_bracket(self):
        for text in ('אמרו (שבת לא. בדה"ס)', 'אמרו (שבת לא. דבר אחר)', 'אמרו (הלכות שבת לא.)', 'אמרו (שבת הוא.)',
                     'אמרו (שבת לא.', 'אמרו שבת לא.)', 'אמרו (שבת קצ.)', 'אמרו (תמיד י"ב.)', 'אמרו (שבת פ"ג)',
                     'אמרו (שבת)', 'אמרו (שבת א.)', 'אמרו (רש"י שבת לא.)', 'אמרו ((שבת לא.))', 'אמרו (מכות ע"ב)'):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [])

    def test_a_low_number_may_be_a_chapter(self):
        # Berakhot has a chapter 4 in this fixture's four: "(ברכות ד, א)" may be its first mishnah.
        self.assertLinks((('אמרו (ברכות ד, א)', 'Berakhot 4a'), ('אמרו (ברכות ד)', ''), ('אמרו (ברכות ה)', 'Berakhot 5'),
                          ('איתא בגמרא (ברכות ד)', 'Berakhot 4'), ('תנן (ברכות ד, א)', ''),
                          ('אמרו (ברכות דף ד)', 'Berakhot 4')))
        self.assertLinks((('אמרו (ברכות ד, א)', ''), ('אמרו (סוטה כ, א)', '')), title='תוספות יום טוב על משנה ברכות')
        # A line that writes a bare page writes this one too; a chapter that holds it proves it.
        self.assertLinks((('אמרו (ברכות ד סוטה טו)', 'Berakhot 4; Sotah 15'), ('אמרו (ברכות ד) מה. דבר (סוטה טו)', 'Berakhot 4; Sotah 15'),
                          ('אמרו (ברכות ד) מה. דבר סוטה טו', ''), ('פירוש (ברכות ד) אמרו. דבר (סוטה טו ע"א)', 'Sotah 15a'),
                          ('אמרו (ברכות ד) מה. דבר (סוטה תק)', '')))
        self.quoted = {'Mishnah Berakhot 4:1': 2}
        self.assertLinks((('אמרו (ברכות ד, א)', ''), ('אמרו (ברכות ד.)', 'Berakhot 4a')))
        self.quoted = {'Berakhot 4a': 2, 'Berakhot 4': 2}
        self.assertLinks((('תנן (ברכות ד, א)', 'Berakhot 4a'), ('אמרו (ברכות ד)', 'Berakhot 4')))

    def test_two_readings_of_dalet(self):
        self.assertLinks((("אמרו (חולין ד' ע\"א)", ''), ("אמרו (חולין ד' ל\"א ע\"א)", 'Chullin 31a'),
                          ("אמרו בחולין (ע\"ז א')", ''), ('אמרו (קדושין ע"ז ע"א)', 'Kiddushin 77a')))
        self.quoted = {'Chullin 4a': 2}
        self.assertLinks((("אמרו (חולין ד' ע\"א)", 'Chullin 4a'),))

    def test_chapter_and_law_printed_with_dots(self):
        self.assertLinks((('וכן פסק (שבת יט. כג.) דמותר', ''), ('איתא בגמרא (שבת יט. כג.)', 'Shabbat 19a; Shabbat 23a'),
                          ('אמרו (שבת לט. מג.)', 'Shabbat 39a; Shabbat 43a')))

    def test_a_chapter_inside_the_bracket_must_hold_the_page(self):
        self.assertLinks((('אמרו (חולין פ"ב דף כז:)', 'Chullin 27b'), ('אמרו (חולין פ"ב דף ג:)', ''),
                          ('אמרו (ברכות פרק הרואה נד.)', 'Berakhot 54a'), ('אמרו (ברכות פרק הרואה ה.)', '')))

    def test_a_chapter_before_the_bracket_must_hold_the_page(self):
        self.assertLinks((('ובפרק הרואה (ברכות נד.) אמרו', 'Berakhot 54a'), ('ובפרק הרואה (ברכות ה.) אמרו', ''),
                          ('ובפרק הרואה (שבת נד.) אמרו', ''), ('ובפרק הרואה (ברכות נד. ועוד)', ''),
                          ('במסכת שבת (ברכות ה.)', '')))
        # The chapter also tells a low page from a chapter; "בגמ'" after its number is no name.
        self.assertLinks((('בפ"ק (ברכות ד) אמרו', 'Berakhot 4'), ('בפ"ב בגמ\' (ברכות יד.) אמרו', 'Berakhot 14a')))
        # The chapter right before the bracket and the page confirm each other: no tag of the model is
        # needed. A chapter that does not hold the page, or words between them, still are in doubt.
        self.assertLinks((('ובפרק הרואה (ברכות נד.) אמרו', 'Berakhot 54a'), ('כדאמרינן בהרואה [ברכות נד.] אמרו', 'Berakhot 54a'),
                          ('ובפרק הרואה (ברכות ה.) אמרו', ''), ('ובפרק הרואה (שבת נד.) אמרו', ''),
                          ('ובפרק הרואה (ברכות נד. ועוד)', ''), ('ובפרק הרואה מקום שנעשו (ברכות נד.) אמרו', '')), tagged=())
        self.assertLinks((('ובפרק הרואה מקום שנעשו (ברכות נד.) אמרו', 'Berakhot 54a'),), tagged=((2, 10),))

    def test_another_work_owns_the_page(self):
        for text in ('כתב רש"י (שבת לא.)', 'ועי\' ערוך לנר (מכות טו.) שיטת', 'א) חשוקי חמד (ברכות דף נט.) - "שאלה',
                     'וכן דייק ה<b>עצי ארזים</b> (שבת לא.) מדברי', 'ו<b>בעצי ארזים</b> [שבת לא.] <b>הביא</b> שיש',
                     'דייק העצמות יוסף (שבת לא.) מדברי', '3. דף על הדף (שבת לא.) - "בקובץ', 'ושיתוף מבואות. וה"ה (שבת לא ב) כתב', "דכתב בריטב''א (שבת לא.) על",
                     "הוי לאו ועתוס' (שבת לא.) וזהו", "באין כא'1213[ותוס' (שבת לא:) כתבו", "קאמר בקונ' (שבת לא.) לא", 'והמגיד משנה (שבת לא.) הביא', 'וראה עוד בעמק סוכות (מכות טו:) שהקשה', 'וכ"כ (736)המאירי (שבת לא.)',
                     'פרי אדר (פסחים אות ל"ג), מנחת כהן (שבת לא.)', 'וכ"כ המהר"ם חלאוה, ורבי דוד בונפיד (שבת לא.)', '{ותוס\' (שבת לא.)',
                     'בירושלמי (שבת לא.)', 'ואיתא במדרש (שבת לא.)', 'בזוהר (שבת לא.)', 'תוספתא (שבת לא.)',
                     '(שבת לא.) מדפי הרי"ף', 'אמרו (שבת לא.) ד"ה אמר', 'אמרו (שבת לא. ד"ה אמר)', 'וע"ע בראשונים (שבת לא.)',
                     'אמרו5362ובתוספתא (שבת לא.)', 'ופסק בהלכותיו (שבת לא.)'):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [])
        self.assertLinks((('ב) בגמרא (שבת לא.) - "אמר', 'Shabbat 31a'), ('1. ברייתא (שבת לא.) - "דתניא', 'Shabbat 31a'),
                          ("וה<b>גמ'</b> <small>(שבת לא.) מסתפקת", 'Shabbat 31a'), ('שנינו במשנה (מכות ה:) העדים', 'Makkot 5b'), ('עיין כ"ז (שבת לא.)', 'Shabbat 31a')))

    def test_the_owners_own_text_is_asked_for(self):
        with mock.patch.object(lb, '_pa_owned_ref', return_value=PageRef('Sotah 5a')) as owned:
            self.assertEqual(self.targets('כתב רש"י (שבת לא. ד"ה אמר)'), ['Sotah 5a'])
        self.assertEqual(owned.call_args[0][2].normal(), 'Shabbat 31a')

    def test_a_heading_ends_where_the_next_address_begins(self):
        with mock.patch.object(lb, '_pa_owned_ref', side_effect=lambda bracket, owner, base: base):
            for text, *expected in (
                ('(שבת לא. ד"ה אמר, סוטה ז:)', ('שבת לא. ד"ה אמר', 'Shabbat 31a'), ('סוטה ז:', 'Sotah 7b')),
                ('(שבת לא. ד"ה אמר; ובסוטה ז:)', ('שבת לא. ד"ה אמר', 'Shabbat 31a'), ('ובסוטה ז:', 'Sotah 7b')),
                ('(שבת דף לא. ד"ה אמר, עי\' דף לג. ד"ה אלא, סוטה דף ז: ד"ה מאי)', ('שבת דף לא. ד"ה אמר', 'Shabbat 31a'),
                 ('דף לג. ד"ה אלא', 'Shabbat 33a'), ('סוטה דף ז: ד"ה מאי', 'Sotah 7b')),
                ('[שבת פ"ה ע"ב ד"ה שודא, צ"ד ע"א ד"ה שודא]', ('שבת פ"ה ע"ב ד"ה שודא', 'Shabbat 85b'),
                 ('צ"ד ע"א ד"ה שודא', 'Shabbat 94a')),
                # Its own commas and numbers, and an address no family reads, stay in it.
                ('(שבת לא. ד"ה אמר רבא, דלא)', ('שבת לא. ד"ה אמר רבא, דלא', 'Shabbat 31a')),
                ('(שבת לא. ד"ה תרי, ג)', ('שבת לא. ד"ה תרי, ג', 'Shabbat 31a')),
                ('(שבת לא. ד"ה מי, ריש דף לב:, שם ד"ה הא, סוטה ז:)',
                 ('שבת לא. ד"ה מי, ריש דף לב:, שם ד"ה הא, סוטה ז:', 'Shabbat 31a')),
            ):
                with self.subTest(text=text):
                    self.assertEqual(self.cites(f'כתב רש"י {text} דבר'), expected)

    def test_a_bracket_of_many_headings_is_read_once(self):
        with mock.patch.object(lb, '_pa_bavli_pages', side_effect=lb._pa_bavli_pages) as pages:
            self.cites('כתב רש"י (' + ', '.join(['שבת לא. ד"ה א'] * 11) + ', דבר)')
        self.assertLess(pages.call_count, 400)

    def test_sources_with_pages_of_their_own(self):
        for title in ('נמוקי יוסף על בבא קמא', 'רי"ף ברכות', 'פני משה על תלמוד ירושלמי ברכות'):
            with self.subTest(title=title):
                self.assertEqual(self.cites('אמרו (שבת לא.)', title), [])
        self.assertEqual(self.targets('איתא בבבלי (שבת לא.)', 'פני משה על תלמוד ירושלמי ברכות'), ['Shabbat 31a'])

    def test_odd_input_never_raises(self):
        for text in ('(שבת "" \'\')', '(שבת ״)', '(שבת \'א)', '(שבת לא"א.)', '(שבת ' + 'לא ' * 60 + ')',
                     '(שבת פרק ' + 'א ' * 60 + 'לא.)', '(ריש שבת סוף לא.)', '(ושם)', '(שבת ךםן.)', '(שבת לא.\r\n)',
                     '\U0001F600(שבת לא.)' * 300, '(שבת לא.' * 3000):
            self.cites(text)

    def test_without_the_library(self):
        with mock.patch.object(lb, '_fused_daf_books', side_effect=ModuleNotFoundError):
            self.assertEqual(self.cites('אמרו (שבת לא.)'), [])

    def batch(self, text, ner=()):
        cits = [citation(text, anchor, parts, [PageRef(r) for r in refs], failed=not refs)
                for anchor, parts, refs in ner]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey('MoreBooks', 'שו"ת אחיעזר'), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=PageRef)[0]
        units = text.encode('utf-16-le')
        return [(units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref) for r in records]

    def test_through_process_batch(self):
        text = '\U0001F600 כמו שאמרו חכמים (שבת לא ע"א, סוטה ז:) דבר'
        found = [('שבת לא ע"א', 'Shabbat 31a'), ('סוטה ז:', 'Sotah 7b')]
        self.assertEqual(self.batch(text), found)
        # The usual miss: the model glued the words before the bracket to the address.
        self.assertEqual(self.batch(text, ner=[('שאמרו חכמים (שבת לא ע"א', [('NAMED', 'שאמרו חכמים (שבת')], [])]), found)
        # An address the model resolved keeps its link, once.
        self.assertEqual(self.batch(text, ner=[('סוטה ז:', [('NAMED', 'סוטה'), ('NUMBERED', 'ז:')], ['Sotah 7b'])]).count(
            ('סוטה ז:', 'Sotah 7b')), 1)
        self.assertEqual(self.batch('כתב רש"י (שבת לא ע"א) דבר'), [])


if __name__ == '__main__':
    unittest.main()
