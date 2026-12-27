"""Precision regressions for recovered citations, including real PR #13 counterexamples."""
import os
import re
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), 'src'))
import link_books as lb
from test_citation_plausibility import TalmudRef, _candidates
from test_parenthesized_address import _Titles, _LEAF, _work

NS = types.SimpleNamespace
VERSES = {
    'Genesis 1:5': 'ויקרא אלהים לאור יום ולחשך קרא לילה ויהי ערב ויהי בקר יום אחד',
    'Genesis 48:8': 'וירא ישראל את בני יוסף ויאמר מי אלה',
    'Genesis 48:12': 'ויוצא יוסף אתם מעם ברכיו וישתחו לאפיו ארצה',
    'Genesis 48:13': 'ויקח יוסף את שניהם את אפרים בימינו משמאל ישראל',
    'Genesis 48:17': 'וירא יוסף כי ישית אביו יד ימינו על ראש אפרים',
    'Proverbs 19:13': 'הוות לאביו בן כסיל ודלף טרד מדיני אשה',
    'Proverbs 19:14': 'בית והון נחלת אבות ומה אשה משכלת',
    'Leviticus 15:19': 'ואשה כי תהיה זבה דם יהיה זבה בבשרה שבעת ימים תהיה בנדתה',
    'Leviticus 11:4': 'אך את זה לא תאכלו ממעלי הגרה וממפרסי הפרסה את הגמל',
    'Deuteronomy 14:7': 'אך את זה לא תאכלו ממעלי הגרה וממפריסי הפרסה השסועה את הגמל',
    'Deuteronomy 1:13': 'הבו לכם אנשים חכמים ונבנים וידעים לשבטיכם ואשימם בראשיכם',
}
BOOKS = {book: ' '.join(v for k, v in VERSES.items() if k.startswith(book + ' '))
         for book in ('Genesis', 'Leviticus', 'Deuteronomy', 'Proverbs')}


class Verse:
    def __init__(self, normal):
        title, nums = normal.rsplit(' ', 1)
        if title not in BOOKS:
            raise ValueError(normal)
        self.index = NS(title=title, categories=['Tanakh', 'Torah'], dependence=None, base_text_titles=[])
        self.sections = [int(n) for n in nums.split(':')]
        self.toSections = list(self.sections)
        self._normal = normal

    def is_range(self):
        return False

    def normal(self):
        return self._normal

    def is_talmud(self):
        return False

    def is_empty(self):
        return self._normal not in VERSES


class Span:
    def __init__(self, content, start, end):
        self.range = start, end
        self.text = content[start:end]
        self.doc = NS(text=content, subspan=lambda s: Span(content, s.start, s.stop))


class Part:
    def __init__(self, kind, text, start, end):
        self.type, self.text, self.span = NS(name=kind), text, NS(range=(start, end))

    def clone(self, type):
        return Part(getattr(type, "name", type), self.text, *self.span.range)

    def realign_to_new_raw_ref(self, old, new):
        delta = old.range[0] - new.range[0]
        return Part(self.type.name, self.text, self.span.range[0] + delta, self.span.range[1] + delta)


class Raw:
    def __init__(self, span, lang, parts):
        self.span, self.lang, self.raw_ref_parts = span, lang, parts

    def subspan(self, which):
        parts = self.raw_ref_parts[which]
        return self.span.doc.subspan(slice(self.span.range[0] + parts[0].span.range[0],
                                          self.span.range[0] + parts[-1].span.range[1]))


def citation(content, anchor, parts, refs=(), failed=False):
    start = content.index(anchor)
    found, cursor = [], 0
    for kind, text in parts:
        at = anchor.index(text, cursor)
        found.append(Part(kind, text, at, at + len(text)))
        cursor = at + len(text)
    raw = Raw(Span(content, start, start + len(anchor)), 'he', found)
    return NS(raw_entity=raw, resolution_failed=failed, is_ambiguous=len(refs) > 1,
              ref=refs[0] if len(refs) == 1 else None, context_type=None,
              resolved_raw_refs=[NS(ref=r, context_type=None) for r in refs])


class LastCitedIbidTest(unittest.TestCase):
    """A "שם" that Sefaria offers its last three citations for goes on from the last one."""

    def read(self, text, titles, last, prior=(0, 0, False), line=0, context='IBID'):
        def ref(title):
            return NS(index=NS(title=title.rpartition(' ')[0], base_text_titles=[title.rpartition(' on ')[2].rpartition(' ')[0]]
                               if ' on ' in title else None), normal=lambda: title, sections=[2, 25])
        parts = [(kind, part) for kind, part in (('NAMED', "התוס'"), ('IBID', 'שם'), ('NUMBERED', 'כה ב')) if part in text]
        rr = citation(text, text[text.index(parts[0][1]):text.index(parts[-1][1]) + len(parts[-1][1])], parts, [ref(title) for title in titles])
        for one in rr.resolved_raw_refs:
            one.context_type = NS(name=context)
        with mock.patch.object(lb, '_printed_source_names', lambda: ({}, frozenset())):
            found = lb.last_cited_ibid_ref(rr, text, *rr.raw_entity.span.range, last and ref(last), prior, line)
        return found and found.normal()

    def test_the_last_one(self):
        kings, marriage = 'Mishneh Torah, Kings and Wars 4', 'Mishneh Torah, Marriage 1'
        text = 'ולא ידעתי על מה שכתב הרמב"ם שם בזה'
        self.assertEqual(self.read(text, [kings, marriage], marriage), marriage)
        self.assertEqual(self.read(text, [marriage, kings], marriage, line=1), marriage)
        for said, more in (
                ('one that is none of them', dict(last='Shabbat 2a')), ('nothing before it', dict(last=None)),
                ('far', dict(last=marriage, line=2)), ('not linked', dict(last=marriage, prior=(0, 0, True))),
                ('no ibid', dict(last=marriage, context=None))):
            with self.subTest(said):
                self.assertIsNone(self.read(text, [kings, marriage], **more))
        # "(גליון)" is a note in the margin, though the NER reads it as the place cited last.
        for word, expected in (('גליון', None), ('שם', 'Shabbat 2')):
            text = f'ולא ידעתי ({word}) בזה'
            ref = NS(index=NS(title='Shabbat', base_text_titles=None), normal=lambda: 'Shabbat 2', sections=[2])
            rr = citation(text, word, [('IBID', word)], [ref, NS(index=NS(title='Mishneh Torah', base_text_titles=None), normal=lambda: 'B 1', sections=[1])])
            for one in rr.resolved_raw_refs:
                one.context_type = NS(name='IBID')
            with self.subTest(word=word), mock.patch.object(lb, '_printed_source_names', lambda: ({}, frozenset())):
                found = lb.last_cited_ibid_ref(rr, text, *rr.raw_entity.span.range, ref, (0, 0, False), 0)
                self.assertEqual(found and found.normal(), expected)
        gemara, tosafot = 'Zevachim 35b', 'Tosafot on Zevachim 35b'
        for said, last, expected in (
                ("וכן כתבו התוס' שם בזה", gemara, tosafot), ('וכן אמרו שם בזה', gemara, gemara), ('וכן אמרו שם בזה', tosafot, tosafot),
                ('דקי"ל שם (כה ב) בזה', tosafot, None), ('שם בזה', gemara, None), ('וכן אמרו שם לג אביי', gemara, None)):
            with self.subTest(said=said, last=last):
                readings = [tosafot, 'Shabbat 2a'] if expected == tosafot or last == tosafot else [gemara, tosafot]
                self.assertEqual(self.read(said, readings, last), expected)
        self.assertIsNone(self.read('ובסוטה דף כב ע"ב כתב הרמב"ם שם בזה', [kings, marriage], marriage))

    def test_a_writer_on_the_page_another_writer_explains(self):
        """"רש"י (קידושין כ:) ... והתוס' (שם)": the page they both explain."""
        page = lambda ref, _: (ref.normal().rpartition(' on ')[2].rpartition(' ')[0], ref.normal().rpartition(' ')[2], ' on ' in ref.normal())
        with mock.patch.object(lb, '_pi_commented_page', page):
            read = lambda *titles: self.read("וכן כתבו התוס' שם בזה", titles, 'Rashi on Kiddushin 20b')
            self.assertEqual(read('Tosafot on Kiddushin 20b', 'Tosafot on Shabbat 2a'), 'Tosafot on Kiddushin 20b')
            self.assertIsNone(read('Tosafot on Kiddushin 21a', 'Tosafot on Shabbat 2a'))

    def test_the_page_itself_where_it_says_so(self):
        """"(כתובות סז: וראה תוספות שם) ... "נוח לו לאדם" (שם)": the Gemara's words are not the writer's."""
        page = lambda ref, _: (ref.normal().rpartition(' on ')[2].rpartition(' ')[0], None, ' on ' in ref.normal())
        titles = ('Tosafot on Ketubot 67', 'Ketubot 67b', 'Ketubot 6b')
        for said, expected in (('Ketubot 67b', 'Ketubot 67b'), ('Ketubot 6b', titles[0]), (None, titles[0])):
            with self.subTest(said=said), mock.patch.object(lb, '_pi_commented_page', page), mock.patch.object(
                    lb, 'quoted_at_target', lambda ref, *_: ref.normal() == said):
                self.assertEqual(self.read('נוח לו לאדם שיפיל עצמו שם בזה', titles, titles[0]), expected)

    def test_the_words_of_another_of_the_tractates(self):
        """"(שבועות יד.) ... (סנהדרין ב.) ... ובגמ' (שם טז.) אי כל אלו מעכבין": the words are Shevuot's."""
        titles = ['Sanhedrin 25b', 'Shevuot 25b', 'Yoma 25b', 'Shevuot 25']
        with mock.patch.object(lb, '_bavli_tractate_itself', lambda index: [index.title]):
            for weights, expected in (([(0, 0), (8, 2), (0, 0)], 'Shevuot 25b'), ([(0, 0), (4, 2), (0, 0)], 'Sanhedrin 25b'),
                                      ([(9, 3), (8, 2), (0, 0)], 'Sanhedrin 25b'), ([(0, 0), (9, 3), (9, 3)], None)):
                with self.subTest(weights=weights), mock.patch.object(lb, '_page_weights', lambda content, start, end, tractates, *_: [
                        dict(zip(('Sanhedrin', 'Shevuot', 'Yoma'), weights))[title] for title in tractates]):
                    self.assertEqual(self.read('אמר ומקשינן שם כה ב אי כל אלו מעכבין', titles, titles[0]), expected)
            four = NS(normal=lambda: 'Yoma 4a')
            for read, expected in ((four, 'Yoma 4a'), (False, None)):  # "ומסיק בגמ' [שם ד' ע"א]"
                with self.subTest(read=read), mock.patch.object(lb, 'page_four_misread', lambda *_: read):
                    self.assertEqual(self.read('אמר ומקשינן שם בזה', ['Yoma 71', 'Shabbat 71'], 'Yoma 71') or None, expected)

    def test_what_the_last_one_does_not_settle(self):
        with mock.patch.object(lb, '_is_tanakh_book', lambda index: index.title == 'Jeremiah'), \
                mock.patch.object(lb, '_bavli_tractate_itself', lambda index: [index.title] if index.title == 'Yoma' else []):
            # A verse is known by its words.
            self.assertIsNone(self.read('וכן אמרו שם בזה', ['Jeremiah 2:25', 'Isaiah 1:1'], 'Jeremiah 2:25'))
            # "עוד שם" opens the line as "שם" does.
            self.assertIsNone(self.read('ועוד שם בזה', ['Yoma 83a', 'Shabbat 2a'], 'Yoma 83a', line=1))
            # A side is printed that this reading has lost: the page is that side.
            text = 'ביומא פ"ג. וכן אמרו שם בזה'
            for reading in ('Yoma 83', 'Yoma 83a'):
                with self.subTest(reading=reading), mock.patch.object(lb, '_printed_sources', lambda *_: []), mock.patch.object(
                        lb, '_pa_ref', lambda name, _: NS(normal=lambda: name)):
                    self.assertEqual(self.read(text, [reading, 'Shabbat 2a'], reading, prior=(0, text.index('.'), False)), 'Yoma 83a')
            # "[שם פ"ג.]", the stop inside the link or after it.
            for text, end in (('ביומא דבר [שם כה ב.] בזה', 'כה ב.'), ('ביומא דבר [שם כה ב.] בזה', 'כה ב')):
                rr = citation(text, f'שם {end}', [('IBID', 'שם'), ('NUMBERED', 'כה ב')], [
                    NS(index=NS(title=title, base_text_titles=None), normal=lambda title=title: f'{title} 25', sections=[25]) for title in ('Yoma', 'Shabbat')])
                for one in rr.resolved_raw_refs:
                    one.context_type = NS(name='IBID')
                with self.subTest(end=end), mock.patch.object(lb, '_printed_sources', lambda *_: []), mock.patch.object(
                        lb, '_pa_ref', lambda name, _: name):
                    self.assertEqual(lb.last_cited_ibid_ref(rr, text, *rr.raw_entity.span.range, rr.resolved_raw_refs[0].ref, (0, 0, False), 0), 'Yoma 25a')
            # A writer named beside the "שם" is on the verse cited last.
            with mock.patch.object(lb, '_is_tanakh_book', lambda index: index.title.endswith('Jeremiah')):
                rashi = 'Rashi on Jeremiah 2:25'
                self.assertEqual(self.read("וכן כתבו התוס' שם בזה", [rashi, 'Shabbat 2a'], 'Jeremiah 2:25'), rashi)


class LastCitedVerseTest(unittest.TestCase):
    def verse(self, anchor, target='Leviticus 27:32', others=(), before='דבר ', after=' דבר', proven=(), verses=(), last=None,
              sides=((), ('מצוטט',))):
        """``proven``: the verses that "מצוטט", one of the words on the ``sides`` of the "שם", proves."""
        def ref(name):
            title, _, place = name.rpartition(' ')
            return NS(index=NS(title=title), sections=[int(n) for n in place.split('-')[0].split(':')], normal=lambda: name)
        text = f'{before}({anchor}){after}'
        start = len(before) + 1
        with mock.patch.object(lb, '_extract_opens_on', lambda *_: False), mock.patch.object(
                lb, '_quoted_nowhere_else', lambda one, given, longest: one.normal() in proven and any('מצוטט' in side for side in given)), \
                mock.patch.object(lb, '_is_tanakh_book', lambda _: True), mock.patch.object(
                lb, '_scripture_index', lambda: NS(verses_with=lambda run: verses if 'זרוע' in run else [])), mock.patch.object(
                lb, '_quoted_sides', lambda *_: [['זרוע', 'והלחיים'] if verses else list(side) for side in sides]):
            found = lb.last_cited_verse(ref(target), [NS(ref=ref(name)) for name in (target, *others)], ref(last or target), text,
                                        start, start + len(anchor), None, *lb._pa_line_view(text))
        return found and found.normal()

    def test_the_words_beside_the_ibid_itself(self):
        """"(דברים כג, י) ונשמרת מכל דבר רע, ועל הטוב נאמר (שם) ועשית הטוב": what is quoted before is of the address before."""
        near, far = (('מצוטט', 'א', 'ב', 'ג', 'ד'), ()), (('מצוטט', 'א', 'ב', 'ג', 'ד', 'ה'), ())
        for before, sides, stands in (
                ('דבר ', near, True), ('דבר ', far, False), ('ועל הטוב נאמר ', near, False), ('שנאמר ', near, False), ('וכתיב ', near, False),
                ('וכנגד מה שאמרה התורה ', near, False), ('שנאמר ', ((), ('מצוטט',)), True), ('דבר ', ((), ('מצוטט',)), True)):
            with self.subTest(before=before, sides=sides):
                self.assertEqual(self.verse('שם', before=before, sides=sides, proven=('Leviticus 27:32',)), 'Leviticus 27:32' if stands else None)

    def test_after_several_verses(self):
        """"(יהושע י, יב-יג) שמש בגבעון דום ... וכתיב (שם) וידם השמש"."""
        read = lambda last: self.verse('שם', target='Joshua 10:12', last=last, proven=('Joshua 10:12',))
        self.assertEqual(read('Joshua 10:12-13'), 'Joshua 10:12-13')
        self.assertEqual(read('Joshua 10:1'), 'Joshua 10:12')

    def test_three_words_that_only_one_verse_has(self):
        verses = {'Malachi 3:6': 'ואתם בני יעקב לא כליתם', 'Exodus 5:14': 'מדוע לא כליתם', 'Genesis 34:7': 'בני יעקב לא באו'}
        words = {name: ' '.join(map(lb._skeleton_word, text.split())) for name, text in verses.items()}
        index = NS(verses_with=lambda run: [(name, text) for name, text in words.items() if run in f' {text} '])
        index.occurrences = lambda run, _: len(index.verses_with(run))
        ref = NS(index=NS(title='Malachi'), sections=[3, 6], toSections=[3, 6], normal=lambda: 'Malachi 3:6')
        side = [lb._skeleton_word(word) for word in 'יעקב לא כליתם'.split()]
        with mock.patch.object(lb, '_scripture_index', lambda: index), mock.patch.object(
                lb, '_tanakh_ref_words', lambda name: verses[name].split()):
            verses['Isaiah 1:1'], words['Isaiah 1:1'] = 'יעקב לא דבר', 'יעקב לא דבר'
            self.assertFalse(lb._quoted_nowhere_else(ref, [side]))
            self.assertTrue(lb._quoted_nowhere_else(ref, [side], longest=3))

    def test_chapter_and_verse(self):
        for anchor in ('שם יב, ח', 'שם שם, יא', 'ושם כ"ב כ"ה', 'שם פסוק ו\'', 'שם פרק א\', י"ב', 'שם: מה', 'שם שם, יג-יד'):
            with self.subTest(anchor=anchor):
                self.assertEqual(self.verse(anchor), 'Leviticus 27:32')
        # "(שם ד)" may be a chapter or a verse, and "(שם)" any verse near by: only their words settle them.
        for anchor in ('שם', 'שם ד', 'שם ל"ד', 'שם שם'):
            with self.subTest(anchor=anchor):
                self.assertIsNone(self.verse(anchor))
                self.assertEqual(self.verse(anchor, proven=('Leviticus 27:32',)), 'Leviticus 27:32')
        self.assertIsNone(self.verse('שם ל"ד', target='Leviticus 27'))

    def test_what_the_sages_said_there_is_no_verse(self):
        for before in ('עוד אמרו ', 'ולכן ארז"ל ', 'וכדאיתא במדרש '):
            with self.subTest(before=before):
                self.assertIsNone(self.verse('שם ה, ז', before=before))

    def test_the_words_of_that_address_in_another_book(self):
        """"וכל מעשר בקר וצאן (ויקרא כז, לב) ... הזרוע (שם יח, ג)" is Deuteronomy 18:3."""
        read = lambda *verses, others=('Deuteronomy 18:3',): self.verse(
            'שם יח, ג', target='Leviticus 18:3', others=others, verses=[(name, '') for name in verses])
        self.assertEqual(read('Deuteronomy 18:3'), 'Deuteronomy 18:3')
        self.assertEqual(read('Deuteronomy 18:5'), 'Leviticus 18:3')
        self.assertEqual(read('Deuteronomy 18:3', others=('Numbers 18:3',)), 'Leviticus 18:3')


class QuoteFixtures:
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_hebrew_ref_words', lambda n: lb.hebrew_quote_words(VERSES.get(n, ''))).start()
        mock.patch.object(lb, '_hebrew_book_quote_text', lambda n: ' ' + BOOKS[n] + ' ').start()
        mock.patch.object(lb, '_tanakh_quote_books', lambda: tuple(
            (n, ' ' + words + ' ') for n, words in BOOKS.items())).start()


class QuotationEvidenceTest(QuoteFixtures, unittest.TestCase):

    def test_the_reported_niddah_citation_needs_the_actual_verse_words(self):
        text = 'שנאמר בְּנִדָּה <small>(ויקרא טו יט)</small> "שבעת ימים תהיה בנדתה"'
        raw = citation(text, text[text.index('בְּנִדָּה'):text.index('יט') + 2],
                       [('NAMED', 'בְּנִדָּה'), ('NAMED', 'ויקרא'), ('NUMBERED', 'טו'), ('NUMBERED', 'יט')]).raw_entity
        node = _Titles(_work('Niddah', 'Talmud'), _work('Mishnah Niddah', 'Mishnah'))
        linker = NS(_ref_resolver=NS(get_ref_part_title_trie=lambda: NS(
            get_continuations=lambda key, **_: (node if key == 'בנדה' else None, None))))
        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.LEAF_TRIE_ENTRY = _LEAF
        with mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module}):
            self.assertTrue(lb.lead_names_other_works(linker, raw, 1, Verse('Leviticus 15:19'), text))
            wrong = text.replace('שבעת ימים תהיה בנדתה', 'הבו לכם אנשים חכמים ונבנים')
            self.assertFalse(lb.lead_names_other_works(linker, raw, 1, Verse('Leviticus 15:19'), wrong))

    def test_a_title_that_is_part_of_the_quote_can_be_recovered(self):
        text = 'ויקרא (בראשית א ה) אלהים לאור יום ולחשך קרא לילה'
        end = text.index(')')
        self.assertTrue(lb.quoted_tanakh_address(Verse('Genesis 1:5'), text, 0, end, absorbed_lead=True))
        for after in ('', ' כי אדם כי יקריב מכם קרבן', ' אלהים לאור אחר'):
            wrong = text[:end + 1] + after
            self.assertFalse(lb.quoted_tanakh_address(Verse('Genesis 1:5'), wrong, 0, end, absorbed_lead=True))

    def test_html_attributes_do_not_supply_quotation_evidence(self):
        text = 'ויקרא (בראשית א ה) <span title="אלהים לאור יום ' + 'x' * 400 + '">קרבן אחר</span>'
        self.assertFalse(lb.quoted_tanakh_address(Verse('Genesis 1:5'), text, 0, text.index(')'), absorbed_lead=True))
        text = 'ויקרא (בראשית א ה) <span title="' + 'x' * 400 + '">אלהים לאור יום</span>'
        self.assertTrue(lb.quoted_tanakh_address(Verse('Genesis 1:5'), text, 0, text.index(')'), absorbed_lead=True))
        for quote in ('"', "'"):
            text = f'ויקרא (בראשית א ה) <span title={quote}> אלהים לאור יום{quote}>קרבן אחר</span>'
            self.assertFalse(lb.quoted_tanakh_address(
                Verse('Genesis 1:5'), text, 0, text.index(')'), absorbed_lead=True))
        # A ')' inside a tag after the NER span is not the citation's closing ')'.
        text = 'ויקרא (בראשית א ה<span title="> ) אלהים לאור יום">קרבן אחר</span>'
        self.assertFalse(lb.quoted_tanakh_address(
            Verse('Genesis 1:5'), text, 0, text.index('<'), absorbed_lead=True))

    def test_an_author_outside_the_ner_span_is_not_an_introducer(self):
        text = 'וכמו שכתב רש"י ז"ל בחומש (דברים א יג) שם דנבון דומה לשולחני תגר'
        start, end = text.index('בחומש'), text.index(')')
        self.assertFalse(lb.quoted_tanakh_address(Verse('Deuteronomy 1:13'), text, start, end, absorbed_lead=True))
        # Even quoting the verse after an author's name does not discard that name.
        text = 'וכמו שכתב רש"י ז"ל בחומש (דברים א יג) הבו לכם אנשים חכמים ונבנים'
        self.assertFalse(lb.quoted_tanakh_address(Verse('Deuteronomy 1:13'), text, start, end, absorbed_lead=True))

    def test_shared_biblical_formulas_are_not_positive_evidence(self):
        text = 'וירא ישראל את בני יוסף (שם שם ח)'
        rr = citation(text, 'שם שם ח', [('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'ח')], failed=True)
        with mock.patch.object(lb, '_hebrew_book_quote_text', return_value=(
                ' ' + VERSES['Genesis 48:8'] + ' ' + VERSES['Genesis 48:8'] + ' ')):
            self.assertIsNone(lb.contextual_ibid_ref(None, rr, text, *rr.raw_entity.span.range,
                                                     Verse('Genesis 48:13'), Verse))

    def test_adjacent_occurrences_share_a_boundary_but_are_still_ambiguous(self):
        with mock.patch.object(lb, '_hebrew_book_quote_text', return_value=' וירא ישראל את בני וירא ישראל את בני '):
            self.assertFalse(lb._unique_quote('Genesis', ('וירא', 'ישראל', 'את', 'בני')))

    def test_ibid_recovers_the_spelled_verse_and_never_changes_its_number(self):
        for address, expected in [('שם שם ח', 'Genesis 48:8'), ('שם מח ח', 'Genesis 48:8')]:
            text = f'וירא ישראל את בני יוסף ויאמר מי אלה ({address})'
            parts = [('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'ח')] if 'שם שם' in address else [
                ('IBID', 'שם'), ('NUMBERED', 'מח'), ('NUMBERED', 'ח')]
            rr = citation(text, address, parts, failed=True)
            target = lb.contextual_ibid_ref(None, rr, text, *rr.raw_entity.span.range, Verse('Genesis 48:13'), Verse)
            self.assertEqual(target.normal(), expected)
        wrong = 'וירא ישראל את בני יוסף (שם שם יב)'
        rr = citation(wrong, 'שם שם יב', [('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'יב')], failed=True)
        self.assertIsNone(lb.contextual_ibid_ref(None, rr, wrong, *rr.raw_entity.span.range,
                                               Verse('Genesis 48:13'), Verse))

    def test_maqaf_separates_words_and_offsets_are_not_normalized(self):
        self.assertEqual(lb.hebrew_quote_words('וַיַּרְא <b>אֶת־בְּנֵי</b> יוֹסֵף'), ('וירא', 'את', 'בני', 'יוסף'))
        self.assertEqual(lb.hebrew_quote_words('אֹתָ֖ם אַתֶּם אוֹתָם'), ('אותם', 'אתם', 'אותם'))


class CitationBoundaryTest(QuoteFixtures, unittest.TestCase):
    def book(self, batch_size, intervening=False):
        first = 'מפורש (בראשית מח יג)'
        second = 'וירא ישראל את בני יוסף ויאמר מי אלה (שם שם ח)'
        rows = [(0, first, None)]
        docs = {first: NS(resolved_refs=[citation(first, 'בראשית מח יג', [
            ('NAMED', 'בראשית'), ('NUMBERED', 'מח'), ('NUMBERED', 'יג')], [Verse('Genesis 48:13')])])}
        if intervening:
            bad = 'ועיין בספר שלא זוהה'
            rows.append((1, bad, None))
            docs[bad] = NS(resolved_refs=[citation(bad, 'בספר שלא זוהה', [('NAMED', 'בספר שלא זוהה')], failed=True)])
        rows.append((len(rows), second, None))
        docs[second] = NS(resolved_refs=[citation(second, 'שם שם ח', [
            ('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'ח')], [Verse('Genesis 48:8'), Verse('Leviticus 11:4')])])
        resolver = NS(_ibid_history=NS(last_refs=[]), reset_ibid_history=lambda: None)
        linker = NS(_ref_resolver=resolver, bulk_link=lambda texts, **_: [docs[t] for t in texts])
        with mock.patch.object(lb, 'BATCH_LINES', batch_size), \
                mock.patch.object(lb, 'clause_names_elsewhere', return_value=False):
            records, _ = lb.process_book(linker, lb.BookKey('Sefaria', 'אגדת בראשית'), rows,
                                         lambda _: None, lambda: None, context_ref_factory=Verse)
        return [(r.line_index, r.target_ref) for r in records]

    def test_recovery_is_identical_across_transport_boundaries(self):
        self.assertEqual(self.book(100), [(0, 'Genesis 48:13'), (1, 'Genesis 48:8')])
        self.assertEqual(self.book(1), self.book(100))

    def test_independent_unique_quotation_can_resolve_after_a_failure(self):
        self.assertEqual(self.book(100, intervening=True), [
            (0, 'Genesis 48:13'), (2, 'Genesis 48:8')])
        self.assertEqual(self.book(1, intervening=True), self.book(100, intervening=True))

    def test_checkpoint_preserves_the_exact_immediate_antecedent(self):
        ctx = lb.IbidContext()
        ref = Verse('Genesis 48:13')
        ctx.previous_citation = (9, 42, True, (), ref)
        key, batch = lb.BookKey('Sefaria', 'אגדת בראשית'), [(9, 'שורה', None)]
        state = ctx.state(key, 0, batch, 'a' * 64)
        restored = lb.IbidContext()
        restored.restore_state(state, Verse, key, 0, batch, 'a' * 64)
        self.assertEqual(restored.previous_citation[:4], (9, 42, True, ()))
        self.assertEqual(restored.previous_citation[4].normal(), ref.normal())
        for bad in ({}, {'line': 9}, {**state['previous_citation'], 'failed': 1},
                    {**state['previous_citation'], 'end': -1},
                    {**state['previous_citation'], 'refs': 'Genesis 48:13'}):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                restored.restore_state({**state, 'previous_citation': bad}, Verse, key, 0, batch, 'a' * 64)
            self.assertEqual(restored.previous_citation[4].normal(), ref.normal())
        without_previous = {k: v for k, v in state.items() if k != 'previous_citation'}
        with self.assertRaises(RuntimeError):
            restored.restore_state(without_previous, Verse, key, 0, batch, 'a' * 64)


class IndependentBiblicalQuoteTest(QuoteFixtures, unittest.TestCase):
    def recover(self, text, anchor, refs=(), failed=False, blocked=False):
        parts = [('IBID' if t == 'שם' else 'NUMBERED', t) for t in anchor.split()]
        rr = citation(text, anchor, parts, [Verse(r) for r in refs], failed)
        with mock.patch.object(lb, 'clause_names_elsewhere', return_value=blocked):
            ref = lb.quoted_biblical_ibid_ref(None, rr, text, *rr.raw_entity.span.range, Verse)
        return None if ref is None else ref.normal()

    def test_a_unique_quote_and_printed_chapter_verse_need_no_history(self):
        text = 'הוות לאביו בן כסיל ודלף טרד מדיני אשה (שם יט יג)'
        self.assertEqual(self.recover(text, 'שם יט יג', failed=True), 'Proverbs 19:13')
        self.assertIsNone(self.recover(text, 'שם יט יג', failed=True, blocked=True))

    def test_a_unique_quote_can_choose_only_a_resolver_supplied_chapter(self):
        text = 'וירא יוסף כי ישית אביו (שם שם יז)'
        self.assertEqual(self.recover(text, 'שם שם יז', ['Genesis 48:17', 'Leviticus 11:17']),
                         'Genesis 48:17')
        self.assertIsNone(self.recover(text, 'שם שם יז', failed=True))
        self.assertIsNone(self.recover(text, 'שם שם יז', ['Genesis 47:17', 'Leviticus 11:17']))

    def test_wrong_numbers_and_short_quotes_never_produce_an_address(self):
        for text, anchor in [
                ('הוות לאביו בן כסיל (שם יט יד)', 'שם יט יד'),
                ('הוות לאביו בן (שם יט יג)', 'שם יט יג'),
                ('הוות לאביו בן כסיל (שם שם יט יג)', 'שם שם יט יג')]:
            with self.subTest(text=text):
                self.assertIsNone(self.recover(text, anchor, failed=True))

    def test_a_phrase_repeated_in_another_book_is_not_unique(self):
        text = 'הוות לאביו בן כסיל (שם יט יג)'
        books = lb._tanakh_quote_books() + (('Other', ' הוות לאביו בן כסיל '),)
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=books):
            self.assertIsNone(self.recover(text, 'שם יט יג', failed=True))

    def test_quotes_of_different_books_on_the_two_sides_are_ambiguous(self):
        text = 'הוות לאביו בן כסיל (שם יט יג) וירא ישראל את בני יוסף'
        self.assertIsNone(self.recover(text, 'שם יט יג', failed=True))

    def test_a_short_two_verse_quote_keeps_its_printed_start_address(self):
        text = VERSES['Proverbs 19:13'] + '. ' + VERSES['Proverbs 19:14'] + '. (שם יט יג)'
        self.assertEqual(self.recover(text, 'שם יט יג', failed=True), 'Proverbs 19:13')
        # The same words behind another citation cannot identify the current one.
        text = VERSES['Proverbs 19:13'] + ' (שם יט יד) פירוש הדברים (שם יט יג)'
        self.assertIsNone(self.recover(text, 'שם יט יג', failed=True))

    def test_only_proven_quoted_tokens_lose_their_title_reading(self):
        words = ['רש"י', 'הוות', 'לאביו', 'בן', 'כסיל', 'כתב', 'בית']
        self.assertEqual(lb.unquoted_clause_words(words, {' הוות לאביו בן כסיל '}),
                         ['רש"י', 'כתב', 'בית'])


class ExplicitListsTest(unittest.TestCase):
    def split(self, text, resolve):
        anchor = 'ויקרא יא ד, דברים יד ז'
        rr = citation(text, anchor, [('NAMED', 'ויקרא'), ('NUMBERED', 'יא'), ('NUMBERED', 'ד'),
                                     ('NAMED', 'דברים'), ('NUMBERED', 'יד'), ('NUMBERED', 'ז')], failed=True)
        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.RawRef = Raw
        linker = NS(_ref_resolver=NS(resolve_raw_ref=resolve))
        with mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module}):
            return lb.split_explicit_verses(linker, rr, text)

    def test_two_explicit_refs_keep_separate_original_offsets(self):
        text = '😀 <b>גמל גמל</b> (ויקרא יא ד, דברים יד ז)'
        seen = []
        def resolve(context, raw):
            self.assertIsNone(context)
            seen.append(raw.span.text)
            target = {'ויקרא יא ד': 'Leviticus 11:4', 'דברים יד ז': 'Deuteronomy 14:7'}[raw.span.text]
            return NS(is_ambiguous=False, ref=Verse(target), context_type=None)
        found = self.split(text, resolve)
        self.assertEqual(seen, ['ויקרא יא ד', 'דברים יד ז'])
        self.assertEqual([r.ref.normal() for r in found], ['Leviticus 11:4', 'Deuteronomy 14:7'])
        self.assertEqual([text[s:e] for s, e in (r.raw_entity.span.range for r in found)], seen)
        self.assertTrue(all(r.text_rebuilt for r in found))

    def test_a_group_with_an_unresolved_or_contradicted_address_rejects_the_split(self):
        for target in ('Genesis 48:8', None):
            def resolve(_context, _raw):
                return None if target is None else NS(is_ambiguous=False, ref=Verse(target), context_type=None)
            self.assertEqual(self.split('(ויקרא יא ד, דברים יד ז)', resolve), ())

    def test_lists_use_the_normal_record_path_and_keep_legacy_history_unchanged(self):
        text = '😀 <b>גמל גמל</b> (ויקרא יא ד, דברים יד ז)'
        anchor = 'ויקרא יא ד, דברים יד ז'
        rr = citation(text, anchor, [('NAMED', 'ויקרא'), ('NUMBERED', 'יא'), ('NUMBERED', 'ד'),
                                    ('NAMED', 'דברים'), ('NUMBERED', 'יד'), ('NUMBERED', 'ז')], failed=True)
        def resolve(_context, raw):
            target = {'ויקרא יא ד': 'Leviticus 11:4', 'דברים יד ז': 'Deuteronomy 14:7'}[raw.span.text]
            return NS(is_ambiguous=False, ref=Verse(target), context_type=None)
        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.RawRef = Raw
        linker = NS(_ref_resolver=NS(resolve_raw_ref=resolve),
                    bulk_link=lambda *_args, **_kw: [NS(resolved_refs=[rr])])
        previous = Verse('Genesis 48:13')
        history = NS(last_emitted_ref=previous, previous_citation=None, resolve=lambda _l, f: f())
        with mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module}):
            records, _ = lb.process_batch(linker, lb.BookKey('test', 'test'), [(4, text, None)],
                                           lambda _: None, context_ref_factory=Verse, ibid_context=history)
        self.assertEqual(len(records), 2)
        for record, label in zip(records, ['ויקרא יא ד', 'דברים יד ז']):
            s = text.index(label)
            self.assertEqual(record.start, len(text[:s].encode('utf-16-le')) // 2)
            self.assertEqual(record.end, len(text[:s + len(label)].encode('utf-16-le')) // 2)
            self.assertEqual(record.source_hash, lb.content_hash(text))
        self.assertIs(history.last_emitted_ref, previous)
        self.assertEqual(history.previous_citation[4].normal(), 'Deuteronomy 14:7')


class BiblicalCorpusTest(unittest.TestCase):
    def corpus(self, count, empty=False):
        indexes = [NS(title=str(i), categories=['Tanakh', 'Torah']) for i in range(count)]
        indexes.append(NS(title='ancillary complex work', categories=['Tanakh', 'Masorah']))
        model = types.ModuleType('sefaria.model')
        model.library = NS(get_indexes_in_category=lambda *a, **kw: indexes)
        lb._tanakh_quote_books.cache_clear()
        self.addCleanup(lb._tanakh_quote_books.cache_clear)
        def text(title):
            self.assertNotEqual(title, 'ancillary complex work')
            return '' if empty and title == '0' else ' quoted text '
        with mock.patch.dict(sys.modules, {'sefaria.model': model}), \
                mock.patch.object(lb, '_hebrew_book_quote_text', side_effect=text):
            return lb._tanakh_quote_books()

    def test_global_evidence_requires_every_base_book_and_excludes_ancillary_works(self):
        self.assertEqual(len(self.corpus(39)), 39)
        self.assertEqual(self.corpus(38), ())
        self.assertEqual(self.corpus(39, empty=True), ())


class NamedCommentaryTest(unittest.TestCase):
    def relative(self, before, anchor, blocked, after=') המשך הדברים'):
        text = before + anchor + after
        rr = citation(text, anchor, [('RELATIVE', 'לעיל'), ('NUMBERED', 'דף ח.')], failed=True)
        linker = NS(bulk_link=lambda *_a, **_kw: [NS(resolved_refs=[rr])])
        guard = mock.Mock(return_value=blocked)
        with mock.patch.object(lb, 'own_tractate_relative_ref', return_value=(
                TalmudRef('Shabbat 8a'), 'above')), \
                mock.patch.object(lb, 'clause_names_elsewhere', guard):
            records, _ = lb.process_batch(linker, lb.BookKey('MoreBooks', 'ספר'),
                                         [(0, text, None)], lambda _: None,
                                         context_ref_factory=TalmudRef)
        return records, guard

    def test_a_commentary_before_a_relative_parenthesis_is_not_gemara(self):
        for before in ('וכמו שכתב הרא"ש ז"ל ', 'ועיין בר"ן ז"ל ', 'ועיין רשב"א ז"ל '):
            with self.subTest(before=before):
                records, guard = self.relative(before, 'לעיל (דף ח.', blocked=True)
                self.assertEqual(records, [])
                self.assertIn('ז"ל', guard.call_args.args[1])

    def test_a_neutral_relative_parenthesis_still_recovers(self):
        records, guard = self.relative('כמבואר ', 'לעיל (דף ח.', blocked=False)
        self.assertEqual([r.target_ref for r in records], ['Shabbat 8a'])
        guard.assert_called_once()

    def test_the_talmuds_own_voice_is_gemara_whoever_is_named_before(self):
        with mock.patch.object(lb, '_fused_daf_books', return_value=(('Shabbat', ('שבת',)), ('Yevamot', ('יבמות',)))):
            records, guard = self.relative('לפי מה שכתב הרא"ש בזה כדאמרינן ', 'לעיל (דף ח.', blocked=True)
            self.assertEqual([r.target_ref for r in records], ['Shabbat 8a'])
            guard.assert_not_called()
            records, _ = self.relative('ביבמות כדאמרינן ', 'לעיל (דף ח.', blocked=True)
            self.assertEqual(records, [])

    def test_preexisting_whole_anchor_relative_forms_keep_their_behavior(self):
        records, guard = self.relative('כדאמרינן ', 'לעיל דף ח.', blocked=True)
        self.assertEqual([r.target_ref for r in records], ['Shabbat 8a'])
        guard.assert_not_called()

    def test_a_dh_outside_the_relative_ner_span_is_not_gemara(self):
        for tail in (') [בד"ה בדרבנן וכו\']', ') בד״ה בדרבנן', '</small>) <b>[בד"ה בדרבנן]</b>'):
            with self.subTest(tail=tail):
                records, _ = self.relative('כדמוכח ', 'לעיל (דף ח.', False, tail)
                self.assertEqual(records, [])
        records, _ = self.relative('כדמוכח ', 'לעיל (דף ח.', False, ') גבי הדין הזה')
        self.assertEqual([r.target_ref for r in records], ['Shabbat 8a'])

    def test_a_named_rashi_target_is_never_replaced_by_gemara(self):
        text = 'רש"י (דף כא.)'
        rr = _candidates('Rashi on Gittin 21a')
        rr.raw_entity = NS(raw_ref_parts=[NS(type=NS(name='NAMED'), text='רש"י'),
                                          NS(type=NS(name='NUMBERED'), text='דף כא.')])
        self.assertIsNone(lb.own_tractate_daf_ref(
            rr, text, 0, len(text), TalmudRef('Rashi on Gittin 18a:1:1'), TalmudRef))

    def test_own_tractate_ibid_guard_is_independent_of_batch_size(self):
        rows = [(0, 'כדאיתא (דף ג.) בענין זה', 'Tosafot on Shabbat 18a:1:1'),
                (1, 'וכן אמרו שם (דף כא.) בענין זה', 'Tosafot on Shabbat 18a:1:1')]
        def run(size):
            docs = {}
            for li, text, _ctx in rows:
                anchor = 'דף ג.' if li == 0 else 'שם (דף כא.'
                rr = _candidates('Shabbat 3a' if li == 0 else 'Shabbat 21a',
                                 'Tosafot on Shabbat 3a' if li == 0 else 'Tosafot on Shabbat 21a')
                rr.resolution_failed, rr.context_type = False, None
                at = text.index(anchor)
                rr.raw_entity = NS(span=NS(range=(at, at + len(anchor))), raw_ref_parts=[
                    NS(type=NS(name=p)) for p in (['NUMBERED'] if li == 0 else ['IBID', 'NUMBERED'])])
                docs[text] = NS(resolved_refs=[rr])
            linker = NS(_ref_resolver=NS(_ibid_history=NS(last_refs=[]), reset_ibid_history=lambda: None),
                        bulk_link=lambda texts, **_: [docs[t] for t in texts])
            with mock.patch.multiple(lb, BATCH_LINES=size, clause_names_elsewhere=lambda *_: False):
                records, _ = lb.process_book(linker, lb.BookKey('Sefaria', 'תוספות על שבת'), rows,
                                             lambda _: None, lambda: None, context_ref_factory=TalmudRef)
            return [(r.line_index, r.target_ref) for r in records]
        self.assertEqual(run(100), [(0, 'Shabbat 3a'), (1, 'Shabbat 21a')])
        self.assertEqual(run(1), run(100))


if __name__ == '__main__':
    unittest.main()
