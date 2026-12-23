"""Otzaria/otzaria#6755: Tanakh citations lost to prefix collisions and relative words.

Ibn Ezra on Exodus 16:25 prints "(דבר' ט א)", "(דבר' כג יא)" and
"(למעלה יב טו)". Sefaria reads "דבר'" both as Deuteronomy and as "ד" +
"בר'" (Genesis) and leaves "למעלה" unresolved, so all three were dropped.
These tests use controlled NER parts and resolver candidates; the real model
and resolver are exercised by the paired complete-book replay in the PR notes.
"""
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, Part, Raw, Span

NS = types.SimpleNamespace

VERSES = {
    'Exodus 12:14': 'והיה היום הזה לכם לזכרון וחגתם אתו חג ליהוה לדרתיכם חקת עולם תחגהו',
    'Exodus 12:15': 'שבעת ימים מצות תאכלו אך ביום הראשון תשביתו שאר מבתיכם כי כל אכל חמץ '
                    'ונכרתה הנפש ההוא מישראל מיום הראשן עד יום השבעי',
    'Exodus 12:18': 'בראשן בארבעה עשר יום לחדש בערב תאכלו מצת עד יום האחד ועשרים לחדש בערב',
    'Exodus 21:2': 'כי תקנה עבד עברי שש שנים יעבד ובשבעת יצא לחפשי חנם',
    'Exodus 23:24': 'לא תשתחוה לאלהיהם ולא תעבדם ולא תעשה כמעשיהם כי הרס תהרסם ושבר תשבר מצבתיהם',
    'Exodus 22:6': 'כי יתן איש אל רעהו כסף או כלים לשמר וגנב מבית האיש אם ימצא הגנב ישלם שנים',
    'Exodus 22:9': 'כי יתן איש אל רעהו חמור או שור או שה וכל בהמה לשמר ומת או נשבר או נשבה אין ראה',
    'Genesis 1:20': 'ויאמר אלהים ישרצו המים שרץ נפש חיה ועוף יעופף על הארץ על פני רקיע השמים',
    'Genesis 1:24': 'ויאמר אלהים תוצא הארץ נפש חיה למינה בהמה ורמש וחיתו ארץ למינה ויהי כן',
    'Genesis 26:5': 'עקב אשר שמע אברהם בקלי וישמר משמרתי מצותי חקותי ותורתי',
    'Genesis 44:8': 'הן כסף אשר מצאנו בפי אמתחתינו השיבנו אליך מארץ כנען ואיך נגנב מבית אדניך כסף או זהב',
    'Isaiah 10:34': 'ונקף סבכי היער בברזל והלבנון באדיר יפול',
    'Isaiah 17:5': 'והיה כאסף קציר קמה וזרעו שבלים יקצור והיה כמלקט שבלים בעמק רפאים',
    'Isaiah 17:6': 'ונשאר בו עוללת כנקף זית שנים שלשה גרגרים בראש אמיר ארבעה חמשה בסעפיה פריה',
    'Isaiah 17:7': 'ביום ההוא ישעה האדם על עשהו ועיניו אל קדוש ישראל תראינה',
    'Isaiah 10:6': 'בגוי חנף אשלחנו ועל עם עברתי אצונו לשלל שלל ולבז בז',
}
BOOK_CATEGORY = {'Genesis': 'Torah', 'Exodus': 'Torah', 'Numbers': 'Torah', 'Deuteronomy': 'Torah',
                 'Isaiah': 'Prophets',
                 'II Kings': 'Prophets', 'I Samuel': 'Prophets', 'II Samuel': 'Prophets', 'I Kings': 'Prophets',
                 'Psalms': 'Writings', 'I Chronicles': 'Writings'}


CHAPTER_COUNT = {'Genesis': 50, 'Exodus': 40, 'Numbers': 36, 'Deuteronomy': 34, 'Isaiah': 66, 'II Kings': 25,
                 'I Samuel': 31, 'II Samuel': 24, 'I Kings': 22, 'Psalms': 150, 'I Chronicles': 29}


def _check_chapter(title, sections):
    """Sefaria raises "Isaiah ends at Chapter 66." for a chapter past the book's end."""
    if sections and sections[0] > CHAPTER_COUNT[title]:
        raise InputError(f'{title} ends at Chapter {CHAPTER_COUNT[title]}.')


def _book(title):
    return NS(title=title, categories=['Tanakh', BOOK_CATEGORY[title]], dependence=None, base_text_titles=[])


class TRef:
    """A Sefaria Ref stand-in for Tanakh books, chapters, verses and commentary lines."""

    def __init__(self, index, sections=(), node=None):
        if isinstance(index, str):  # target_has_text re-parses a schema-backed normal form
            parsed = factory(index)
            index, sections, node = parsed.index, parsed.sections, parsed.index_node
        self.index, self.sections, self.toSections = index, list(sections), list(sections)
        self.index_node = node

    def normal(self):
        return self.index.title + (' ' + ':'.join(map(str, self.sections)) if self.sections else '')

    def is_empty(self):
        return len(self.sections) == 2 and self.normal() not in VERSES

    def is_range(self):
        return False

    def is_talmud(self):
        return False

    def all_segment_refs(self):
        prefix = self.normal() + ':'
        return [factory(key) for key in VERSES if key.startswith(prefix)]

    def subref(self, number):
        return factory(f'{self.normal()}:{number}')


def _node(address_types, title=None, parent=None, full_title=None, section_names=None):
    # Sefaria's own section names: "Pasuk" is a verse; Mechokekei Yehudah's Integer is a note.
    names = section_names or (['Chapter', 'Verse', 'Comment'] if address_types[1:2] == ['Pasuk']
                              else ['Chapter', 'Comment', 'Paragraph'])
    return NS(addressTypes=address_types, parent=parent, sectionNames=names,
              get_primary_title=lambda lang: title, full_title=lambda lang: full_title)


_ROOT = NS(addressTypes=[], parent=None, get_primary_title=lambda lang: None)
COMMENTARIES = {
    'Ibn Ezra on Exodus': (NS(title='Ibn Ezra on Exodus', dependence='Commentary', base_text_titles=['Exodus'],
                              categories=['Tanakh', 'Rishonim on Tanakh', 'Ibn Ezra', 'Torah']),
                           _node(['Perek', 'Pasuk', 'Integer'], full_title='Ibn Ezra on Exodus')),
    'Gur Aryeh on Bereishit': (NS(title='Gur Aryeh on Bereishit', dependence='Commentary',
                                  base_text_titles=['Genesis'],
                                  categories=['Tanakh', 'Acharonim on Tanakh', 'Gur Aryeh', 'Torah']),
                               _node(['Perek', 'Pasuk', 'Integer'], full_title='Gur Aryeh on Bereishit')),
    'Metzudat Zion on Isaiah': (NS(title='Metzudat Zion on Isaiah', dependence='Commentary',
                                   base_text_titles=['Isaiah'],
                                   categories=['Tanakh', 'Acharonim on Tanakh', 'Metzudat Zion', 'Prophets']),
                                _node(['Perek', 'Pasuk', 'Integer'])),
    'Metzudat Zion on Psalms': (NS(title='Metzudat Zion on Psalms', dependence='Commentary',
                                   base_text_titles=['Psalms'],
                                   categories=['Tanakh', 'Acharonim on Tanakh', 'Metzudat Zion', 'Writings']),
                                _node(['Perek', 'Pasuk', 'Integer'])),
    'Ramban on Deuteronomy': (NS(title='Ramban on Deuteronomy', dependence='Commentary',
                                 base_text_titles=['Deuteronomy'],
                                 categories=['Tanakh', 'Rishonim on Tanakh', 'Ramban', 'Torah']),
                              _node(['Perek', 'Pasuk', 'Integer'], full_title='Ramban on Deuteronomy')),
    'Gur Aryeh on Shemot': (NS(title='Gur Aryeh on Shemot', dependence='Commentary', base_text_titles=['Exodus'],
                               categories=['Tanakh', 'Acharonim on Tanakh', 'Gur Aryeh', 'Torah']),
                            _node(['Perek', 'Pasuk', 'Integer'], full_title='Gur Aryeh on Shemot')),
    'Gur Aryeh on Bamidbar': (NS(title='Gur Aryeh on Bamidbar', dependence='Commentary', base_text_titles=['Numbers'],
                                 categories=['Tanakh', 'Acharonim on Tanakh', 'Gur Aryeh', 'Torah']),
                              _node(['Perek', 'Pasuk', 'Integer'], full_title='Gur Aryeh on Bamidbar')),
    'Ramban on Exodus': (NS(title='Ramban on Exodus', dependence='Commentary', base_text_titles=['Exodus'],
                            categories=['Tanakh', 'Rishonim on Tanakh', 'Ramban', 'Torah']),
                         _node(['Perek', 'Pasuk', 'Integer'], full_title='Ramban on Exodus')),
    # Second level is a note number, not a verse: Sefaria labels it Integer.
    'Mechokekei Yehudah; Yahel Ohr, Exodus': (
        NS(title='Mechokekei Yehudah; Yahel Ohr', dependence='commentary',
           base_text_titles=['Genesis', 'Exodus', 'Ibn Ezra on Genesis'],
           categories=['Tanakh', 'Acharonim on Tanakh', 'Mechokekei Yehudah']),
        _node(['Perek', 'Integer', 'Integer'], 'Exodus', _ROOT)),
    'Siftei Chakhamim, Genesis': (
        NS(title='Siftei Chakhamim', dependence='Commentary',
           base_text_titles=['Rashi on Genesis', 'Rashi on Exodus'],
           categories=['Tanakh', 'Acharonim on Tanakh', 'Siftei Chakhamim']),
        _node(['Perek', 'Integer', 'Integer'], 'Genesis', _ROOT, 'Siftei Chakhamim, Genesis',
              ['Chapter', 'Verse', 'Comment'])),
}


InputError = type('InputError', (Exception,), {'__module__': 'sefaria.system.exceptions'})


def factory(text):
    for title, (index, node) in COMMENTARIES.items():
        if text == title:  # the whole commentary
            return TRef(index, [], node)
        if text.startswith(title + ' '):
            return TRef(index, [int(n) for n in text[len(title) + 1:].split(':')], node)
    title, _, numbers = text.rpartition(' ')
    if not title or not numbers[:1].isdigit():
        title, numbers = text, ''
    if title not in BOOK_CATEGORY:
        raise InputError(text)
    sections = [int(n) for n in numbers.split(':')] if numbers else []
    _check_chapter(title, sections)
    return TRef(_book(title), sections)


def citation(content, anchor, parts, *, refs=(), failed=False, occurrence=0):
    start = -1
    for _ in range(occurrence + 1):
        start = content.index(anchor, start + 1)
    found, cursor = [], 0
    for kind, text in parts:
        at = anchor.index(text, cursor)
        found.append(Part(kind, text, at, at + len(text)))
        cursor = at + len(text)
    raw = Raw(Span(content, start, start + len(anchor)), 'he', found)
    resolved = [NS(ref=r, context_type=None) for r in refs]
    return NS(raw_entity=raw, resolution_failed=failed, is_ambiguous=len(refs) > 1,
              ref=refs[0] if len(refs) == 1 else None, context_type=None, resolved_raw_refs=resolved)


def _ref_words(normal):
    """A verse's words, or a chapter's (its verses in order)."""
    if normal in VERSES:
        return lb.hebrew_quote_words(VERSES[normal])
    title, _, numbers = normal.rpartition(' ')
    if title in CHAPTER_COUNT:
        _check_chapter(title, [int(n) for n in numbers.split(':')])
    verses = sorted((int(key.rpartition(':')[2]), text) for key, text in VERSES.items()
                    if key.rpartition(':')[0] == normal)
    return lb.hebrew_quote_words(' '.join(text for _n, text in verses))


def _skeleton_index():
    """The Tanakh verses of this module, standing in for the complete 39 books."""
    books = {title: [] for title in BOOK_CATEGORY}
    for key, text in sorted(VERSES.items()):
        title = key.rpartition(' ')[0]
        if title in BOOK_CATEGORY:
            words = [lb._skeleton_word(word) for word in lb.hebrew_quote_words(text)]
            books.setdefault(title, []).append((key, ' '.join(words)))
    return lb._skeleton_index_from(books)


def _whole_commentary(title):
    """_commentary_skeleton_text over this module's commentary texts."""
    texts = [text for key, text in sorted(VERSES.items()) if key.startswith(title + ' ')]
    return ' ' + ' '.join(lb._skeleton_word(word) for text in texts for word in lb.hebrew_quote_words(text)) + ' '


# The Targumim on a book, by title (lb._targum_titles); none unless a test lists them.
TARGUMIM = {}
# The bold headings of a commentary on a verse (lb._commentary_headings), by its normal form.
HEADINGS = {'Ibn Ezra on Deuteronomy 32:8': ('בהנחל עליון גוים',)}


class Fixtures:
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_hebrew_ref_words', _ref_words).start()
        mock.patch.object(lb, '_tanakh_ref_words', _ref_words).start()
        mock.patch.object(lb, '_tanakh_skeleton_index', _skeleton_index).start()
        # Siftei Chakhamim numbers the book's verses (Sefaria names the level Verse).
        mock.patch.object(lb, '_verse_numbering_fits', lambda title, book, chapter: True).start()
        mock.patch.object(lb, '_commentary_skeleton_text', _whole_commentary).start()
        mock.patch.object(lb, '_targum_titles', lambda book: TARGUMIM.get(book, ())).start()
        mock.patch.object(lb, '_targum_words', _ref_words).start()
        mock.patch.object(lb, '_commentary_headings', lambda normal: tuple(
            tuple(lb._skeleton_word(word) for word in heading.split()) for heading in HEADINGS.get(normal, ()))).start()
        lb._chapter_verse_refs.cache_clear()
        self.addCleanup(lb._chapter_verse_refs.cache_clear)
        lb._TARGET_TEXT_CACHE.clear()  # availability is memoized by normal form
        self.addCleanup(lb._TARGET_TEXT_CACHE.clear)
        aliases = {
            'Deuteronomy': {"דבר'", "דברים", "דב'"},
            'Genesis': {"בר'", "בראשית", "ברא'"},
            'Mishnah Berakhot': {"בר'", "ברכות"},
            'Berakhot': {"בר'", "ברכות"},
            'I Samuel': {'שמ"א', 'שמואל א'},
            'II Samuel': {'שמ"ב', 'שמואל ב'},
            'I Kings': {'מ"א', 'מלכים א'},
            'Magen Avraham': {'מ"א'},
            'II Kings': {'מ"ב', 'מלכים ב'},
            'Mishnah Berurah': {'מ"ב', 'משנה ברורה'},
            'Megillah': {"מגי'", "מגילה"},
            'Numbers': {"במד'", "במדבר"},
            'Middot': {"מד'", "מדות"},
            'Gittin': {"גי'", "גיטין"},
        }
        mock.patch.object(lb, '_index_he_aliases', lambda title: frozenset(aliases.get(title, ()))).start()
        prefixes = ('ד', 'ה', 'ו', 'ב', 'ל', 'מ', 'ש', 'כ')
        mock.patch.object(lb, '_prefix_stripped_names',
                          lambda name: [name[1:]] if name[:1] in prefixes and len(name) > 1 else []).start()


def _other(title, sections, category='Talmud'):
    index = NS(title=title, categories=[category, 'Bavli', 'Seder Zeraim'], dependence=None, base_text_titles=[])
    return TRef(index, sections)


class ExactAliasTest(Fixtures, unittest.TestCase):
    def pick(self, name, refs, parts=None):
        text = f'אתה עובר היום ({name} ט א) אל'
        rr = citation(text, f'{name} ט א', parts or [('NAMED', name), ('NUMBERED', 'ט'), ('NUMBERED', 'א')],
                      refs=refs)
        found = lb.exact_alias_ref(rr, text)
        return None if found is None else found.normal()

    def test_the_reported_prefix_collisions_choose_the_complete_name(self):
        self.assertEqual(self.pick("דבר'", [factory('Genesis 23:11'), factory('Deuteronomy 23:11')]),
                         'Deuteronomy 23:11')
        self.assertEqual(self.pick("דבר'", [factory('Genesis 9:1'), factory('Deuteronomy 9:1'),
                                            _other('Mishnah Berakhot', [9, 1], 'Mishnah'),
                                            _other('Berakhot', [17])]), 'Deuteronomy 9:1')
        # The gershayim spelling is the same name.
        self.assertEqual(self.pick("דבר׳", [factory('Genesis 23:11'), factory('Deuteronomy 23:11')]),
                         'Deuteronomy 23:11')
        self.assertEqual(self.pick('שמ"א', [factory('I Samuel 2:6'), factory('I Kings 2:6')]), 'I Samuel 2:6')

    def test_two_complete_names_or_an_unexplained_candidate_stay_dropped(self):
        both = [factory('II Kings 4:25'), _other('Mishnah Berurah', [4, 25], 'Halakhah')]
        self.assertIsNone(self.pick('מ"ב', both))
        # Isaiah is not reached by stripping a prefix from "דבר'".
        BOOK_CATEGORY['Isaiah'] = 'Prophets'
        self.assertIsNone(self.pick("דבר'", [factory('Deuteronomy 9:1'), factory('Isaiah 10:6')]))
        # The same book twice is an address question, not a name collision.
        self.assertIsNone(self.pick("דבר'", [factory('Deuteronomy 9:1'), factory('Deuteronomy 9:2')]))

    def test_only_a_tanakh_book_with_printed_numbers_is_chosen(self):
        megillah = _other('Megillah', [5])
        self.assertIsNone(self.pick("מגי'", [megillah, _other('Gittin', [5])]))
        self.assertIsNone(self.pick("דבר'", [factory('Genesis 9:1'), factory('Deuteronomy 9:1')],
                                    parts=[('NAMED', "דבר'"), ('IBID', 'ט'), ('NUMBERED', 'א')]))
        text = 'אתה עובר היום (דבר\' ט א) אל'
        rr = citation(text, "דבר' ט א", [('NAMED', "דבר'"), ('NUMBERED', 'ט'), ('NUMBERED', 'א')],
                      refs=[factory('Genesis 9:1'), factory('Deuteronomy 9:1')])
        self.assertEqual(lb.exact_alias_ref(rr, text).normal(), 'Deuteronomy 9:1')
        self.assertIsNone(lb.exact_alias_ref(rr))  # without the line nothing is proved
        rr.resolved_raw_refs[1].context_type = NS(name='IBID')
        self.assertIsNone(lb.exact_alias_ref(rr, text))
        rr.resolved_raw_refs[1].context_type = None
        rr.resolution_failed = True
        self.assertIsNone(lb.exact_alias_ref(rr, text))

    def test_section_markers_are_not_verse_numbers(self):
        # Likutei Torah: "עיין בע״ח (שמ״א פ״ג)" is Etz Chaim, gate 41, chapter 3.
        refs = [factory('I Samuel 3'), factory('I Kings 3')]
        for number in ('פ"ג', 'ספ"ג', 'פרק ג', "פ' ג"):
            with self.subTest(number=number):
                text = f'עיין בע"ח (שמ"א {number})'
                rr = citation(text, f'שמ"א {number}', [('NAMED', 'שמ"א'), ('NUMBERED', number)], refs=refs)
                self.assertIsNone(lb.exact_alias_ref(rr, text))
        text = 'מלחמת דוד וגלית (שמ"א יז)'
        rr = citation(text, 'שמ"א יז', [('NAMED', 'שמ"א'), ('NUMBERED', 'יז')],
                      refs=[factory('I Samuel 17'), factory('I Kings 17')])
        self.assertEqual(lb.exact_alias_ref(rr, text).normal(), 'I Samuel 17')

    def test_a_quotation_of_another_candidate_vetoes_the_complete_name(self):
        # Chemdat Yamim prints "(שמ"א ה,י)" after a quotation of I Kings 5:10.
        verses = {'I Kings 5:10': 'ותרב חכמת שלמה מחכמת כל בני קדם ומכל חכמת מצרים',
                  'I Samuel 5:10': 'וישלחו את ארון האלהים עקרון ויהי כבוא ארון האלהים עקרון'}
        refs = [factory('I Samuel 5:10'), factory('I Kings 5:10')]
        with mock.patch.dict(VERSES, verses):
            for text, expected in [
                    ('ד"א ותרב חכמת שלמה מחכמת בני קדם (שמ"א ה,י).', None),
                    ('ד"א <b>ותרב חכמת שלמה</b> (שמ"א ה,י).', None),
                    ('שנאמר וישלחו את ארון האלהים עקרון (שמ"א ה,י).', 'I Samuel 5:10'),
                    # No quotation either way: the complete name stands.
                    ('ועיין שם (שמ"א ה,י).', 'I Samuel 5:10')]:
                with self.subTest(text=text):
                    rr = citation(text, 'שמ"א ה,י', [('NAMED', 'שמ"א'), ('NUMBERED', 'ה'), ('NUMBERED', 'י')],
                                  refs=refs)
                    found = lb.exact_alias_ref(rr, text)
                    self.assertEqual(None if found is None else found.normal(), expected)

    def test_catalog_errors_fail_closed_and_database_errors_fail_loudly(self):
        refs = [factory('Genesis 9:1'), factory('Deuteronomy 9:1')]
        missing = type('BookNameError', (Exception,), {'__module__': 'sefaria.system.exceptions'})
        with mock.patch.object(lb, '_index_he_aliases', side_effect=missing):
            self.assertIsNone(self.pick("דבר'", refs))
        with mock.patch.object(lb, '_index_he_aliases', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.pick("דבר'", refs)


class ParenthesizedAliasTest(Fixtures, unittest.TestCase):
    """A lead joined to the parenthesis by the NER: the address alone hits the same collision."""

    def resolve(self, refs):
        import sys
        text = "וכן לקמן (דבר' ט א) אל"
        rr = citation(text, "לקמן (דבר' ט א", [('RELATIVE', 'לקמן'), ('NAMED', "דבר'"),
                                                 ('NUMBERED', 'ט'), ('NUMBERED', 'א')], failed=True)

        def resolve_raw_ref(_context, raw):
            return NS(is_ambiguous=len(refs) > 1, ref=refs[0] if len(refs) == 1 else None, context_type=None,
                      raw_entity=raw, resolved_raw_refs=[NS(ref=r, context_type=None) for r in refs])
        linker = NS(_ref_resolver=NS(resolve_raw_ref=resolve_raw_ref))
        ref_part = types.ModuleType('sefaria.model.linker.ref_part')
        ref_part.RawRef = lambda span, lang, parts: NS(span=span, lang=lang, raw_ref_parts=parts)
        with mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': ref_part}), \
                mock.patch.object(lb, '_book_chapters', return_value=()):
            found = lb.parenthesized_address(linker, rr, text, None)
        return None if found is None else (found[0].normal(), text[slice(*found[1])])

    def test_the_address_chooses_its_complete_name(self):
        self.assertEqual(self.resolve([factory('Genesis 9:1'), factory('Deuteronomy 9:1')]),
                         ('Deuteronomy 9:1', "דבר' ט א"))
        self.assertIsNone(self.resolve([factory('II Kings 4:25'), _other('Mishnah Berurah', [4, 25], 'Halakhah')]))


def _source(context):
    return factory(context)


class TanakhRelativeTest(Fixtures, unittest.TestCase):
    ISSUE = ('והנה מצינו שאמר שבעת ימים מצות תאכלו (למעלה יב טו) ופירש כי זה המספר '
             'מארבעה עשר לחדש בערב (שם שם יח), וכתוב')

    def recover(self, text, anchor, context, parts=None, occurrence=0):
        rr = citation(text, anchor, parts or [('NAMED', anchor.split()[0])], failed=True, occurrence=occurrence)
        found = lb.tanakh_relative_ref(rr, text, *rr.raw_entity.span.range, _source(context), factory)
        return None if found is None else (found[0].normal(), found[1])

    def test_the_reported_ibn_ezra_citation(self):
        self.assertEqual(self.recover(self.ISSUE, 'למעלה יב טו', 'Ibn Ezra on Exodus 16:25:1'),
                         ('Exodus 12:15', 'above'))

    def test_square_brackets_are_the_same_parenthesis(self):
        # Ibn Ezra on Isaiah prints "כאשר כונן להשחית [לעיל י"ג]" (fifth review).
        text = self.ISSUE.replace('(למעלה יב טו)', '[למעלה יב טו]')
        self.assertEqual(self.recover(text, 'למעלה יב טו', 'Ibn Ezra on Exodus 16:25:1'), ('Exodus 12:15', 'above'))
        for unmatched in ('(למעלה יב טו]', '[למעלה יב טו)'):
            with self.subTest(unmatched=unmatched):
                text = self.ISSUE.replace('(למעלה יב טו)', unmatched)
                self.assertIsNone(self.recover(text, 'למעלה יב טו', 'Ibn Ezra on Exodus 16:25:1'))

    def test_printed_numbers_without_the_verse_words_are_not_enough(self):
        text = 'וזה הוא כאשר אמרתי (למעלה יב טו) ופירש'
        self.assertIsNone(self.recover(text, 'למעלה יב טו', 'Ibn Ezra on Exodus 16:25:1'))
        # One shared word is not a quotation either.
        self.assertIsNone(self.recover('והנה ימים (למעלה יב טו) ופירש', 'למעלה יב טו',
                                       'Ibn Ezra on Exodus 16:25:1'))

    def test_two_adjoining_words_after_the_parenthesis_also_prove_the_verse(self):
        text = 'וכן כתוב (למעלה כג כד) לא תשתחוה לאלהיהם, והטעם'
        self.assertEqual(self.recover(text, 'למעלה כג כד', 'Ibn Ezra on Exodus 34:12:1'),
                         ('Exodus 23:24', 'above'))

    def test_the_stated_side_must_hold(self):
        for context in ('Ibn Ezra on Exodus 10:1:1', 'Ibn Ezra on Exodus 12:15:1'):
            with self.subTest(context=context):
                self.assertIsNone(self.recover(self.ISSUE, 'למעלה יב טו', context))
        below = self.ISSUE.replace('למעלה', 'למטה')
        self.assertIsNone(self.recover(below, 'למטה יב טו', 'Ibn Ezra on Exodus 16:25:1'))
        self.assertEqual(self.recover(below, 'למטה יב טו', 'Ibn Ezra on Exodus 3:2:1'),
                         ('Exodus 12:15', 'below'))

    def test_the_whole_parenthesis_must_be_one_relative_address(self):
        for text, anchor in [
                ('שבעת ימים מצות תאכלו (למעלה יב טו ע"ש)', 'למעלה יב טו'),
                ('שבעת ימים מצות תאכלו (אות יב טו)', 'אות יב טו'),
                ('שבעת ימים מצות תאכלו (למעלה ד"ה יב)', 'למעלה ד"ה יב'),
                ('שבעת ימים מצות תאכלו (למעלה פ"ב)', 'למעלה פ"ב'),
                ('שבעת ימים מצות תאכלו (ברש"י למעלה יב טו)', 'למעלה יב טו'),
                ('שבעת ימים מצות תאכלו למעלה יב טו', 'למעלה יב טו')]:
            with self.subTest(text=text):
                self.assertIsNone(self.recover(text, anchor, 'Ibn Ezra on Exodus 16:25:1'))

    def test_ibid_and_dh_parts_are_left_to_their_own_rules(self):
        rr = citation(self.ISSUE, 'למעלה יב טו', [('IBID', 'למעלה'), ('NUMBERED', 'יב')], failed=True)
        self.assertIsNone(lb.tanakh_relative_ref(rr, self.ISSUE, *rr.raw_entity.span.range,
                                                 _source('Ibn Ezra on Exodus 16:25:1'), factory))

    def test_html_attributes_are_not_quotation_evidence(self):
        text = '<span title="שבעת ימים מצות תאכלו">אחר</span> (למעלה יב טו) ופירש'
        self.assertIsNone(self.recover(text, 'למעלה יב טו', 'Ibn Ezra on Exodus 16:25:1'))
        text = '<b>שבעת ימים מצות תאכלו</b> (למעלה יב טו) ופירש'
        self.assertEqual(self.recover(text, 'למעלה יב טו', 'Ibn Ezra on Exodus 16:25:1'),
                         ('Exodus 12:15', 'above'))

    def test_explicit_verse_label_with_a_verse_level_source(self):
        text = 'והלא החיות אחר כך נבראו מן האדמה (להלן פסוק כד) לכך'
        self.assertEqual(self.recover(text, 'להלן פסוק כד', 'Gur Aryeh on Bereishit 1:20:1'),
                         ('Genesis 1:24', 'below'))
        self.assertIsNone(self.recover(text.replace('להלן', 'לעיל'), 'לעיל פסוק כד',
                                       'Gur Aryeh on Bereishit 1:20:1'))
        # A named writer may own the address; without the verse words it stays out.
        named = 'וכן פירש רש"י (להלן פסוק כד) לכך'
        self.assertIsNone(self.recover(named, 'להלן פסוק כד', 'Gur Aryeh on Bereishit 1:20:1'))
        # Siftei Chakhamim's second level is typed Integer but named Verse, and its numbers
        # fit Genesis: it is the verse. Numbers that run past a chapter's verses are not.
        self.assertEqual(self.recover(text, 'להלן פסוק כד', 'Siftei Chakhamim, Genesis 1:20:1'),
                         ('Genesis 1:24', 'below'))
        with mock.patch.object(lb, '_verse_numbering_fits', lambda title, book, chapter: False):
            self.assertIsNone(self.recover(text, 'להלן פסוק כד', 'Siftei Chakhamim, Genesis 1:20:1'))

    def test_the_writers_own_explanation_of_the_verse(self):
        for lead in ('כמו שפירשתי', 'כְּמוֹ שֶׁפֵּרַשְׁתִּי', 'וכבר ביארנו'):
            text = f'וזה {lead} (לעיל פסוק כ) ועוד'
            with self.subTest(lead=lead), mock.patch.dict(VERSES, {'Gur Aryeh on Bereishit 1:20': 'פירוש'}):
                rr = citation(text, 'לעיל פסוק כ', [('RELATIVE', 'לעיל')], failed=True)
                found = lb.tanakh_relative_ref(rr, text, *rr.raw_entity.span.range,
                                               _source('Gur Aryeh on Bereishit 1:24:1'), factory)
                self.assertEqual([found[0].normal(), found[1], found[2].normal()],
                                 ['Gur Aryeh on Bereishit 1:20', 'above', 'Genesis 1:20'])
        # His explanation is meant: without the commentary's own text there, nothing is linked.
        lb._TARGET_TEXT_CACHE.clear()
        text = 'וזה כמו שפירשתי (לעיל פסוק כ) ועוד'
        self.assertIsNone(self.recover(text, 'לעיל פסוק כ', 'Gur Aryeh on Bereishit 1:24:1'))
        # A first-person word of the quoted verse is the verse speaking, not the writer.
        with mock.patch.dict(VERSES, {'Exodus 23:13': 'ובכל אשר אמרתי אליכם תשמרו ושם אלהים אחרים לא תזכירו',
                                      'Ibn Ezra on Exodus 23:13': 'פירוש'}):
            text = 'עד ובכל אשר אמרתי אליכם תשמרו (למטה כג יג) מצאנו'
            self.assertEqual(self.recover(text, 'למטה כג יג', 'Ibn Ezra on Exodus 20:1:1'),
                             ('Exodus 23:13', 'below'))
            # A self reference proves no address: unlabeled numbers still need the verse words.
            text = 'והוא כאשר פירשתי (למטה כג יג) מצאנו'
            self.assertIsNone(self.recover(text, 'למטה כג יג', 'Ibn Ezra on Exodus 20:1:1'))
        # Another writer's explanation is not guessed, vocalized or not.
        for lead in ('וכן פירש רש"י', 'וְכֵן פֵּרֵשׁ', 'כמו שכתבו'):
            with self.subTest(lead=lead):
                self.assertIsNone(self.recover(f'וזה {lead} (לעיל פסוק כ) ועוד', 'לעיל פסוק כ',
                                               'Gur Aryeh on Bereishit 1:24:1'))

    def test_a_note_number_is_never_a_source_verse(self):
        # Mechokekei Yehudah 17:103 is chapter 17, note 103.
        text = 'כאשר אפרש בפסוק כי תקנה עבד עברי (למטה כא ב) וכן'
        self.assertEqual(self.recover(text, 'למטה כא ב', 'Mechokekei Yehudah; Yahel Ohr, Exodus 17:103:1'),
                         ('Exodus 21:2', 'below'))
        self.assertIsNone(self.recover(text, 'למטה כא ב', 'Mechokekei Yehudah; Yahel Ohr, Exodus 25:3:1'))
        # Within the same chapter the side cannot be checked: two words are not enough.
        short = 'ועיין עבד עברי (למטה כא ב) וכן'
        self.assertIsNone(self.recover(short, 'למטה כא ב', 'Mechokekei Yehudah; Yahel Ohr, Exodus 21:3:1'))
        self.assertEqual(self.recover(short, 'למטה כא ב', 'Mechokekei Yehudah; Yahel Ohr, Exodus 17:3:1'),
                         ('Exodus 21:2', 'below'))

    def test_a_single_number_needs_exactly_one_proven_reading(self):
        # Verse 6 of this chapter: "כסף או כלים" in Exodus 22:6, cited from 22:9.
        text = 'וכי ישמור או כלים (לעיל ו) זה שומר חנם'
        self.assertIsNone(self.recover(text, 'לעיל ו', 'Ibn Ezra on Exodus 22:9:1'))  # two words only
        text = 'רעהו כסף או כלים (לעיל ו) זה שומר חנם'
        self.assertEqual(self.recover(text, 'לעיל ו', 'Ibn Ezra on Exodus 22:9:1'), ('Exodus 22:6', 'above'))
        # A chapter for Metzudot: a unique three-word quotation inside chapter 17.
        text = 'ענין כריתה כמו עוללת כנקף זית (לקמן יז):'
        self.assertEqual(self.recover(text, 'לקמן יז', 'Metzudat Zion on Isaiah 10:34:1'),
                         ('Isaiah 17:6', 'below'))
        # The Ibn Ezra "פ'" is the same open question.
        self.assertEqual(self.recover('עוללת כנקף זית (לקמן פ\' יז)', "לקמן פ' יז",
                                      'Metzudat Zion on Isaiah 10:34:1'), ('Isaiah 17:6', 'below'))
        # Two quoted verses in the chapter: no reading is chosen.
        with mock.patch.dict(VERSES, {'Isaiah 17:8': 'ונשאר בו עוללת כנקף זית אחר'}):
            lb._chapter_verse_refs.cache_clear()
            self.assertIsNone(self.recover(text, 'לקמן יז', 'Metzudat Zion on Isaiah 10:34:1'))

    def test_the_verse_must_exist(self):
        text = 'שבעת ימים מצות תאכלו (למעלה יב צט) ופירש'
        self.assertIsNone(self.recover(text, 'למעלה יב צט', 'Ibn Ezra on Exodus 16:25:1'))

    def test_only_a_commentary_on_tanakh_has_a_position(self):
        index = NS(title='Shulchan Arukh', dependence=None, base_text_titles=[], categories=['Halakhah'])
        rr = citation(self.ISSUE, 'למעלה יב טו', [('NAMED', 'למעלה')], failed=True)
        self.assertIsNone(lb.tanakh_relative_ref(rr, self.ISSUE, *rr.raw_entity.span.range,
                                                 TRef(index, [1, 1], _node(['Siman'])), factory))
        self.assertIsNone(lb.tanakh_relative_ref(rr, self.ISSUE, *rr.raw_entity.span.range, None, factory))


class ProcessBatchTest(Fixtures, unittest.TestCase):
    """The reported line through the real record path, with its resolver outcomes."""

    def run_line(self, text, citations, context='Ibn Ezra on Exodus 16:25:1'):
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=citations)])
        records, _ = lb.process_batch(linker, lb.BookKey('Sefaria', 'אבן עזרא על שמות'),
                                      [(1176, text, context)], lambda _m: None, context_ref_factory=factory)
        return [(text[r.start:r.end], r.target_ref, r.context_ref, r.relative_direction) for r in records]

    def test_the_reported_line(self):
        text = ('אתה עובר היום (דבר\' ט א) אל ארץ. והנה מצינו שאמר שבעת ימים מצות תאכלו (למעלה יב טו) '
                'ופירש כי זה המספר, ועוד מי שאירע לו קרי בלילה או ביום, כי כן כתוב מקרה לילה (דבר\' כג יא) ועוד')
        citations = [
            citation(text, "דבר' ט א", [('NAMED', "דבר'"), ('NUMBERED', 'ט'), ('NUMBERED', 'א')],
                     refs=[factory('Genesis 9:1'), factory('Deuteronomy 9:1')]),
            citation(text, 'למעלה יב טו', [('NAMED', 'למעלה'), ('NUMBERED', 'יב'), ('NUMBERED', 'טו')],
                     failed=True),
            citation(text, "דבר' כג יא", [('NAMED', "דבר'"), ('NUMBERED', 'כג'), ('NUMBERED', 'יא')],
                     refs=[factory('Genesis 23:11'), factory('Deuteronomy 23:11')]),
        ]
        with mock.patch.dict(VERSES, {'Deuteronomy 9:1': 'שמע ישראל אתה עבר היום את הירדן',
                                      'Deuteronomy 23:11': 'כי יהיה בך איש אשר לא יהיה טהור מקרה לילה'}):
            self.assertEqual(self.run_line(text, citations), [
                ("דבר' ט א", 'Deuteronomy 9:1', None, None),
                ('למעלה יב טו', 'Exodus 12:15', 'Ibn Ezra on Exodus 16:25:1', 'above'),
                ("דבר' כג יא", 'Deuteronomy 23:11', None, None),
            ])

    def test_an_ambiguous_relative_citation_is_recovered_too(self):
        text = 'כמו "הן כסף אשר מצאנו" (להלן מד, ח) וכן הרבה'
        commentary = factory('Gur Aryeh on Bereishit 44:8')
        rr = citation(text, 'להלן מד, ח', [('RELATIVE', 'להלן'), ('NUMBERED', 'מד'), ('NUMBERED', 'ח')],
                      refs=[factory('Genesis 44:8'), commentary])
        rr.context_type = NS(name='CURRENT_BOOK')
        self.assertEqual(self.run_line(text, [rr], 'Gur Aryeh on Bereishit 15:3:1'),
                         [('להלן מד, ח', 'Genesis 44:8', 'Gur Aryeh on Bereishit 15:3:1', 'below')])
        # Without the adjoining verse words the ambiguity still drops it.
        text = 'כמו שכתבתי (להלן מד, ח) וכן הרבה'
        rr = citation(text, 'להלן מד, ח', [('RELATIVE', 'להלן'), ('NUMBERED', 'מד'), ('NUMBERED', 'ח')],
                      refs=[factory('Genesis 44:8'), commentary])
        self.assertEqual(self.run_line(text, [rr], 'Gur Aryeh on Bereishit 15:3:1'), [])


# Verses of the cases a review of the first version of this change found in its
# own output (Mechokekei Yehudah, Or LaShamayim, Reshit Chochmah, Gur Aryeh,
# Ramban, Metzudat Zion), and the verses the writers actually quote.
REVIEW_VERSES = {
    'Deuteronomy 2:10': 'האמים לפנים ישבו בה עם גדול ורב ורם כענקים',
    'Deuteronomy 7:20': 'וגם את הצרעה ישלח יהוה אלהיך בם עד אבד הנשארים והנסתרים מפניך',
    'Deuteronomy 9:1': 'שמע ישראל אתה עבר היום את הירדן לבא לרשת גוים גדלים ועצמים ממך ערים גדלת ובצרת בשמים',
    'Deuteronomy 11:30': 'הלא המה בעבר הירדן אחרי דרך מבוא השמש בארץ הכנעני הישב בערבה מול הגלגל אצל אלוני מרה',
    'Deuteronomy 15:1': 'מקץ שבע שנים תעשה שמטה',
    'Deuteronomy 15:5': 'רק אם שמוע תשמע בקול יהוה אלהיך לשמר לעשות את כל המצוה הזאת אשר אנכי מצוך היום',
    'Deuteronomy 16:1': 'שמור את חדש האביב ועשית פסח ליהוה אלהיך כי בחדש האביב הוציאך יהוה אלהיך ממצרים לילה',
    'Deuteronomy 16:5': 'לא תוכל לזבח את הפסח באחד שעריך אשר יהוה אלהיך נתן לך',
    'Deuteronomy 17:20': 'לבלתי רום לבבו מאחיו ולבלתי סור מן המצוה ימין ושמאול למען יאריך ימים על ממלכתו',
    'Deuteronomy 23:15': 'כי יהוה אלהיך מתהלך בקרב מחנך להצילך ולתת איביך לפניך והיה מחניך קדוש '
                         'ולא יראה בך ערות דבר ושב מאחריך',
    'Deuteronomy 29:27': 'ויתשם יהוה מעל אדמתם באף ובחמה ובקצף גדול וישלכם אל ארץ אחרת כיום הזה',
    'Deuteronomy 30:3': 'ושב יהוה אלהיך את שבותך ורחמך ושב וקבצך מכל העמים אשר הפיצך יהוה אלהיך שמה',
    'Genesis 9:1': 'ויברך אלהים את נח ואת בניו ויאמר להם פרו ורבו ומלאו את הארץ',
    'Genesis 11:30': 'ותהי שרי עקרה אין לה ולד',
    'Genesis 15:1': 'אחר הדברים האלה היה דבר יהוה אל אברם במחזה לאמר אל תירא אברם אנכי מגן לך',
    'Genesis 15:5': 'ויוצא אתו החוצה ויאמר הבט נא השמימה וספר הכוכבים אם תוכל לספר אתם',
    'Genesis 7:20': 'חמש עשרה אמה מלמעלה גברו המים ויכסו ההרים',
    'Genesis 23:15': 'ויען עפרון את אברהם לאמר לו',
    'I Samuel 1:14': 'ויאמר אליה עלי עד מתי תשתכרין הסירי את יינך מעליך',
    'I Samuel 9:18': 'ויגש שאול את שמואל בתוך השער ויאמר הגידה נא לי אי זה בית הראה',
    'I Samuel 9:19': 'ויען שמואל את שאול ויאמר אנכי הראה עלה לפני הבמה ואכלתם עמי היום',
    'I Samuel 11:14': 'ויאמר שמואל אל העם לכו ונלכה הגלגל ונחדש שם המלוכה',
    'I Kings 1:14': 'הנה עודך מדברת שם עם המלך ואני אבוא אחריך ומלאתי את דבריך',
    'I Kings 9:18': 'ואת בעלת ואת תמר במדבר בארץ',
    'Exodus 4:19': 'ויאמר יהוה אל משה במדין לך שב מצרים כי מתו כל האנשים המבקשים את נפשך',
    'Exodus 19:9': 'ויאמר יהוה אל משה הנה אנכי בא אליך בעב הענן',
    'Exodus 19:10': 'ויאמר יהוה אל משה לך אל העם וקדשתם היום ומחר וכבסו שמלתם',
    'Exodus 19:21': 'ויאמר יהוה אל משה רד העד בעם פן יהרסו אל יהוה לראות ונפל ממנו רב',
    'Exodus 19:24': 'ויאמר אליו יהוה לך רד ועלית אתה ואהרן עמך והכהנים והעם אל יהרסו לעלת אל יהוה',
    'Exodus 21:18': 'וכי יריבן אנשים והכה איש את רעהו באבן או באגרף ולא ימות ונפל למשכב',
    'Psalms 9:10': 'ויהי יהוה משגב לדך משגב לעתות בצרה',
    'Psalms 73:9': 'שתו בשמים פיהם ולשונם תהלך בארץ',
    'Psalms 79:5': 'עד מה יהוה תאנף לנצח תבער כמו אש קנאתך',
    'Psalms 89:10': 'אתה מושל בגאות הים בשוא גליו אתה תשבחם',
}


class ReviewedFalsePositivesTest(Fixtures, unittest.TestCase):
    """Each line here was linked by the first version of this change; none is a correct link."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, REVIEW_VERSES).start()

    def alias(self, text, anchor, name, numbers, refs):
        rr = citation(text, anchor, [('NAMED', name)] + [('NUMBERED', n) for n in numbers],
                      refs=[factory(r) if isinstance(r, str) else r for r in refs])
        found = lb.exact_alias_ref(rr, text)
        return None if found is None else found.normal()

    def relative(self, text, anchor, context, parts=None):
        rr = citation(text, anchor, parts or [('NAMED', anchor.split()[0])], failed=True)
        found = lb.tanakh_relative_ref(rr, text, *rr.raw_entity.span.range, factory(context), factory)
        return None if found is None else (found[0].normal(), found[1])

    def test_a_quotation_of_another_verse_rejects_a_misprinted_address(self):
        deut = lambda chapter, verse: [f'Genesis {chapter}:{verse}', f'Deuteronomy {chapter}:{verse}']
        for text, anchor, numbers, quoted in [
                # Mechokekei Yehudah, Yahel Ohr: the quotations are of 16:1, 17:20, 30:3, 16:5.
                ('וכן (דבר׳ טו א) שמור את חדש האביב ועשית פסח וגו׳ והרבה חששו', 'דבר׳ טו א',
                 ('טו', 'א'), 'Deuteronomy 16:1'),
                ("כמו לבלתי רום לבבו, (דבר' ז, כ) פי' שלא לרום לבבו", "דבר' ז, כ", ('ז', 'כ'),
                 'Deuteronomy 17:20'),
                ("מלת שב פועל יוצא, כמו ושב ד' אלהיך את שבותך (דבר' כג טו) ויש עומד", "דבר' כג טו",
                 ('כג', 'טו'), 'Deuteronomy 30:3'),
                ("כמו ושב ה' אלקיך את שבותך (דבר' כג טו) ויש עומד", "דבר' כג טו", ('כג', 'טו'),
                 'Deuteronomy 30:3'),
                ("כמו שהתבאר בפ' ראה, לא תוכל לזבוח את הפסח באחד שעריך (דבר' טו ה) והנה", "דבר' טו ה",
                 ('טו', 'ה'), 'Deuteronomy 16:5')]:
            with self.subTest(anchor=anchor, quoted=quoted):
                name = anchor.split()[0]
                self.assertIsNone(self.alias(text, anchor, name, numbers, deut(*map(lb._numeral, numbers))))
                # The printed numbers of the quoted verse are accepted on the same line.
                fixed_numbers = {'Deuteronomy 16:1': ('טז', 'א'), 'Deuteronomy 17:20': ('יז', 'כ'),
                                 'Deuteronomy 30:3': ('ל', 'ג'), 'Deuteronomy 16:5': ('טז', 'ה')}[quoted]
                fixed = anchor.replace(' '.join(numbers) if ',' not in anchor else ', '.join(numbers),
                                       ' '.join(fixed_numbers) if ',' not in anchor else ', '.join(fixed_numbers))
                self.assertEqual(self.alias(text.replace(anchor, fixed), fixed, name, fixed_numbers,
                                            deut(*(lb._numeral(n) for n in fixed_numbers))), quoted)
        # Or LaShamayim and Reshit Chochmah: 11:14 and 9:19 of I Samuel, quoted after the address.
        samuel = lambda chapter, verse: [f'I Samuel {chapter}:{verse}', f'I Kings {chapter}:{verse}']
        self.assertIsNone(self.alias('שאמר שמואל הנביא (שמ"א א, יד) בואו ונלכה הגלגל ונחדש שם המלוכה, דהיינו',
                                     'שמ"א א, יד', 'שמ"א', ('א', 'יד'), samuel(1, 14)))
        self.assertIsNone(self.alias('שמפני שאמר שמואל (שמ"א ט, יח) אנכי הרואה, נענש',
                                     'שמ"א ט, יח', 'שמ"א', ('ט', 'יח'), samuel(9, 18)))

    def test_the_reported_line_keeps_its_quoted_verse(self):
        # Ibn Ezra quotes 9:1 before the address; the words after it quote 29:27, the next citation.
        text = "ביום הכותי כל בכור (במד' ג יג) אתה עובר היום (דבר' ט א) אל ארץ אחרת כיום הזה (שם כט כז), והיה"
        refs = ['Genesis 9:1', 'Deuteronomy 9:1']
        self.assertEqual(self.alias(text, "דבר' ט א", "דבר'", ('ט', 'א'), refs), 'Deuteronomy 9:1')
        # Without its own quotation before it, the words after it are its quotation: 29:27, not 9:1.
        for text in ("ביום הכותי כל בכור (במד' ג יג) וכן (דבר' ט א) אל ארץ אחרת כיום הזה (שם כט כז), והיה",
                     "וכן (דבר' ט א) אל ארץ אחרת כיום הזה ולא שבו משם עוד לעולם"):
            with self.subTest(text=text):
                self.assertIsNone(self.alias(text, "דבר' ט א", "דבר'", ('ט', 'א'), refs))

    def test_words_running_into_the_next_citation(self):
        verses = {'I Samuel 2:10': 'יהוה יחתו מריבו עלו בשמים ירעם יהוה ידין אפסי ארץ ויתן עז למלכו וירם קרן משיחו',
                  'I Samuel 2:11': 'וילך אלקנה הרמתה על ביתו והנער היה משרת את יהוה',
                  'I Samuel 2:36': 'והיה כל הנותר בביתך יבוא להשתחות לו ואמר ספחני נא אל אחת הכהנות',
                  'I Samuel 26:19': 'כי גרשוני היום מהסתפח בנחלת יהוה לאמר לך עבד אלהים אחרים',
                  'I Kings 2:11': 'והימים אשר מלך דוד על ישראל ארבעים שנה',
                  'I Kings 2:36': 'וישלח המלך ויקרא לשמעי ויאמר לו בנה לך בית בירושלם'}
        samuel = lambda chapter, verse: [f'I Samuel {chapter}:{verse}', f'I Kings {chapter}:{verse}']
        with mock.patch.dict(VERSES, verses):
            # Malbim quotes after each address: "וירם קרן משיחו" is 2:10's.
            text = 'מגני וקרן ישעי משגבי, (שמ"א ב יא) וירם קרן משיחו, (תהלים פט יח) ותרם כראים קרני'
            self.assertIsNone(self.alias(text, 'שמ"א ב יא', 'שמ"א', ('ב', 'יא'), samuel(2, 11)))
            # Abarbanel: the words before are the previous quotation; the words after quote 2:36.
            text = 'וכן (שמ"א כו, יט) מהסתפח בנחלת ה\', (שמ"א ב, לו) ספחני נא ורבותינו ז"ל (יבמות מז, ב) פירשוהו'
            self.assertEqual(self.alias(text, 'שמ"א ב, לו', 'שמ"א', ('ב', 'לו'), samuel(2, 36)), 'I Samuel 2:36')

    def test_a_commentators_words_are_not_the_verse(self):
        # Mechokekei Yehudah cites Rashi's comment on Deuteronomy 11:30.
        refs = ['Genesis 11:30', 'Deuteronomy 11:30']
        text = '(לג) וכן פירש"י ז"ל (דבר\' יא ל) "כל מקום שנאמר אחרי מופלג הוא", ואם'
        self.assertIsNone(self.alias(text, "דבר' יא ל", "דבר'", ('יא', 'ל'), refs))
        text = 'וכן כתוב אחרי דרך מבוא השמש (דבר\' יא ל) ואם'
        self.assertEqual(self.alias(text, "דבר' יא ל", "דבר'", ('יא', 'ל'), refs), 'Deuteronomy 11:30')
        # Gur Aryeh: the verse words are Rashi's heading, and his explanation is cited.
        text = ('ולע\' זקנים מחיצה בפני עצמה, וכמו שפירש רש"י אצל "ועלית אתה ואהרן" (להלן יט, כד) '
                '\'אתה מחיצה לעצמך ואהרן מחיצה לעצמו\', וכיון')
        parts = [('RELATIVE', 'להלן'), ('NUMBERED', 'יט'), ('NUMBERED', 'כד')]
        # Without Rashi on Exodus in the catalog it is nowhere; with it, Rashi there (SeventhReviewTest).
        self.assertIsNone(self.relative(text, 'להלן יט, כד', 'Gur Aryeh on Shemot 5:1:1', parts))
        text = 'וכן כתוב "ועלית אתה ואהרן" (להלן יט, כד) והם'
        self.assertEqual(self.relative(text, 'להלן יט, כד', 'Gur Aryeh on Shemot 5:1:1', parts),
                         ('Exodus 19:24', 'below'))

    def test_the_writers_own_earlier_words_are_his_commentary(self):
        # Ramban on Deuteronomy 2:23 refers twice to what he wrote on 2:10.
        with mock.patch.dict(VERSES, {'Ramban on Deuteronomy 2:10': 'פירוש'}):
            for lead in ('כִּי הַמִּנְהָג בַּכָּתוּב שֶׁיַּחְלִיפוּ הַשֵּׁמוֹת כַּאֲשֶׁר אָמַרְנוּ',
                         'וְהַחוֹרִי וְהָעַוִּי עַל שֵׁם הַנָּחָשׁ כְּמוֹ כֵן כַּאֲשֶׁר פֵּרַשְׁתִּי'):
                with self.subTest(lead=lead):
                    text = f'{lead} (לעיל פסוק י), בִּהְיוֹתָם'
                    self.assertEqual(self.relative(text, 'לעיל פסוק י', 'Ramban on Deuteronomy 2:23:1',
                                                   [('RELATIVE', 'לעיל'), ('NUMBERED', 'י')]),
                                     ('Ramban on Deuteronomy 2:10', 'above'))

    def test_only_a_parenthesized_name_is_decided(self):
        # Sefat Emet: "במד' ג' מתנות" is "במדרש, שלש מתנות".
        refs = ['Numbers 3', _other('Middot', [3], 'Mishnah')]
        text = "במד' ג' מתנות טובות נתן הקב\"ה לישראל. תורה וא\"י"
        self.assertIsNone(self.alias(text, "במד' ג'", "במד'", ("ג'",), refs))
        text = "ועיין (במד' ג') ושם"
        self.assertEqual(self.alias(text, "במד' ג'", "במד'", ("ג'",), refs), 'Numbers 3')

    def test_a_single_number_reads_the_side_before_the_chapter(self):
        # From Exodus 4:20, "(לעיל יט)" is verse 19 of this chapter; chapter 19 lies below.
        text = "וכן ויאמר ה' אל משה (לעיל יט) וזהו"
        self.assertEqual(self.relative(text, 'לעיל יט', 'Ibn Ezra on Exodus 4:20:1'), ('Exodus 4:19', 'above'))
        # Without three adjoining words the chapter is never read.
        with mock.patch.object(lb, '_chapter_verse_refs', side_effect=AssertionError('chapter read')):
            self.assertIsNone(self.relative('אל משה (לעיל קיט)', 'לעיל קיט', 'Ibn Ezra on Exodus 4:20:1'))

    def test_metzudat_zion_chapters_printed_with_gershayim(self):
        for text, anchor, context, expected in [
                ('<b>שתו.</b> שמו וכן שתו בשמים פיהם (לקמן ע״ג):', 'לקמן ע״ג',
                 'Metzudat Zion on Psalms 3:7:1', 'Psalms 73:9'),
                ('<b>עד מה.</b> עד מתי כמו עד מה ה׳ תאנף (לקמן ע״ט):', 'לקמן ע״ט',
                 'Metzudat Zion on Psalms 4:3:2', 'Psalms 79:5'),
                ('<b>משביח.</b> משקיט ומשפיל כמו בשוא גליו אתה תשבחם (לקמן פ״ט):', 'לקמן פ״ט',
                 'Metzudat Zion on Psalms 65:8:1', 'Psalms 89:10')]:
            with self.subTest(anchor=anchor):
                self.assertEqual(self.relative(text, anchor, context), (expected, 'below'))
        # "פ״ט" is also "פרק ט": when both readings are quoted, neither is chosen.
        with mock.patch.dict(VERSES, {'Psalms 9:11': 'בשוא גליו אתה תשבחם'}):
            lb._chapter_verse_refs.cache_clear()
            self.assertIsNone(self.relative('כמו בשוא גליו אתה תשבחם (לקמן פ״ט):', 'לקמן פ״ט',
                                            'Metzudat Zion on Psalms 5:8:1'))
        # Two words are no quotation.
        self.assertIsNone(self.relative('כמו מה חלד (לקמן פ״ט):', 'לקמן פ״ט', 'Metzudat Zion on Psalms 17:14:1'))

    def test_a_chapter_past_the_end_of_the_book_is_no_reading(self):
        # Mechokekei Yehudah and Metzudat Zion lines that stopped the replay:
        # Isaiah has 66 chapters, so "פ״ט" is only "פרק ט" and "קכ" nothing.
        lb._chapter_verse_refs.cache_clear()
        for anchor in ('לקמן פ״ט', 'לקמן קכ', 'לקמן ע״ב'):
            with self.subTest(anchor=anchor):
                self.assertIsNone(self.relative(f'כמו והיה כאסף קציר ({anchor}) וזהו', anchor,
                                                'Metzudat Zion on Isaiah 10:6:1'))
        with mock.patch.dict(VERSES, {'Isaiah 9:3': 'והיה כאסף קציר קמה'}):
            lb._chapter_verse_refs.cache_clear()
            self.assertEqual(self.relative('כמו והיה כאסף קציר (לקמן פ״ט) וזהו', 'לקמן פ״ט',
                                           'Metzudat Zion on Isaiah 7:6:1'), ('Isaiah 9:3', 'below'))


class CorrectLinksStayTest(ReviewedFalsePositivesTest):
    """Lines an over-broad guard rejected in a trial of the review fixes: all are correct links."""

    MORE = {
        'Genesis 1:28': 'ויברך אתם אלהים ויאמר להם אלהים פרו ורבו ומלאו את הארץ וכבשה ורדו בדגת הים',
        'Genesis 7:17': 'ויהי המבול ארבעים יום על הארץ וירבו המים וישאו את התבה ותרם מעל הארץ',
        'Genesis 24:49': 'ועתה אם ישכם עשים חסד ואמת את אדני הגידו לי ואם לא הגידו לי',
        'Genesis 39:1': 'ויוסף הורד מצרימה ויקנהו פוטיפר סריס פרעה שר הטבחים איש מצרי מיד הישמעאלים',
        'Deuteronomy 5:12': 'שמור את יום השבת לקדשו כאשר צוך יהוה אלהיך',
        'Deuteronomy 5:17': 'ולא תענה ברעך עד שוא',
        'Deuteronomy 5:22': 'ועתה למה נמות כי תאכלנו האש הגדלה הזאת אם יספים אנחנו לשמע את קול יהוה אלהינו עוד ומתנו',
        'Deuteronomy 5:24': 'קרב אתה ושמע את כל אשר יאמר יהוה אלהינו',
        'Deuteronomy 9:9': 'בעלתי ההרה לקחת לוחת האבנים לוחת הברית אשר כרת יהוה עמכם',
        'Deuteronomy 9:10': 'ויתן יהוה אלי את שני לוחת האבנים כתבים באצבע אלהים',
        'Deuteronomy 9:11': 'ויהי מקץ ארבעים יום וארבעים לילה נתן יהוה אלי את שני לחת האבנים לחות הברית',
        'Deuteronomy 12:20': 'כי ירחיב יהוה אלהיך את גבלך כאשר דבר לך ואמרת אכלה בשר',
        'Psalms 139:10': 'גם שם ידך תנחני ותאחזני ימינך',
    }

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, self.MORE).start()

    def test_scripture_and_the_writers_own_words_are_not_attribution(self):
        gur_aryeh = [('RELATIVE', 'לעיל'), ('NUMBERED', 'ז'), ('NUMBERED', 'יז')]
        for text, anchor, context, parts, expected in [
                # Gur Aryeh's "שכן כתב" is Scripture writing.
                ('שהיה התחלת הילוכה מסוף מ\' יום, שכן כתב (לעיל ז, יז) "וירבו המים וגו\'" כדכתיב',
                 'לעיל ז, יז', 'Gur Aryeh on Bereishit 8:5:1', gur_aryeh, ('Genesis 7:17', 'above')),
                # A named writer who asks about a verse: "כתיב" brings the verse itself.
                ('והקשה הרא"ם שהרי כתיב באליעזר עבד אברהם (ר\' לעיל כד, מט) "אם ישכם עושים חסד ואמת"',
                 'לעיל כד, מט', 'Gur Aryeh on Bereishit 50:10:1',
                 [('RELATIVE', 'לעיל'), ('NUMBERED', 'כד'), ('NUMBERED', 'מט')], ('Genesis 24:49', 'above')),
                # "לפרש" is the writer's own reading of the verse.
                ('לא יתכן לפרש כך (להלן לט, א) "ויקנהו פוטיפר מיד הישמעאלים אשר"', 'להלן לט, א',
                 'Gur Aryeh on Bereishit 37:36:1',
                 [('RELATIVE', 'להלן'), ('NUMBERED', 'לט'), ('NUMBERED', 'א')], ('Genesis 39:1', 'below')),
                # The words after "פרו ורבו" make it 1:28, though the first ones are also 9:1's.
                ('על פריה ורביה, דכתיב (לעיל א, כח) "ויאמר להם פרו ורבו וכבשה" ודרשינן', 'לעיל א, כח',
                 'Gur Aryeh on Bereishit 9:7:1',
                 [('RELATIVE', 'לעיל'), ('NUMBERED', 'א'), ('NUMBERED', 'כח')], ('Genesis 1:28', 'above'))]:
            with self.subTest(anchor=anchor):
                self.assertEqual(self.relative(text, anchor, context, parts), expected)

    def test_an_example_verse_after_a_writers_name_is_the_verse(self):
        with mock.patch.dict(VERSES, {'Deuteronomy 32:5': 'שחת לו לא בניו מומם דור עקש ופתלתל'}):
            text = 'וכן פי\' רש"י ז"ל מלשון "עקש ופתלתל" (דבר\' לב ה), ופי\' הפ\''
            self.assertEqual(self.alias(text, "דבר' לב ה", "דבר'", ('לב', 'ה'),
                                        ['Genesis 32:5', 'Deuteronomy 32:5']), 'Deuteronomy 32:5')

    def test_a_quotation_starting_at_the_cited_verse_is_not_read_past_it(self):
        with mock.patch.dict(VERSES, {'Deuteronomy 25:7': 'ואם לא יחפץ האיש לקחת את יבמתו',
                                      'Deuteronomy 25:9': 'ונגשה יבמתו אליו לעיני הזקנים וחלצה נעלו מעל רגלו'}):
            text = "כמו אשר לא יעדה, ואם לא יחפוץ ליבם, וחלצה (דבר' כה ט) היעודה והיבום קודמים"
            self.assertEqual(self.alias(text, "דבר' כה ט", "דבר'", ('כה', 'ט'),
                                        ['Genesis 25:9', 'Deuteronomy 25:9']), 'Deuteronomy 25:9')

    def test_letter_size_marks_do_not_split_a_word(self):
        self.assertEqual(lb.hebrew_quote_words(lb._LETTER_SIZE_TAG_RE.sub('', 'שְׁמַ<big>ע</big> יִשְׂרָאֵל')),
                         ('שמע', 'ישראל'))

    def test_prose_beside_the_address_is_no_contradiction(self):
        deut = lambda chapter, verse: [f'Genesis {chapter}:{verse}', f'Deuteronomy {chapter}:{verse}']
        for text, anchor, numbers, expected in [
                # Ibn Ezra's "פי'" is "its meaning", and "רק הוא כמו" is his own prose.
                ("ופי' יפת מן יפה, ולא פי' יפה רק הוא כמו \"ירחיב\" (דבר' יב כ) ובלשון ארמית", "דבר' יב כ",
                 ('יב', 'כ'), 'Deuteronomy 12:20'),
                # "גם שם" is in Psalms, not in Deuteronomy.
                ("בראשונה זכור (פ' ח), ובשנית שמור (דבר' ה יב) גם שם באחרונה תוספת, כאשר צוך ה' אלהיך",
                 "דבר' ה יב", ('ה', 'יב'), 'Deuteronomy 5:12'),
                # A quotation of two verses: 5:22, with "עוד" left out, then 5:24.
                ("שנאמר אם יוספים אנחנו לשמוע את קול ד' אלהינו ומתנו (דבר' ה כב) אלא קרב אתה ושמע:",
                 "דבר' ה כב", ('ה', 'כב'), 'Deuteronomy 5:22'),
                # "עד שוא" quotes 5:17 for the citation after it; "שמור" before is 5:12's.
                ("ובאחרונות כתיב שמור (דבר' ה יב) עד שוא (שם שם יז) לא תתאוה (שם שם יח):",
                 "דבר' ה יב", ('ה', 'יב'), 'Deuteronomy 5:12'),
                # "שני" is the writer's: 9:9 explains the quotation better than 9:10 or 9:11.
                ("והנה הראיתי לו בעלותי ההרה לקחת שני לוחות האבנים (דבר' ט ט), ושלש פעמים", "דבר' ט ט",
                 ('ט', 'ט'), 'Deuteronomy 9:9')]:
            with self.subTest(anchor=anchor):
                self.assertEqual(self.alias(text, anchor, anchor.split()[0], numbers,
                                            deut(*map(lb._numeral, numbers))), expected)


class RecoveredIbidTest(Fixtures, unittest.TestCase):
    """Sefaria's own "שם" never saw a recovered citation."""

    TEXT = 'שבעת ימים מצות תאכלו (למעלה יב טו) ופירש כי זה המספר מארבעה עשר לחדש בערב (שם שם יח), וכתוב'

    def run_line(self, ibid_refs, context=None):
        text = self.TEXT
        citations = [
            citation(text, 'למעלה יב טו', [('NAMED', 'למעלה'), ('NUMBERED', 'יב'), ('NUMBERED', 'טו')],
                     failed=True),
            citation(text, 'שם שם יח', [('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'יח')],
                     refs=[factory(r) for r in ibid_refs]),
        ]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=citations)])
        records, _ = lb.process_batch(linker, lb.BookKey('Sefaria', 'אבן עזרא על שמות'),
                                      [(1176, text, 'Ibn Ezra on Exodus 16:25:1')], lambda _m: None,
                                      context_ref_factory=factory, ibid_context=context)
        return [(text[r.start:r.end], r.target_ref) for r in records]

    def test_ibid_must_continue_the_recovered_verse(self):
        # The quotation proofs of the other "שם" paths find nothing in this corpus.
        with mock.patch.dict(VERSES, REVIEW_VERSES), mock.patch.object(lb, '_tanakh_quote_books', return_value=()):
            # Sefaria continued an older Exodus 21 citation: never linked; the words quoted are 12:18's.
            with mock.patch.object(lb, '_quoted_nowhere_else', return_value=False):
                self.assertEqual(self.run_line(['Exodus 21:18']), [('למעלה יב טו', 'Exodus 12:15')])
            self.assertEqual(self.run_line(['Exodus 21:18']), [('למעלה יב טו', 'Exodus 12:15'), ('שם שם יח', 'Exodus 12:18')])
            self.assertEqual(self.run_line(['Exodus 12:18']),
                             [('למעלה יב טו', 'Exodus 12:15'), ('שם שם יח', 'Exodus 12:18')])

    def test_the_recovered_verse_crosses_a_batch_checkpoint(self):
        context = lb.IbidContext()
        context.recovered_citation = factory('Exodus 12:15')
        batch = [(4, 'שורה', 'Ibn Ezra on Exodus 16:25:1')]
        book = lb.BookKey('Sefaria', 'אבן עזרא על שמות')
        state = context.state(book, 4, batch, 'd' * 64)
        restored = lb.IbidContext()
        restored.restore_state(state, factory, book, 4, batch, 'd' * 64)
        self.assertEqual(restored.recovered_citation.normal(), 'Exodus 12:15')
        missing = {key: value for key, value in state.items() if key != 'recovered_citation'}
        for broken in ({**state, 'recovered_citation': 7}, missing):
            with self.assertRaises(RuntimeError):
                lb.IbidContext().restore_state(broken, factory, book, 4, batch, 'd' * 64)


# Verses of the second review's cases (Chemdat Yamim, Mechokekei Yehudah, Siftei
# Chakhamim, Gur Aryeh, Ibn Ezra, Ramban) and of the correct links an earlier
# version of the guards rejected (Reshit Chochmah, Arvei Nachal, Or LaShamayim).
SECOND_REVIEW_VERSES = {
    'I Samuel 1:1': 'ויהי איש אחד מן הרמתים צופים מהר אפרים ושמו אלקנה בן ירחם בן אליהוא בן תחו בן צוף אפרתי',
    'I Samuel 3:3': 'ונר אלהים טרם יכבה ושמואל שכב בהיכל יהוה אשר שם ארון אלהים',
    'I Samuel 11:6': 'ותצלח רוח אלהים על שאול בשמעו את הדברים האלה ויחר אפו מאד',
    'I Samuel 11:7': 'ויקח צמד בקר וינתחהו וישלח בכל גבול ישראל ביד המלאכים לאמר אשר איננו יצא אחרי שאול',
    'I Samuel 15:4': 'וישמע שאול את העם ויפקדם בטלאים מאתים אלף רגלי ועשרת אלפים את איש יהודה',
    'I Samuel 16:12': 'וישלח ויביאהו והוא אדמוני עם יפה עינים וטוב ראי ויאמר יהוה קום משחהו כי זה הוא',
    'I Samuel 16:23': 'והיה בהיות רוח אלהים אל שאול ולקח דוד את הכנור ונגן בידו',
    'I Samuel 31:4': 'ויאמר שאול לנשא כליו שלף חרבך ודקרני בה פן יבואו הערלים האלה ודקרני והתעללו בי',
    'I Chronicles 10:4': 'ויאמר שאול אל נשא כליו שלף חרבך ודקרני בה פן יבאו הערלים האלה והתעללו בי',
    'II Samuel 12:13': 'ויאמר דוד אל נתן חטאתי ליהוה ויאמר נתן אל דוד גם יהוה העביר חטאתך לא תמות',
    'II Samuel 12:14': 'אפס כי נאץ נאצת את איבי יהוה בדבר הזה גם הבן הילוד לך מות ימות',
    'II Samuel 16:10': 'ויאמר המלך מה לי ולכם בני צרויה כי יקלל וכי יהוה אמר לו קלל את דוד ומי יאמר מדוע עשיתה כן',
    'II Samuel 16:12': 'אולי יראה יהוה בעיני והשיב יהוה לי טובה תחת קללתו היום הזה',
    'II Samuel 16:13': 'וילך דוד ואנשיו בדרך ושמעי הלך בצלע ההר לעמתו הלוך ויקלל ויסקל באבנים לעמתו ועפר בעפר',
    'Genesis 45:12': 'והנה עיניכם ראות ועיני אחי בנימין כי פי המדבר אליכם',
    'Genesis 46:8': 'ואלה שמות בני ישראל הבאים מצרימה יעקב ובניו בכר יעקב ראובן',
    'Exodus 1:1': 'ואלה שמות בני ישראל הבאים מצרימה את יעקב איש וביתו באו',
    'Exodus 19:3': 'ומשה עלה אל האלהים ויקרא אליו יהוה מן ההר לאמר כה תאמר לבית יעקב ותגיד לבני ישראל',
    'Exodus 19:17': 'ויוצא משה את העם לקראת האלהים מן המחנה ויתיצבו בתחתית ההר',
    'Exodus 20:19': 'ויאמר יהוה אל משה כה תאמר אל בני ישראל אתם ראיתם כי מן השמים דברתי עמכם',
    'Exodus 39:31': 'ויתנו עליו פתיל תכלת לתת על המצנפת מלמעלה כאשר צוה יהוה את משה',
    'Numbers 19:13': 'כל הנגע במת בנפש האדם אשר ימות ולא יתחטא את משכן יהוה טמא ונכרתה הנפש ההוא מישראל',
    'Deuteronomy 4:23': 'השמרו לכם פן תשכחו את ברית יהוה אלהיכם אשר כרת עמכם ועשיתם לכם פסל תמונת כל אשר צוך '
                        'יהוה אלהיך',
    'Deuteronomy 5:5': 'אנכי עמד בין יהוה וביניכם בעת ההוא להגיד לכם את דבר יהוה כי יראתם מפני האש ולא עליתם בהר',
    'Deuteronomy 5:12': 'שמור את יום השבת לקדשו כאשר צוך יהוה אלהיך',
    'Deuteronomy 5:16': 'כבד את אביך ואת אמך כאשר צוך יהוה אלהיך למען יאריכן ימיך',
    'Deuteronomy 12:17': 'לא תוכל לאכל בשעריך מעשר דגנך ותירשך ויצהרך ובכרת בקרך וצאנך וכל נדריך אשר תדר',
    'Deuteronomy 20:17': 'כי החרם תחרימם החתי והאמרי הכנעני והפרזי החוי והיבוסי כאשר צוך יהוה אלהיך',
    'Ibn Ezra on Exodus 20:19': 'פירוש',
    'Ramban on Exodus 19:3': 'פירוש',
}

SAMUEL_KINGS = {'I Samuel': 'I Kings', 'II Samuel': 'II Kings'}


class SecondReviewTest(ReviewedFalsePositivesTest):
    """The second review's wrong links, and correct links the first guards rejected."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, SECOND_REVIEW_VERSES).start()

    def samuel(self, text, anchor, numbers, book='I Samuel'):
        refs = [f'{book} {lb._numeral(numbers[0])}:{lb._numeral(numbers[1])}',
                f'{SAMUEL_KINGS[book]} {lb._numeral(numbers[0])}:{lb._numeral(numbers[1])}']
        return self.alias(text, anchor, anchor.split()[0], numbers, refs)

    def deut(self, text, anchor, numbers):
        chapter, verse = (lb._numeral(number.strip("'")) for number in numbers)
        refs = [f'Genesis {chapter}:{verse}', f'Deuteronomy {chapter}:{verse}']
        return self.alias(text, anchor, anchor.split()[0], numbers, refs)

    def test_a_quotation_of_a_verse_in_another_book_rejects_the_address(self):
        # Chemdat Yamim: I Samuel 16:12, Exodus 1:1 (or Genesis 46:8), I Samuel 31:4 / I Chronicles 10:4.
        line = ('ולמה כתיב בדוד: אדמוני (שמ"א טז יב), והוא צדיק גמור. ד"א. בדוד כתיב: אדמוני עם יפה עיניים '
                '(שמ"ב טז יב), אבל עשו כתיב ביה: גבה עינים (תהלים קא ה).')
        self.assertIsNone(self.samuel(line, 'שמ"ב טז יב', ('טז', 'יב'), 'II Samuel'))
        # The correct address on the same line stays.
        self.assertEqual(self.samuel(line, 'שמ"א טז יב', ('טז', 'יב')), 'I Samuel 16:12')
        self.assertIsNone(self.samuel('אין אלה, אלא ישראל, דכתיב: ואלה שמות בני ישראל (שמ"א א א). כָעָב תעופינה',
                                      'שמ"א א א', ('א', 'א')))
        # The quotation leaves words out ("..."): the run of Chronicles still holds it.
        self.assertIsNone(self.samuel('וכן אמר שאול: פן יָבֹאו הערלים האלה... והתעללו בי (שמ"א טו ד). ולמה, שאול',
                                      'שמ"א טו ד', ('טו', 'ד')))

    def test_the_cited_verses_own_phrase_with_one_more_word(self):
        # Mechokekei Yehudah: 4:23 has "אשר צוך ה' אלהיך"; "כאשר צוך" is 5:12's, 5:16's and 20:17's.
        text = ('ומצינו לפעמים צווי בלא "על" לפי דעת הח\' ז"ל, כאשר צוך ד\' אלהיך" (דבר\' ד כג) ושם פי\' הח\' ז"ל '
                '"כאשר צוך, או מלת צוך שלא לעשות":')
        self.assertEqual(self.deut(text, "דבר' ד כג", ('ד', 'כג')), 'Deuteronomy 4:23')

    def test_one_quotation_of_two_verses_cited_by_one_of_them(self):
        # Arvei Nachal quotes 12:13 into 12:14 and cites 12:13.
        text = ('דוד המלך ע"ה אמר לנתן הנביא חטאתי לה\' והשיבו גם ה\' העביר חטאתך ואולם ניאצת את אויבי ה\' כו\' '
                '(שמ"ב יב, יג). הכוונה, דאיתא במדרש')
        self.assertEqual(self.samuel(text, 'שמ"ב יב, יג', ('יב', 'יג'), 'II Samuel'), 'II Samuel 12:13')
        # Reshit Chochmah opens with 11:6 and cites 11:7, which it reaches after "וגו'".
        text = ('ח\' שהיה מבזבז ממונו וחס על ממונם של ישראל, שנאמר (שמ"א יא, ז) ותצלח רוח אלהים אל שאול בשומעו '
                'וגו\' ויקח צמד בקר וינתחהו. ט\' שהיה')
        self.assertEqual(self.samuel(text, 'שמ"א יא, ז', ('יא', 'ז')), 'I Samuel 11:7')
        # Without the words of the cited verse, the other verse still rejects it.
        text = 'שנאמר (שמ"א יא, ז) ותצלח רוח אלהים אל שאול בשומעו וגו\'. ט\' שהיה'
        self.assertIsNone(self.samuel(text, 'שמ"א יא, ז', ('יא', 'ז')))

    def test_a_quotation_closed_by_vechulei_owns_the_address(self):
        # Reshit Chochmah: the next clause quotes 16:10.
        text = ('ובמעשיו שעִפֵּר בעפר וכו\' (שמ"ב טז, יג), ואמר כי ה\' אמר לו קלל את דוד ומי יאמר מדוע עשית כן, '
                'לכן ידאג')
        self.assertEqual(self.samuel(text, 'שמ"ב טז, יג', ('טז', 'יג'), 'II Samuel'), 'II Samuel 16:13')
        self.assertIsNone(self.samuel(text.replace(" וכו'", ''), 'שמ"ב טז, יג', ('טז', 'יג'), 'II Samuel'))

    def test_the_explained_verse_named_as_such(self):
        # Or LaShamayim: "ובזה פירשנו הפסוק" and the verse's own words after it.
        text = ('כמ"ש הרמב"ם שבאיזה עולם שאדם חושב שמה הוא. ובזה פירשנו הפסוק (שמ"א ג, ג) ושמואל שוכב בהיכל ה\', '
                'והקשה רש"י ז"ל')
        self.assertEqual(self.samuel(text, 'שמ"א ג, ג', ('ג', 'ג')), 'I Samuel 3:3')
        # His explanation without the verse named stays unlinked.
        self.assertIsNone(self.samuel('ובזה פירשנו (שמ"א ג, ג) והנה', 'שמ"א ג, ג', ('ג', 'ג')))

    def test_a_verse_cited_inside_a_quoted_writer(self):
        # Mechokekei Yehudah quotes Ramban, "וז"ל", and Ramban quotes Exodus 39:31.
        text = ('וכן פי\' הרמב"ן וז"ל "וכן אמר ויתנו עליו פתיל תכלת לתת על המצנפת מלמעלה (למטה לט לא) כי שם '
                'ינתן בקשר')
        self.assertEqual(self.relative(text, 'למטה לט לא', 'Mechokekei Yehudah; Yahel Ohr, Exodus 28:50:1',
                                       [('RELATIVE', 'למטה'), ('NUMBERED', 'לט'), ('NUMBERED', 'לא')]),
                         ('Exodus 39:31', 'below'))
        # Without "וז"ל" the address is still Ramban's.
        self.assertIsNone(self.relative(text.replace('וז"ל ', ''), 'למטה לט לא',
                                        'Mechokekei Yehudah; Yahel Ohr, Exodus 28:50:1',
                                        [('RELATIVE', 'למטה'), ('NUMBERED', 'לט'), ('NUMBERED', 'לא')]))

    def test_an_address_of_another_writers_words(self):
        # Mechokekei Yehudah: Abarbanel's question, Ibn Ezra's words "וכן יאמר (...) ..." / "יאמר הח' ז"ל".
        for text, anchor, numbers in [
                ('(יד) וכן ישאל הרדי"א בשאלותיו (דבר\' ה יב) כי זכור אינו שמור, ובהיותם מלות שונות',
                 "דבר' ה יב", ('ה', 'יב')),
                ('(לה) וכן יאמר (דבר\' ה ה) "אל תשית לב אל המלות (פי\' בדברות האחרונות)', "דבר' ה ה", ('ה', 'ה')),
                ('ושב אל הבעל כשאר המאמרים שבזה הענין, וכן יאמר הח\' ז"ל (דבר\' יב יז) "והמכחשים אמרו כי הם שנים '
                 'בכורים', "דבר' יב יז", ('יב', 'יז'))]:
            with self.subTest(anchor=anchor):
                self.assertIsNone(self.deut(text, anchor, numbers))
        # A bare "כתב" before the address, then the verse he wrote on: Ibn Ezra on 6:4 is meant.
        self.assertIsNone(self.deut('(פי\' שם תואר), וכן כתב (דבר\' ו ג) עה"פ "שמע ישראל", וכן בס\'', "דבר' ו ג",
                                    ('ו', 'ג')))
        # Gur Aryeh's "שכן כתב" before the verse's words is Scripture writing.
        self.assertEqual(self.deut('שכן כתב (דבר\' ה יב) שמור את יום השבת, והטעם', "דבר' ה יב", ('ה', 'יב')),
                         'Deuteronomy 5:12')
        # "יאמר" with the verse's own words is the verse.
        self.assertEqual(self.deut('וכן יאמר (דבר\' ה יב) שמור את יום השבת, והטעם', "דבר' ה יב", ('ה', 'יב')),
                         'Deuteronomy 5:12')
        # Siftei Chakhamim: Rashi's explanation at the verse ("כדפירש"י גבי ..."); without
        # Rashi's text there it links nowhere (with it, see FifthReviewTest).
        text = 'איך הורשה לדבר עם אחיו בלה"ק כדפירש"י גבי פי המדבר אליכם (לעיל מה יב). י"ל שהתנה'
        parts = [('RELATIVE', 'לעיל'), ('NUMBERED', 'מה'), ('NUMBERED', 'יב')]
        self.assertIsNone(self.relative(text, 'לעיל מה יב', 'Siftei Chakhamim, Genesis 47:5:1', parts))
        self.assertEqual(self.relative(text.replace('כדפירש"י גבי', 'כדכתיב'), 'לעיל מה יב',
                                       'Siftei Chakhamim, Genesis 47:5:1', parts), ('Genesis 45:12', 'above'))
        # Gur Aryeh: how Onkelos translated the verse.
        text = 'ומה שתרגם אונקלוס "או בנפש אדם אשר ימות" (ר\' להלן יט, יג) \'בנפשא דאנשא\', זהו בשביל'
        self.assertIsNone(self.relative(text, "ר' להלן יט, יג", 'Gur Aryeh on Bamidbar 5:2:1',
                                        [('RELATIVE', 'להלן'), ('NUMBERED', 'יט'), ('NUMBERED', 'יג')]))

    def test_a_first_person_word_far_from_the_address(self):
        # Ibn Ezra on Exodus 23:24: "אתם ראיתם" is the verse; "שהזכרתי" is about his earlier remark.
        text = 'זהו שהזכרתי שתחלת ספר הברית, אתם ראיתם (למעלה כ יט) שהזהיר על ע"ג, וסוף הספר'
        self.assertEqual(self.relative(text, 'למעלה כ יט', 'Ibn Ezra on Exodus 23:24:1'), ('Exodus 20:19', 'above'))
        # A locating word or the verse's own words between them keep it his: "כמו שפרשתי במלת ...".
        for lead in ('וכן פירשנו למעלה אצל "אתם ראיתם"', 'כמו שפרשתי במלת "אתם ראיתם"'):
            with self.subTest(lead=lead):
                self.assertEqual(self.relative(f'{lead} (למעלה כ יט) והנה', 'למעלה כ יט', 'Ibn Ezra on Exodus 23:24:1'),
                                 ('Ibn Ezra on Exodus 20:19', 'above'))

    def test_two_identical_addresses_on_one_line(self):
        # Ramban on Exodus 19:20: the verse first, then his own explanation of it.
        text = ("וְהַדִּבּוּר עִם מֹשֶׁה בְּכָל הַפָּרָשָׁה בַּשֵּׁם הַמְיֻחָד, וְהָעֲלִיָּה (לעיל פסוק ג) וְהַיְּצִיאָה (שם פסוק יז) "
                "לִקְרַאת מְקוֹם הַכָּבוֹד, כְּמוֹ שֶׁפֵּרַשְׁתִּי (לעיל פסוק ג), וְהִזְהִיר פֶּן יֶהֶרְסוּ אֶל ה' לִרְאוֹת, כִּי גַּם")
        parts = [('RELATIVE', 'לעיל'), ('NUMBERED', 'ג')]
        found = []
        for occurrence in (0, 1):
            rr = citation(text, 'לעיל פסוק ג', parts, failed=True, occurrence=occurrence)
            result = lb.tanakh_relative_ref(rr, text, *rr.raw_entity.span.range,
                                            factory('Ramban on Exodus 19:20:1'), factory)
            found.append(None if result is None else (result[0].normal(), result[2].normal()))
        self.assertEqual(found, [('Exodus 19:3', 'Exodus 19:3'), ('Ramban on Exodus 19:3', 'Exodus 19:3')])

    def test_short_runs_of_another_book_and_scripture_speaking_stay_linked(self):
        # Lines the cross-book check and the speech verbs rejected in a trial of these fixes.
        with mock.patch.dict(VERSES, {
                'Deuteronomy 22:23': 'כי יהיה נער בתולה מארשה לאיש ומצאה איש בעיר ושכב עמה',
                'I Kings 1:2': 'ויאמרו לו עבדיו יבקשו לאדני המלך נערה בתולה ועמדה לפני המלך',
                'Deuteronomy 9:15': 'ואפן וארד מן ההר וההר בער באש ושני לחת הברית על שתי ידי',
                'Isaiah 49:22': 'כה אמר אדני יהוה הנה אשא אל גוים ידי ואל עמים ארים נסי',
                'II Samuel 21:2': 'ויקרא המלך לגבענים ויאמר אליהם והגבענים לא מבני ישראל המה',
                'Psalms 33:9': 'כי הוא אמר ויהי הוא צוה ויעמד',
                'Deuteronomy 5:28': 'ואתה פה עמד עמדי ואדברה אליך את כל המצוה',
                'Exodus 5:22': 'וישב משה אל יהוה ויאמר אדני למה הרעתה לעם הזה למה זה שלחתני'}):
            # Ibn Ezra, Mechokekei Yehudah: "נערה בתולה" is in Kings; Deuteronomy writes "נער".
            self.assertEqual(self.deut('גם לנקבה "כי יהיה נערה בתולה" (דבר\' כב כג),', "דבר' כב כג", ('כב', 'כג')),
                             'Deuteronomy 22:23')
            # Ibn Ezra: "גם ידי" is prose and one quoted word.
            self.assertEqual(self.deut('מדבר יָדִי גם יָדָי (דבר\' ט טו), וסימן רבים', "דבר' ט טו", ('ט', 'טו')),
                             'Deuteronomy 9:15')
            # Reshit Chochmah: "וכן הוא אומר" introduces the verse.
            text = 'ועברתם שמורה נצח, וכן הוא אומר (שמ"ב כא, ב) על הגבעונים בשביל שלא מחלו'
            self.assertEqual(self.samuel(text, 'שמ"ב כא, ב', ('כא', 'ב'), 'II Samuel'), 'II Samuel 21:2')
            # Mechokekei Yehudah: "הכתוב יאמר" and the verse's words.
            text = 'וכן כתב הרד"ק בשרש "עמד" הכתוב יאמר ואתה פה עמוד עמדי (דבר\' ה\' כח) אפשר שנגזרה'
            self.assertEqual(self.deut(text, "דבר' ה' כח", ("ה'", 'כח')), 'Deuteronomy 5:28')
            # Gur Aryeh: a named writer asks about the verse he quotes.
            text = 'הקשה הרא"ם דמהכא משמע "למה זה שלחתני" (לעיל ה, כב) הוא שאלה'
            self.assertEqual(self.relative(text, 'לעיל ה, כב', 'Gur Aryeh on Shemot 6:1:1',
                                           [('RELATIVE', 'לעיל'), ('NUMBERED', 'ה'), ('NUMBERED', 'כב')]),
                             ('Exodus 5:22', 'above'))

    def test_square_brackets_are_read_like_parentheses(self):
        refs = ['Genesis 15:1', 'Deuteronomy 15:1']
        for text in ('וכן [דבר׳ טו א] שמור את חדש האביב ועשית פסח', 'וכן (דבר׳ טו א) שמור את חדש האביב ועשית פסח'):
            with self.subTest(text=text):
                self.assertIsNone(self.alias(text, 'דבר׳ טו א', 'דבר׳', ('טו', 'א'), refs))
        text = 'וכן פירש"י ז"ל [דבר\' יא ל] "כל מקום שנאמר אחרי מופלג הוא", ואם'
        self.assertIsNone(self.alias(text, "דבר' יא ל", "דבר'", ('יא', 'ל'), ['Genesis 11:30', 'Deuteronomy 11:30']))
        text = 'וכן [דבר׳ טז א] שמור את חדש האביב ועשית פסח'
        self.assertEqual(self.alias(text, 'דבר׳ טז א', 'דבר׳', ('טז', 'א'), ['Genesis 16:1', 'Deuteronomy 16:1']),
                         'Deuteronomy 16:1')
        # A bracket closed by the other kind is no pair.
        self.assertIsNone(self.alias('וכן (דבר׳ טז א] שמור את חדש האביב', 'דבר׳ טז א', 'דבר׳', ('טז', 'א'),
                                     ['Genesis 16:1', 'Deuteronomy 16:1']))


class SkeletonIndexTest(unittest.TestCase):
    def test_verses_are_found_by_position_in_any_book(self):
        index = lb._skeleton_index_from({'A': [('A 1:1', 'א ב ג'), ('A 1:2', 'ד ה')],
                                         'B': [('B 1:1', 'ב ג'), ('B 1:2', ''), ('B 1:3', 'ו ב ג')]})
        self.assertEqual([normal for normal, _text in index.verses_with(' ב ג ')], ['A 1:1', 'B 1:1', 'B 1:3'])
        self.assertEqual(index.verses_with(' ד ה ')[0][1], ' ד ה ')
        # A run across two verses, or across two books, lies in neither.
        self.assertEqual(index.verses_with(' ג ד '), [])
        self.assertIn(' ג ד ', index.corpus)
        self.assertEqual(index.verses_with(' ה ב '), [])
        self.assertTrue(index.has_pair('ב', 'ג') and index.has_pair('ו', 'ב'))
        self.assertGreater(index.weight('ו'), index.weight('ב'))


class RecoveredChapterIbidTest(Fixtures, unittest.TestCase):
    """A following "שם" keeps the chapter of a recovered citation, on every recovery path."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, {
            'I Samuel 14:6': 'ויאמר יהונתן אל הנער נשא כליו לכה ונעברה אל מצב הערלים האלה',
            'I Samuel 14:18': 'ויאמר שאול לאחיה הגישה ארון האלהים',
            'I Samuel 17:3': 'ופלשתים עמדים אל ההר מזה וישראל עמדים אל ההר מזה והגיא ביניהם',
            'I Samuel 17:6': 'ומצחת נחשת על רגליו וכידון נחשת בין כתפיו',
            'I Samuel 17:18': 'ואת עשרת חרצי החלב האלה תביא לשר האלף'}).start()

    def run_line(self, text, citations, context='Ibn Ezra on Exodus 16:25:1'):
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=citations)])
        records, _ = lb.process_batch(linker, lb.BookKey('Sefaria', 'חמדת ימים'),
                                      [(5, text, context)], lambda _m: None, context_ref_factory=factory)
        return [(text[r.start:r.end], r.target_ref) for r in records]

    def test_a_verse_number_after_a_recovered_chapter(self):
        text = 'מלחמת דוד וגלית (שמ"א יז) ואמר דוד (שם פסוק ו) והנה'
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=()):
            for ibid, expected in [('I Samuel 14:6', []), ('I Samuel 17:6', [('שם פסוק ו', 'I Samuel 17:6')])]:
                with self.subTest(ibid=ibid):
                    citations = [
                        citation(text, 'שמ"א יז', [('NAMED', 'שמ"א'), ('NUMBERED', 'יז')],
                                 refs=[factory('I Samuel 17'), factory('I Kings 17')]),
                        citation(text, 'שם פסוק ו', [('IBID', 'שם'), ('NUMBERED', 'פסוק ו')], refs=[factory(ibid)])]
                    self.assertEqual(self.run_line(text, citations), [('שמ"א יז', 'I Samuel 17')] + expected)
        recovered = factory('I Samuel 17')
        ibid = citation(text, 'שם פסוק ו', [('IBID', 'שם'), ('NUMBERED', 'פסוק ו')], refs=[factory('I Samuel 14:6')])
        self.assertFalse(lb.continues_recovered_citation(ibid, factory('I Samuel 14:6'), recovered))
        # "שם" alone after a chapter proves no verse.
        bare = citation(text, 'שם', [('IBID', 'שם')], refs=[factory('I Samuel 17:3')])
        self.assertFalse(lb.continues_recovered_citation(bare, factory('I Samuel 17:3'), recovered))

    def test_an_address_the_ner_joined_to_lekaman(self):
        text = 'כמבואר לקמן (שמ"א יז ג) ועמדו (שם שם יח) והנה'
        first = citation(text, 'לקמן (שמ"א יז ג', [('RELATIVE', 'לקמן'), ('NAMED', 'שמ"א'), ('NUMBERED', 'יז'),
                                                   ('NUMBERED', 'ג')], failed=True)
        address = (factory('I Samuel 17:3'), (text.index('שמ"א'), text.index('שמ"א') + len('שמ"א יז ג')), (), True)
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=()), \
                mock.patch.object(lb, 'parenthesized_address', return_value=address):
            for ibid, expected in [('I Samuel 14:18', []), ('I Samuel 17:18', [('שם שם יח', 'I Samuel 17:18')])]:
                with self.subTest(ibid=ibid):
                    second = citation(text, 'שם שם יח', [('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'יח')],
                                      refs=[factory(ibid)])
                    self.assertEqual(self.run_line(text, [first, second]),
                                     [('שמ"א יז ג', 'I Samuel 17:3')] + expected)


# Verses and commentary of the third review's cases (Chemdat Yamim, Mechokekei
# Yehudah Karnei Ohr and Yahel Ohr, Aspaklaria), as Sefaria prints them.
THIRD_REVIEW_VERSES = {
    'I Samuel 14:17': 'ויאמר שאול לעם אשר אתו פקדו נא וראו מי הלך מעמנו ויפקדו והנה אין יונתן ונשא כליו',
    'I Samuel 15:3': 'עתה לך והכיתה את עמלק והחרמתם את כל אשר לו ולא תחמל עליו והמתה מאיש עד אשה מעלל ועד יונק '
                     'משור ועד שה מגמל ועד חמור',
    'I Samuel 15:12': 'וישכם שמואל לקראת שאול בבקר ויגד לשמואל לאמר בא שאול הכרמלה והנה מציב לו יד ויסב ויעבר וירד '
                      'הגלגל',
    'I Samuel 15:18': 'וישלחך יהוה בדרך ויאמר לך והחרמתה את החטאים את עמלק ונלחמת בו עד כלותם אותם',
    # "את עמלק" alone is common: only "והחרמת" makes the quotation 15:18's.
    'Exodus 17:13': 'ויחלש יהושע את עמלק ואת עמו לפי חרב',
    'I Samuel 14:48': 'ויעש חיל ויך את עמלק ויצל את ישראל מיד שסהו',
    'I Samuel 15:7': 'ויך שאול את עמלק מחוילה בואך שור אשר על פני מצרים',
    'I Samuel 16:18': 'ויען אחד מהנערים ויאמר הנה ראיתי בן לישי בית הלחמי ידע נגן וגבור חיל ואיש מלחמה ונבון דבר '
                      'ואיש תאר ויהוה עמו',
    'II Samuel 17:25': 'ואת עמשא שם אבשלם תחת יואב על הצבא ועמשא בן איש ושמו יתרא הישראלי אשר בא אל אביגל בת נחש '
                       'אחות צרויה אם יואב',
    'Deuteronomy 4:11': 'ותקרבון ותעמדון תחת ההר וההר בער באש עד לב השמים חשך ענן וערפל',
    'Deuteronomy 5:20': 'ויהי כשמעכם את הקול מתוך החשך וההר בער באש ותקרבון אלי כל ראשי שבטיכם וזקניכם',
    'Deuteronomy 9:15': 'ואפן וארד מן ההר וההר בער באש ושני לוחת הברית על שתי ידי',
    'Ibn Ezra on Deuteronomy 4:23:3': 'כאשר צוך או מלת צוך שלא לעשות',
    'Exodus 12:37': 'ויסעו בני ישראל מרעמסס סכתה כשש מאות אלף רגלי הגברים לבד מטף',
    'Numbers 1:46': 'ויהיו כל הפקדים שש מאות אלף ושלשת אלפים וחמש מאות וחמשים',
    'Deuteronomy 13:7': 'כי יסיתך אחיך בן אמך או בנך או בתך או אשת חיקך או רעך אשר כנפשך בסתר לאמר נלכה ונעבדה '
                        'אלהים אחרים אשר לא ידעת אתה ואבתיך',
    'Deuteronomy 14:22': 'עשר תעשר את כל תבואת זרעך היצא השדה שנה שנה',
    'Deuteronomy 22:8': 'כי תבנה בית חדש ועשית מעקה לגגך ולא תשים דמים בביתך כי יפל הנפל ממנו',
    'Deuteronomy 24:20': 'כי תחבט זיתך לא תפאר אחריך לגר ליתום ולאלמנה יהיה',
    'Deuteronomy 27:4': 'והיה בעברכם את הירדן תקימו את האבנים האלה אשר אנכי מצוה אתכם היום בהר עיבל ושדת אותם בשיד',
    'Exodus 12:19': 'שבעת ימים שאר לא ימצא בבתיכם כי כל אכל מחמצת ונכרתה הנפש ההוא מעדת ישראל בגר ובאזרח הארץ',
    'Exodus 21:18': 'וכי יריבן אנשים והכה איש את רעהו באבן או באגרף ולא ימות ונפל למשכב',
    'Exodus 21:19': 'אם יקום והתהלך בחוץ על משענתו ונקה המכה רק שבתו יתן ורפא ירפא',
    'Rashi on I Samuel 14:17:1': 'פקדו לשון פקידה כמו ותפקדנו לבקרים איוב ז יח',
    'Radak on I Samuel 14:17:1': 'פקדו נא כמו פקדתי אתכם והוא ענין זכירה והשגח על הדבר',
    'Malbim on II Samuel 17:25:1': 'ואת עמשא וספר שאם עמשא ואם יואב היו אחיות שתיהן בנות ישי והיה לעמשא יתרון על יואב '
                                   'מצד אביו כי יואב נקרא אחר אמו בן צרויה',
    'Ibn Ezra on Deuteronomy 13:7:1': 'כי יסיתך אחיך הטעם אפי אחיך',
    'Ibn Ezra on Deuteronomy 13:7:2': 'וטעם בן אמך שהייתם בבטן אחת והאם כגוף והאב כצורה והצורה לא יבינוה כי אם '
                                      'מתי מעט',
    'Ibn Ezra on Deuteronomy 14:22:2': 'היוצא השדה שנה שנה אמר רבי יהודה הלוי הספרדי וחז ל אמרו שהוא מעשר שני ודע '
                                       'אם תחל ממעל הנה האחד ראש ואם ממטה הנה העשירי וזה סוד הבכור והמעשר',
    'Ibn Ezra on Deuteronomy 22:8:1': 'כי תבנה בית חדש נדבקה זאת הפרשה אחר שנלחמו והם בארץ החל במצות הבית',
    'Ibn Ezra on Deuteronomy 22:8:3': 'הנופל נקרא על שם סופו וכן יומת המת וכן ובגדי ערומים תפשיט ויתרוצצו הבנים '
                                      'ומלות רבות לאין מספר נקראו על שם סופם ולא נדע אם כן דרך הלשון',
}


def _commentary(title, base):
    return (NS(title=title, dependence='Commentary', base_text_titles=[base],
               categories=['Tanakh', 'Commentary']), _node(['Perek', 'Pasuk', 'Integer'], full_title=title))


THIRD_REVIEW_COMMENTARIES = {
    'Rashi on I Samuel': _commentary('Rashi on I Samuel', 'I Samuel'),
    'Radak on I Samuel': _commentary('Radak on I Samuel', 'I Samuel'),
    'Malbim on II Samuel': _commentary('Malbim on II Samuel', 'II Samuel'),
    'Ibn Ezra on Deuteronomy': _commentary('Ibn Ezra on Deuteronomy', 'Deuteronomy'),
    'Mechokekei Yehudah; Yahel Ohr, Genesis': (
        NS(title='Mechokekei Yehudah; Yahel Ohr', dependence='commentary',
           base_text_titles=['Genesis', 'Exodus', 'Deuteronomy', 'Ibn Ezra on Genesis', 'Ibn Ezra on Deuteronomy'],
           categories=['Tanakh', 'Acharonim on Tanakh', 'Mechokekei Yehudah']),
        _node(['Perek', 'Integer', 'Integer'], 'Genesis', _ROOT, 'Mechokekei Yehudah; Yahel Ohr, Genesis')),
}
NAMED_COMMENTARIES = {
    'I Samuel': {'רש"י': ('Rashi on I Samuel',), 'רד"ק': ('Radak on I Samuel',)},
    'II Samuel': {'מלבי"ם': ('Malbim on II Samuel',)},
}


class ThirdReviewTest(Fixtures, unittest.TestCase):
    """The third review's wrong links, through the guards and through the record path."""

    alias = ReviewedFalsePositivesTest.alias
    samuel = SecondReviewTest.samuel
    deut = SecondReviewTest.deut

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, {**REVIEW_VERSES, **SECOND_REVIEW_VERSES, **THIRD_REVIEW_VERSES}).start()
        mock.patch.dict(COMMENTARIES, THIRD_REVIEW_COMMENTARIES).start()
        mock.patch.object(lb, '_commentaries_named', lambda book: NAMED_COMMENTARIES.get(book, {})).start()

    def records(self, book, lines, citations, **kwargs):
        by_line = dict(citations)
        linker = NS(bulk_link=lambda texts, **_k: [NS(resolved_refs=by_line.get(text, [])) for text in texts])
        records, _ = lb.process_batch(linker, book, lines, lambda _m: None, context_ref_factory=factory, **kwargs)
        return [(r.line_index, lines[[li for li, *_ in lines].index(r.line_index)][1][r.start:r.end], r.target_ref)
                for r in records]

    def test_a_quotation_with_words_of_the_verse_left_out(self):
        # Chemdat Yamim: I Samuel 15:12 and 15:18, printed as chapter 16.
        text = ('בקרו שליהושע, דכתיב: וישכם יהושע בבקר (יהושע ו יב), סוד מלכו"ת. בקרו שלשמואל הרמתי, דכתיב: '
                'וישכם שמואל בבקר (שמ"א טז יב), סוד גבור"ה.')
        self.assertIsNone(self.samuel(text, 'שמ"א טז יב', ('טז', 'יב')))
        text = ('ויאמר משה אל יהושע וגו\' צא הלחם בעמלק (שם ט). וכן כתוב בימי שמואל, אמר לשאול: והחרמת את '
                'עמלק (שמ"א טז יח). יהושע ושאול, כנגד שני כוחות')
        self.assertIsNone(self.samuel(text, 'שמ"א טז יח', ('טז', 'יח')))
        # The same quotations at their own addresses, and line 917's "אדמוני", stay linked.
        self.assertEqual(self.samuel('דכתיב: וישכם שמואל בבקר (שמ"א טו יב), סוד גבורה', 'שמ"א טו יב', ('טו', 'יב')),
                         'I Samuel 15:12')
        self.assertEqual(self.samuel('אמר לשאול: והחרמת את עמלק (שמ"א טו יח). יהושע', 'שמ"א טו יח', ('טו', 'יח')),
                         'I Samuel 15:18')
        self.assertEqual(self.samuel('ולמה כתיב בדוד: אדמוני (שמ"א טז יב), והוא צדיק', 'שמ"א טז יב', ('טז', 'יב')),
                         'I Samuel 16:12')
        # Ibn Ezra leaves out the "ו" of 5:20's "וההר בער באש": the "ההר" of 4:11 and 9:15 is no other quotation.
        text = 'כי זה כמו "שלחו באש מקדשך" (תה\' עד ז), וככה ההר בוער באש (דבר\' ה כ):'
        self.assertEqual(self.deut(text, "דבר' ה כ", ('ה', 'כ')), 'Deuteronomy 5:20')
        # Gur Aryeh's "שש מאות אלף" is 12:37's "כשש", and "היו" ("ה") is not Numbers 1:46's "ויהיו".
        self.assertIn('כשש', lb._quoted_word_forms('שש'))
        self.assertIn('ההר', lb._quoted_word_forms('וההר'))
        self.assertEqual(lb._quoted_word_forms(lb._skeleton_word('היו')), {'ה'})
        self.assertTrue(lb._gapped_match(['שש', 'מאת', 'אלף'], 'וסע בנ ישראל כשש מאת אלף רגל'.split()))
        text = 'שהרי הזכרים בלבד היו שש מאות אלף (להלן יב, לז), וכנגד הנקיבות גם כן צריך'
        self.assertEqual(ReviewedFalsePositivesTest.relative(self, text, 'להלן יב, לז', 'Gur Aryeh on Shemot 10:1:1',
                                                             [('RELATIVE', 'להלן'), ('NUMBERED', 'יב'), ('NUMBERED', 'לז')]),
                         ('Exodus 12:37', 'below'))

    def test_a_quoted_word_of_one_verse(self):
        def deut(text, chapter, verse):
            numbers = (lb._numeral(chapter), lb._numeral(verse))
            return self.alias(text, f"דבר', {chapter} {verse}", "דבר'", (chapter, verse),
                              ['Genesis %d:%d' % numbers, 'Deuteronomy %d:%d' % numbers])

        # Mechokekei Yehudah Karnei Ohr: "תפאר" is Deuteronomy 24:20's alone.
        text = ('כמו "פארות" (יחז\' יז ו) "תפאר" (דבר\', כז ד) "מסעף פארה" (ישעי\' י לג), "בסעיפותיו קננו" '
                '(יחז\' לא ו), כלומר')
        self.assertIsNone(deut(text, 'כז', 'ד'))
        self.assertEqual(deut(text.replace("דבר', כז ד", "דבר', כד כ"), 'כד', 'כ'), 'Deuteronomy 24:20')
        # Not in quotation marks, it is the writer's own word.
        self.assertEqual(deut('ולשון תפאר (דבר\', כז ד) והנה', 'כז', 'ד'), 'Deuteronomy 27:4')

    def test_the_commentary_a_supercommentary_explains(self):
        book = lb.BookKey('Sefaria', 'מחוקקי יהודה יהל אור')
        context = 'Mechokekei Yehudah; Yahel Ohr, Genesis 25:62:1'
        cases = [
            ('וקראם ערומים על שם סופם, וכ"כ הח\' ז"ל (דבר\' כב ח) וסיים וז"ל "ומלות רבות לאין מספר נקראו על שם '
             'סופן ולא נדע אם כן דרך הלשון":', "דבר' כב ח", 'Ibn Ezra on Deuteronomy 22:8:3'),
            ('וכן (דבר\' יד כב) יאמר "ודע אם תחל ממעל הנה האחד ראש, ואם ממטה הנה העשירי, וזה סוד הבכור '
             'והמעשר", פי\' תמצא', "דבר' יד כב", 'Ibn Ezra on Deuteronomy 14:22:2'),
            ('ורגיל השם צורה אצל הח\' ז"ל, כמו "והצורה לא יבינוה כי אם מתי מעט" (דבר\' יג ז) נשמות צורות אמת',
             "דבר' יג ז", 'Ibn Ezra on Deuteronomy 13:7:2'),
            # The verse's own words, which the commentary quotes as its heading, are the verse.
            ('ככתוב כי תבנה בית חדש (דבר\' כב ח) והנה', "דבר' כב ח", 'Deuteronomy 22:8'),
            # A quotation of the verse touches the address; Ibn Ezra there is cited next.
            ('לפי דעת הח\' ז"ל, כאשר צוך ד\' אלהיך" (דבר\' ד כג) ושם פי\' הח\' ז"ל "כאשר צוך, או מלת צוך '
             'שלא לעשות":', "דבר' ד כג", 'Deuteronomy 4:23'),
        ]
        for text, anchor, expected in cases:
            with self.subTest(expected=expected):
                name, chapter, verse = anchor.split()
                numbers = [lb._numeral(chapter), lb._numeral(verse)]
                rr = citation(text, anchor, [('NAMED', name), ('NUMBERED', chapter), ('NUMBERED', verse)],
                              refs=[factory(f'Genesis {numbers[0]}:{numbers[1]}'),
                                    factory(f'Deuteronomy {numbers[0]}:{numbers[1]}')])
                self.assertEqual(self.records(book, [(5771, text, context)], [(text, [rr])]),
                                 [(5771, anchor, expected)])

    def test_a_commentators_words_under_his_heading(self):
        book = lb.BookKey('MoreBooks', 'אספקלריה אותיות נ - ת')
        rashi = 'פקדו - לשון פקידה, כמו ותפקדנו לבקרים. (שמ"א יד יז)'
        radak = 'פקדו - לשון זכירה והשגחה. (שמ"א יד יז)'
        malbim = 'בן איש - היה לעמשא יתרון על יואב שאביו היה גדול בתורה. (שמ"ב יז כה)'
        lines = [(0, '<h3>פקד</h3>', ''), (1, radak, 'x 2')]
        for at, heading in enumerate(['רש"י', 'רד"ק', 'מלבי"ם'] * 3):
            lines.append((10 + at, f'<h4>{heading}</h4>', ''))
        lines[2:3] = [(10, '<h4>רש"י</h4>', ''), (11, rashi, 'x 11')]
        lines[4:5] = [(12, '<h4>רד"ק</h4>', ''), (13, radak, 'x 13')]
        lines[6:7] = [(14, '<h4>מלבי"ם</h4>', ''), (15, malbim, 'x 15')]

        def samuel(text, book_name, numbers):
            title = 'I Samuel' if book_name == 'שמ"א' else 'II Samuel'
            refs = [factory(f'{title} {numbers}'), factory(f'{SAMUEL_KINGS[title]} {numbers}')]
            anchor = text[text.index(book_name):text.rindex(')')]
            name, chapter, verse = anchor.split()
            return citation(text, anchor, [('NAMED', name), ('NUMBERED', chapter), ('NUMBERED', verse)], refs=refs)

        citations = [(rashi, [samuel(rashi, 'שמ"א', '14:17')]), (radak, [samuel(radak, 'שמ"א', '14:17')]),
                     (malbim, [samuel(malbim, 'שמ"ב', '17:25')])]
        labels = lb.recurring_heading_labels(lines)
        self.assertNotIn(1, labels)  # "פקד" heads one entry only
        self.assertEqual(self.records(book, lines, citations, heading_labels=labels), [
            (1, 'שמ"א יד יז', 'I Samuel 14:17'),  # under no commentator
            (11, 'שמ"א יד יז', 'Rashi on I Samuel 14:17:1'),
            # Radak's "זכירה והשגח'" is not the line's wording: his words are not found, so no link.
            (15, 'שמ"ב יז כה', 'Malbim on II Samuel 17:25:1'),
        ])
        # Without the headings the verse stands, as before.
        self.assertEqual([target for *_x, target in self.records(book, lines, citations)],
                         ['I Samuel 14:17'] * 3 + ['II Samuel 17:25'])


class RecoveredIbidChainTest(Fixtures, unittest.TestCase):
    """A "שם" this linker corrected after a recovered citation is the one the next "שם" continues."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, {**REVIEW_VERSES, **THIRD_REVIEW_VERSES}).start()
        mock.patch.object(lb, '_tanakh_quote_books', return_value=()).start()
        # "תאכלו מצת עד יום האחד ועשרים" is unique to Exodus 12:18 in the complete corpus.
        mock.patch.object(lb, '_unique_quote', return_value=True).start()

    LINES = ['שבעת ימים מצות תאכלו (למעלה יב טו) ופירש כי תאכלו מצת עד יום האחד ועשרים (שם שם יח),',
             'ועיין עוד (שם שם יט) וכתוב']

    def citations(self, third, second_refs=('Exodus 21:18',)):
        first, second = self.LINES
        return {first: [citation(first, 'למעלה יב טו', [('NAMED', 'למעלה'), ('NUMBERED', 'יב'), ('NUMBERED', 'טו')],
                                 failed=True),
                        citation(first, 'שם שם יח', [('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'יח')],
                                 refs=[factory(r) for r in second_refs])],
                second: [citation(second, 'שם שם יט', [('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'יט')],
                                  refs=[factory(third)])]}

    def run_lines(self, third, *, split, second_refs=('Exodus 21:18',)):
        by_line = self.citations(third, second_refs)
        linker = NS(bulk_link=lambda texts, **_k: [NS(resolved_refs=by_line[text]) for text in texts])
        book = lb.BookKey('Sefaria', 'אבן עזרא על שמות')
        lines = [(1176 + at, text, 'Ibn Ezra on Exodus 16:25:1') for at, text in enumerate(self.LINES)]
        context = lb.IbidContext()
        context.resolve = lambda _linker, invoke: invoke()
        found = []
        for batch in ([lines[:1], lines[1:]] if split else [lines]):
            records, _ = lb.process_batch(linker, book, batch, lambda _m: None, context_ref_factory=factory,
                                          ibid_context=context)
            found += [(dict((li, text) for li, text, _c in lines)[r.line_index][r.start:r.end], r.target_ref)
                      for r in records]
        return found

    def test_the_third_ibid_keeps_the_corrected_chapter(self):
        for split in (False, True):
            with self.subTest(split=split):
                # Read in the chapter that was corrected for the "שם" before it, it moves with it.
                for third in ('Exodus 21:19', 'Exodus 12:19'):
                    self.assertEqual(self.run_lines(third, split=split),
                                     [('למעלה יב טו', 'Exodus 12:15'), ('שם שם יח', 'Exodus 12:18'),
                                      ('שם שם יט', 'Exodus 12:19')])

    def test_the_chain_survives_a_second_ibid_chosen_between_candidates(self):
        """Fifth review: Sefaria offers 12:18 and 21:18, the preceding citation picks 12:18,
        and the third "שם" must still not reach back to Exodus 21."""
        both = ('Exodus 12:18', 'Exodus 21:18')
        for split in (False, True):
            with self.subTest(split=split):
                self.assertEqual(self.run_lines('Exodus 21:19', split=split, second_refs=both),
                                 [('למעלה יב טו', 'Exodus 12:15'), ('שם שם יח', 'Exodus 12:18')])
                self.assertEqual(self.run_lines('Exodus 12:19', split=split, second_refs=both),
                                 [('למעלה יב טו', 'Exodus 12:15'), ('שם שם יח', 'Exodus 12:18'),
                                  ('שם שם יט', 'Exodus 12:19')])


def _units_from_verses(title):
    """_commentary_units over this module's commentary texts, among forty verses of common words."""
    common = {lb._evidence_form(lb._skeleton_word(word))
              for word in ('ולא', 'כמו', 'הטעם', 'טעם', 'לשון', 'כתיב', 'אבל', 'הוא', 'וזה', 'השם', 'אמר', 'כאשר',
                           'ועוד', 'אחר', 'שנים')}
    units = {(900, n): frozenset(common) for n in range(1, 41)}
    for key, text in VERSES.items():
        if key.startswith(title + ' '):
            chapter, verse = map(int, key[len(title) + 1:].split(':')[:2])
            words = {lb._evidence_form(lb._skeleton_word(word))
                     for word in lb.hebrew_quote_words(lb._commentary_body(text))}
            units[(chapter, verse)] = units.get((chapter, verse), frozenset()) | words
    return units


FIFTH_REVIEW_VERSES = {
    'I Samuel 9:20': 'ולאתנות האבדות לך היום שלשת הימים אל תשם את לבך להם כי נמצאו ולמי כל חמדת ישראל הלוא לך '
                     'ולכל בית אביך',
    'I Samuel 3:20': 'וידע כל ישראל מדן ועד באר שבע כי נאמן שמואל לנביא ליהוה',
    'Numbers 22:25': 'ותרא האתון את מלאך יהוה ותלחץ אל הקיר ותלחץ את רגל בלעם אל הקיר ויסף להכתה',
    'Numbers 1:1': 'וידבר יהוה אל משה במדבר סיני באהל מועד באחד לחדש השני בשנה השנית לצאתם מארץ מצרים '
                   'לאמר',
    'Genesis 6:12': 'וירא אלהים את הארץ והנה נשחתה כי השחית כל בשר את דרכו על הארץ',
    'Genesis 5:32': 'ויהי נח בן חמש מאות שנה ויולד נח את שם את חם ואת יפת',
    'Genesis 42:2': 'ויאמר הנה שמעתי כי יש שבר במצרים רדו שמה ושברו לנו משם ונחיה ולא נמות',
    'Exodus 33:20': 'ויאמר לא תוכל לראת את פני כי לא יראני האדם וחי',
    'Deuteronomy 5:26': 'מי יתן והיה לבבם זה להם ליראה אתי ולשמר את כל מצותי כל הימים למען ייטב להם ולבניהם '
                        'לעלם',
    'Rashi on Genesis 6:12': 'כי השחית כל בשר אפלו בהמה חיה ועוף נזקקין לשאינן מינן',
    'Rashi on Genesis 5:32': 'את שם את חם ואת יפת והלא יפת הגדול הוא',
    'Rashi on Genesis 42:2': 'רדו שמה ולא אמר לכו רמז למאתים ועשר שנים',
    'Ibn Ezra on Exodus 33:20': 'ופי\' וחי. כמו ויחיה, כי מיד ימות, כי מנוח אמר בעבור שיראה המלאך מות נמות כי '
                                'אלהים ראינו, ואף כי השם הנכבד',
    'Ibn Ezra on Deuteronomy 5:26': 'מי יתן. אין הכתוב או\' מי יתן לי רק מי יתן להם וזה טעם ויחזק ה\' את לב פרעה '
                                    'ובמקום אחר ויכבד לבו הוא ועבדיו על כן אומר ידעתי ה\' כי לא לאדם דרכו',
    'Ibn Ezra on Deuteronomy 11:30:3': 'בארץ הכנעני היושב בערבה כי יש כנעני יושב בהר',
    'Ibn Ezra on Deuteronomy 11:30:6': 'אלוני מורה הוא הנזכר בימי אברהם והברכה והקללה עוד יפרשם',
}


class FifthReviewTest(Fixtures, unittest.TestCase):
    """The fifth review: a split verse, counted words, and citations handed to a commentary."""

    records = ThirdReviewTest.records

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, {**REVIEW_VERSES, **SECOND_REVIEW_VERSES, **THIRD_REVIEW_VERSES,
                                 **FIFTH_REVIEW_VERSES}).start()
        mock.patch.dict(COMMENTARIES, {**THIRD_REVIEW_COMMENTARIES,
                                       'Rashi on Genesis': _commentary('Rashi on Genesis', 'Genesis')}).start()
        mock.patch.object(lb, '_collective_he_names', lambda title: frozenset(
            {'Rashi on Genesis': {'רש"י'}, 'Ibn Ezra on Deuteronomy': {'אבן עזרא'}}.get(title, ()))).start()
        mock.patch.object(lb, '_sibling_commentaries', lambda _authors, _collective, book: (
            ('Ibn Ezra on Deuteronomy',) if book == 'Deuteronomy' else ())).start()
        mock.patch.object(lb, '_commentary_units', _units_from_verses).start()

    def relative(self, text, anchor, context):
        name, *numbers = anchor.split()
        rr = citation(text, anchor, [('RELATIVE', name)] + [('NUMBERED', n) for n in numbers], failed=True)
        found = lb.tanakh_relative_ref(rr, text, *rr.raw_entity.span.range, factory(context), factory)
        return None if found is None else (found[0].normal(), found[2].normal())

    def test_rashi_named_by_the_supercommentary_on_rashi(self):
        context = 'Siftei Chakhamim, Genesis 7:22:2'
        text = ('ולא דגים שבים. ושמא לזה כיוון רש"י באמרו (לעיל ו יב) כי השחית כל בשר אפי\' בהמה וחיה ואלו '
                'דגים לא קתני')
        self.assertEqual(self.relative(text, 'לעיל ו יב', context), ('Rashi on Genesis 6:12', 'Genesis 6:12'))
        # Another writer named: his words cannot be located.
        self.assertIsNone(self.relative(text.replace('רש"י', 'הרמב"ן'), 'לעיל ו יב', context))
        # The verse's words a little differently spelled after "גבי" do not hide "שכתב רש"י".
        text = ('כמו שמונה את שם ראשון משום חשיבתו כמו שכתב רש"י גבי ויולד את שם ואת חם ואת יפת (לעיל ה לב) '
                'דהא חם הוא הפחות שבכלם')
        self.assertEqual(self.relative(text, 'לעיל ה לב', 'Siftei Chakhamim, Genesis 9:24:1'),
                         ('Rashi on Genesis 5:32', 'Genesis 5:32'))
        # The bare "as he explained" of a supercommentary on Rashi is Rashi's only with his words
        # (sixth review): Rashi on 42:2 reads "ולא אמר לכו" as a hint at 210 years, not "ירידה".
        text = ('ולא כתיב לשון הליכה כדפריש\' על רדו שמה (לעיל מב ב) עיי"ש ואף על גב דדברה תורה')
        self.assertIsNone(self.relative(text, 'לעיל מב ב', 'Siftei Chakhamim, Genesis 43:20:1'))
        text = 'איך הורשה לדבר עם אחיו בלה"ק כדפירש"י גבי פי המדבר אליכם (לעיל מה יב). י"ל שהתנה'
        with mock.patch.dict(VERSES, {'Rashi on Genesis 45:12': 'כי פי בלשון הקדש'}):
            self.assertEqual(self.relative(text, 'לעיל מה יב', 'Siftei Chakhamim, Genesis 47:5:1'),
                             ('Rashi on Genesis 45:12', 'Genesis 45:12'))

    def test_only_the_explained_commentary_is_named(self):
        # Mechokekei Yehudah explains Ibn Ezra: "פירש"י" is Rashi's, and a bare "כתב"/"יאמר"
        # beside the address does not show where Ibn Ezra's words are (lines 5330, 10920, 18698).
        book = lb.BookKey('Sefaria', 'מחוקקי יהודה יהל אור')
        context = 'Mechokekei Yehudah; Yahel Ohr, Genesis 22:13:1'
        for text in ('וכן פירש"י ז"ל (דבר\' יא ל) "כל מקום שנאמר אחרי מופלג הוא", ואם',
                     'וכן כתב (דבר\' יא ל) עה"פ "שמע ישראל", וכן',
                     'וכן יאמר (דבר\' יא ל) "אל תשית לב אל המלות כי הם כגופות"'):
            with self.subTest(text=text):
                rr = citation(text, "דבר' יא ל", [('NAMED', "דבר'"), ('NUMBERED', 'יא'), ('NUMBERED', 'ל')],
                              refs=[factory('Genesis 11:30'), factory('Deuteronomy 11:30')])
                with mock.patch.dict(VERSES, {'Ibn Ezra on Deuteronomy 11:30': 'פירוש'}):
                    self.assertEqual(self.records(book, [(5330, text, context)], [(text, [rr])]), [])

    def test_the_writers_promise_of_an_explanation(self):
        context = 'Ibn Ezra on Exodus 24:11:2'
        text = 'כי ראו השם הנכבד ולא מתו, כאשר אפרש בפסוק כי לא יראני האדם וחי (למטה לג כ):'
        self.assertEqual(self.relative(text, 'למטה לג כ', context), ('Ibn Ezra on Exodus 33:20', 'Exodus 33:20'))
        # A promise is at the verse: without his commentary there, the verse stays.
        lb._TARGET_TEXT_CACHE.clear()
        with mock.patch.dict(VERSES, {'Ibn Ezra on Exodus 33:20': ''}):
            del VERSES['Ibn Ezra on Exodus 33:20']
            self.assertEqual(self.relative(text, 'למטה לג כ', context), ('Exodus 33:20', 'Exodus 33:20'))
        # In another book, his commentary on that book.
        text = ('וזה אפרש בפ\' כי תשא ובפסוק מי יתן והיה לבבם זה (דבר\' ה כו), והנה טעם אקשה את לבו')
        rr = citation(text, "דבר' ה כו", [('NAMED', "דבר'"), ('NUMBERED', 'ה'), ('NUMBERED', 'כו')],
                      refs=[factory('Genesis 5:26'), factory('Deuteronomy 5:26')])
        self.assertEqual(self.records(lb.BookKey('Sefaria', 'אבן עזרא על שמות'), [(424, text, 'Ibn Ezra on Exodus 7:3:1')],
                                      [(text, [rr])]),
                         [(424, "דבר' ה כו", 'Ibn Ezra on Deuteronomy 5:26')])

    def test_see_there_opens_another_reference(self):
        # Mechokekei Yehudah 3832: "ועיין שם" sends to Ibn Ezra; the citation is the verse's.
        text = ('והוא כנעני (דבר\' יא ל) ועיין שם בפי\' הח\' ז"ל שכתב על "אלוני מורה" הוא הנזכר בימי אברהם", '
                'ואין מורא ממרא')
        rr = citation(text, "דבר' יא ל", [('NAMED', "דבר'"), ('NUMBERED', 'יא'), ('NUMBERED', 'ל')],
                      refs=[factory('Genesis 11:30'), factory('Deuteronomy 11:30')])
        book = lb.BookKey('Sefaria', 'מחוקקי יהודה יהל אור')
        context = 'Mechokekei Yehudah; Yahel Ohr, Genesis 12:25:1'
        self.assertEqual(self.records(book, [(3832, text, context)], [(text, [rr])]),
                         [(3832, "דבר' יא ל", 'Deuteronomy 11:30')])
        # Without "ועיין שם" the same words are Ibn Ezra's, beside the citation.
        text = text.replace('ועיין שם בפי\' הח\' ז"ל שכתב על', 'שכתב על')
        rr = citation(text, "דבר' יא ל", [('NAMED', "דבר'"), ('NUMBERED', 'יא'), ('NUMBERED', 'ל')],
                      refs=[factory('Genesis 11:30'), factory('Deuteronomy 11:30')])
        self.assertEqual(self.records(book, [(3832, text, context)], [(text, [rr])]),
                         [(3832, "דבר' יא ל", 'Ibn Ezra on Deuteronomy 11:30:6')])

    @staticmethod
    def chapter(text, name, chapter, title='I Samuel', other='I Kings'):
        """The first half of Sefaria's non-continuous split: the name and the chapter only."""
        number = lb._numeral(chapter)
        return citation(text, f'{name} {chapter}', [('NAMED', name), ('NUMBERED', chapter)],
                        refs=[factory(f'{title} {number}'), factory(f'{other} {number}')])

    def pick(self, text, name, chapter, **kwargs):
        found = lb.exact_alias_ref(self.chapter(text, name, chapter, **kwargs), text)
        return None if found is None else found.normal()

    def test_the_printed_verse_completes_the_chapter(self):
        # Reshit Chochmah 4156 and 4838, Mechokekei Yehudah Yahel Ohr 6988.
        self.assertEqual(self.pick('כשאמר לו שמואל (שמ"א ט, כ) ולמי כל חמדת ישראל הלא לך, הקטין עצמו',
                                   'שמ"א', 'ט'), 'I Samuel 9:20')
        self.assertEqual(self.pick("וידע כל ישראל כי נאמן שמואל וגו' (שמ\"א ג, כ). אוריהו", 'שמ"א', 'ג'),
                         'I Samuel 3:20')
        self.assertEqual(self.pick('ע"מ "כשמעכם את הקול" (דבר\' ה, כ) ובא כן', "דבר'", 'ה',
                                   title='Deuteronomy', other='Genesis'), 'Deuteronomy 5:20')

    def test_an_unreadable_or_missing_verse_drops_the_chapter(self):
        self.assertIsNone(self.pick('ולמי כל חמדת ישראל (שמ"א ט, כ-כא) הלא לך', 'שמ"א', 'ט'))
        self.assertIsNone(self.pick('ולמי כל חמדת ישראל (שמ"א ט, ע) הלא לך', 'שמ"א', 'ט'))  # no 9:70
        # A chapter cited alone stays a chapter.
        self.assertEqual(self.pick('ראה כל הענין (שמ"א ט) ושם', 'שמ"א', 'ט'), 'I Samuel 9')

    def test_a_quoted_word_twice_in_its_one_verse_still_pinpoints_it(self):
        # "ותלחץ" occurs twice in Tanakh, both in Numbers 22:25.
        def numbers(text, chapter, verse):
            rr = citation(text, f"במד' {chapter} {verse}", [('NAMED', "במד'"), ('NUMBERED', chapter), ('NUMBERED', verse)],
                          refs=[factory(f'Numbers {lb._numeral(chapter)}:{lb._numeral(verse)}'),
                                _other('Middot', [lb._numeral(chapter), lb._numeral(verse)], 'Mishnah')])
            found = lb.exact_alias_ref(rr, text)
            return None if found is None else found.normal()

        self.assertIsNone(numbers('וכן "ותלחץ" (במד\' א א) והנה', 'א', 'א'))
        self.assertEqual(numbers('וכן "ותלחץ" (במד\' כב כה) והנה', 'כב', 'כה'), 'Numbers 22:25')

    def test_runs_that_share_a_space_are_each_counted(self):
        index = lb._skeleton_index_from({'Numbers': [('Numbers 1:1', 'אלף למטה אלף למטה'),
                                                     ('Numbers 1:2', 'ויהי אלף למטה ואלף למטה אלף למטה')]})
        self.assertEqual(index.occurrences(' אלף למטה ', 3), 4)
        self.assertEqual(index.occurrences(' אלף למטה ', 10), 4)
        self.assertEqual(index.occurrences(' ואלף למטה ', 3), 1)

    def test_the_link_covers_the_whole_printed_address(self):
        text = 'כשאמר לו שמואל (שמ"א ט, כ) ולמי כל חמדת ישראל הלא לך, הקטין עצמו'
        rr = self.chapter(text, 'שמ"א', 'ט')
        linker = NS(bulk_link=lambda texts, **_k: [NS(resolved_refs=[rr]) for _t in texts])
        records, _ = lb.process_batch(linker, lb.BookKey('Sefaria', 'ראשית חכמה'), [(4156, text, 'Reshit Chokhmah')],
                                      lambda _m: None, context_ref_factory=factory)
        self.assertEqual([(text[r.start:r.end], r.target_ref) for r in records], [('שמ"א ט, כ', 'I Samuel 9:20')])


# Verses and commentary of the sixth review's cases, as Sefaria prints them (shortened).
SIXTH_REVIEW_VERSES = {
    'Exodus 33:16': 'ובמה יודע אפוא כי מצאתי חן בעיניך אני ועמך הלוא בלכתך עמנו ונפלינו אני ועמך מכל העם '
                    'אשר על פני האדמה',
    'Ibn Ezra on Exodus 33:16': 'ונפלינו. מגזרת והפלה ה\' (לעיל ט ד) מבעלי הה"א',
    'Exodus 5:3': 'ויאמרו אלהי העברים נקרא עלינו נלכה נא דרך שלשת ימים במדבר ונזבחה ליהוה אלהינו פן יפגענו '
                  'בדבר או בחרב',
    'Ibn Ezra on Exodus 5:3': 'ויאמרו. מלת נקרא כמו נקרא נקריתי בהר הגלבוע (ש"ב א ו) והוא כטעם פגיעה, והנה פירש '
                              'לו למה הם חייבים לחוג פן יבא דבר או חרב',
    'Genesis 10:21': 'ולשם ילד גם הוא אבי כל בני עבר אחי יפת הגדול',
    'Rashi on Genesis 10:21': 'אחי יפת הגדול. איני יודע אם יפת הגדול אם שם, כשהוא אומר שם בן מאת שנה וגו\' '
                              'שנתים אחר המבול, הוי אומר יפת הגדול',
    'Deuteronomy 33:2': 'ויאמר יהוה מסיני בא וזרח משעיר למו הופיע מהר פארן ואתה מרבבת קדש מימינו אשדת למו',
    'Ibn Ezra on Deuteronomy 33:2': 'מסיני בא. ויאמר הגאון ז"ל כי הר סיני ושעיר ופארן קרובים',
    'Deuteronomy 13:3': 'ובא האות והמופת אשר דבר אליך לאמר נלכה אחרי אלהים אחרים אשר לא ידעתם ונעבדם',
    'I Samuel 9:21': 'ויען שאול ויאמר הלוא בן ימיני אנכי מקטני שבטי ישראל ומשפחתי הצערה מכל משפחות שבטי בנימן '
                     'ולמה דברת אלי כדבר הזה',
    'I Kings 9:15': 'וזה דבר המס אשר העלה המלך שלמה לבנות את בית יהוה ואת ביתו',
    'I Kings 9:20': 'כל העם הנותר מן האמרי החתי הפרזי החוי והיבוסי אשר לא מבני ישראל המה',
    'I Kings 9:21': 'בניהם אשר נתרו אחריהם בארץ אשר לא יכלו בני ישראל להחרימם',
    'I Samuel 2:27': 'ויבא איש אלהים אל עלי ויאמר אליו כה אמר יהוה הנגלה נגליתי אל בית אביך בהיותם במצרים '
                     'לבית פרעה',
    'Deuteronomy 1:1': 'אלה הדברים אשר דבר משה אל כל ישראל בעבר הירדן במדבר בערבה מול סוף בין פארן ובין תפל '
                       'ולבן וחצרת ודי זהב',
}


class SixthReviewTest(Fixtures, unittest.TestCase):
    """The sixth review: a commentary target needs its words, and a split verse is one citation."""

    records = ThirdReviewTest.records
    relative = FifthReviewTest.relative
    chapter = staticmethod(FifthReviewTest.chapter)

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, {**REVIEW_VERSES, **SECOND_REVIEW_VERSES, **THIRD_REVIEW_VERSES,
                                 **FIFTH_REVIEW_VERSES, **SIXTH_REVIEW_VERSES}).start()
        gur_aryeh = COMMENTARIES['Gur Aryeh on Bereishit']
        mock.patch.dict(COMMENTARIES, {
            **THIRD_REVIEW_COMMENTARIES, 'Rashi on Genesis': _commentary('Rashi on Genesis', 'Genesis'),
            'Gur Aryeh on Bereishit': (NS(**{**vars(gur_aryeh[0]), 'collective_title': 'Gur Aryeh'}), gur_aryeh[1]),
        }).start()
        mock.patch.object(lb, '_collective_he_names', lambda title: frozenset(
            {'Rashi on Genesis': {'רש"י'}, 'Ibn Ezra on Deuteronomy': {'אבן עזרא'}}.get(title, ()))).start()
        mock.patch.object(lb, '_sibling_commentaries', lambda _authors, collective, book: (
            ('Ibn Ezra on Deuteronomy',) if book == 'Deuteronomy'
            else ('Rashi on Genesis',) if (collective, book) == ('Rashi', 'Genesis') else ())).start()
        mock.patch.object(lb, '_commentary_units', _units_from_verses).start()
        # "בפסוק" asks whether a Bavli chapter is named; none is here.
        mock.patch.object(lb, '_bavli_chapter_books', return_value=()).start()

    def test_a_promise_is_shown_where_it_is_kept(self):
        # Ibn Ezra on Exodus 23:26 (1733), on the stars: his note on 33:16 is grammar.
        text = ('ואין זה הפך חכמת המזלות, כי דבר המזל תלוי בדברים רבים כאשר אפרש בפ\' ונפלינו אני ועמך '
                '(למטה לג טז) על כן כתוב, הנני יוסיף על ימיך')
        self.assertEqual(self.relative(text, 'למטה לג טז', 'Ibn Ezra on Exodus 23:26:2'),
                         ('Exodus 33:16', 'Exodus 33:16'))
        # Ibn Ezra on Exodus 3:18 (201): the promise says what it explains, and 5:3 explains it.
        text = 'נקרה עלינו. בה"א גם באל"ף הטעם אחד, כמו נקרא נקריתי (ש"ב א ו) ועוד אפרש טעמו כי הוא "פן יפגענו" (למטה ה ג):'
        self.assertEqual(self.relative(text, 'למטה ה ג', 'Ibn Ezra on Exodus 3:18:2'),
                         ('Ibn Ezra on Exodus 5:3', 'Exodus 5:3'))
        with mock.patch.dict(VERSES, {'Ibn Ezra on Exodus 5:3': 'ויאמרו. אלהי העברים מבעלי הה"א'}):
            self.assertEqual(self.relative(text, 'למטה ה ג', 'Ibn Ezra on Exodus 3:18:2'), ('Exodus 5:3', 'Exodus 5:3'))

    def test_a_bare_verb_is_the_commentarys_only_with_its_words(self):
        # Gur Aryeh 5:32 (283): Sefaria lists only Genesis, but it explains Rashi, whose proof is on 10:21.
        text = '<b>והלא יפת הוא הגדול.</b> כמו שהוכיח לקמן בפרשת נח גבי "אחי יפת הגדול" (להלן י כא):'
        self.assertEqual(self.relative(text, 'להלן י כא', 'Gur Aryeh on Bereishit 5:32:2'),
                         ('Rashi on Genesis 10:21', 'Genesis 10:21'))
        # The heading names what the line explains; a sentence before it that is not the heading does not.
        plain = 'והלא יפת הוא הגדול. כמו שהוכיח לקמן בפרשת נח גבי "אחי יפת הגדול" (להלן י כא):'
        self.assertIsNone(self.relative(plain, 'להלן י כא', 'Gur Aryeh on Bereishit 5:32:2'))
        # His words, not the verse he heads them with: "אחי יפת הגדול." proves nothing.
        for other in ('אבי כל בני עבר. הנהר היה שם', 'אחי יפת הגדול. ולא אחי חם', '<b>אחי יפת הגדול</b> ולא אחי חם'):
            with self.subTest(other=other), mock.patch.dict(VERSES, {'Rashi on Genesis 10:21': other}):
                self.assertIsNone(self.relative(text, 'להלן י כא', 'Gur Aryeh on Bereishit 5:32:2'))

    def test_he_proved_only_where_the_proof_is_placed_at_the_verse(self):
        # "הוכיח" is also "rebuked": Reshit Chochmah cites the verse (and quotes it after).
        pick = FifthReviewTest.pick.__get__(self)
        self.assertEqual(pick('וזה נלמד ממה שהוכיח הקב"ה לעלי על בניו (שמ"א ב, כז) הנגלה נגלתי אל בית אביך',
                              'שמ"א', 'ב'), 'I Samuel 2:27')
        self.assertEqual(pick('כמו שהוכיח משה את ישראל (דבר\' א, א) ולא אמר', "דבר'", 'א',
                              title='Deuteronomy', other='Genesis'), 'Deuteronomy 1:1')

    def test_a_title_hands_the_citation_to_the_explained_commentary(self):
        # Mechokekei Yehudah 6896: "הח'" is Ibn Ezra, and his words on 33:2 bring the Gaon's.
        book = lb.BookKey('Sefaria', 'מחוקקי יהודה יהל אור')
        context = 'Mechokekei Yehudah; Yahel Ohr, Genesis 32:6:1'
        text = 'וכן הזכיר הח\' ז"ל דברי הגאון (דבר\' לג ב):'
        rr = citation(text, "דבר' לג ב", [('NAMED', "דבר'"), ('NUMBERED', 'לג'), ('NUMBERED', 'ב')],
                      refs=[factory('Genesis 33:2'), factory('Deuteronomy 33:2')])
        self.assertEqual(self.records(book, [(6896, text, context)], [(text, [rr])]),
                         [(6896, "דבר' לג ב", 'Ibn Ezra on Deuteronomy 33:2')])
        with mock.patch.dict(VERSES, {'Ibn Ezra on Deuteronomy 33:2': 'מסיני בא. כמו בסיני'}):
            self.assertEqual(self.records(book, [(6896, text, context)], [(text, [rr])]), [])

    def test_a_promise_is_never_a_note_of_another_book(self):
        # Mechokekei Yehudah's Genesis numbers chapter and note; its index lists Deuteronomy too.
        book = lb.BookKey('Sefaria', 'מחוקקי יהודה יהל אור')
        text = 'כאשר אפרש בפסוק ובא האות והמופת (דבר\' יג ג)'
        rr = citation(text, "דבר' יג ג", [('NAMED', "דבר'"), ('NUMBERED', 'יג'), ('NUMBERED', 'ג')],
                      refs=[factory('Genesis 13:3'), factory('Deuteronomy 13:3')])
        context = 'Mechokekei Yehudah; Yahel Ohr, Genesis 22:13:1'
        self.assertEqual(self.records(book, [(7, text, context)], [(text, [rr])]),
                         [(7, "דבר' יג ג", 'Deuteronomy 13:3')])
        # Even where its chapter 13, note 3 has text, it is no verse's own commentary.
        with mock.patch.object(lb, 'target_has_text', return_value=True):
            self.assertIsNone(lb._own_commentary_on(factory(context), factory('Deuteronomy 13:3'), factory))
            self.assertIsNone(lb._own_commentary_on(factory(context), factory('Genesis 13:3'), factory))
            self.assertEqual(lb._own_commentary_on(factory('Ibn Ezra on Exodus 3:18:2'), factory('Exodus 5:3'),
                                                   factory).normal(), 'Ibn Ezra on Exodus 5:3')
        # "As I explained" there cannot be located: no link, not its note 13:3.
        text = 'וכבר פירשתי (דבר\' יג ג)'
        rr = citation(text, "דבר' יג ג", [('NAMED', "דבר'"), ('NUMBERED', 'יג'), ('NUMBERED', 'ג')],
                      refs=[factory('Genesis 13:3'), factory('Deuteronomy 13:3')])
        self.assertEqual(self.records(book, [(7, text, context)], [(text, [rr])]), [])

    def test_the_verse_after_lekaman_is_anchored_with_its_chapter(self):
        import sys
        text = 'כמבואר לקמן (שמ"א ט, כ) ולמי כל חמדת ישראל הלא לך'
        rr = citation(text, 'לקמן (שמ"א ט', [('RELATIVE', 'לקמן'), ('NAMED', 'שמ"א'), ('NUMBERED', 'ט')], failed=True)
        refs = [factory('I Samuel 9'), factory('I Kings 9')]

        def resolve_raw_ref(_context, raw):
            return NS(is_ambiguous=True, ref=None, context_type=None, raw_entity=raw,
                      resolved_raw_refs=[NS(ref=r, context_type=None) for r in refs])
        linker = NS(_ref_resolver=NS(resolve_raw_ref=resolve_raw_ref))
        ref_part = types.ModuleType('sefaria.model.linker.ref_part')
        ref_part.RawRef = lambda span, lang, parts: NS(span=span, lang=lang, raw_ref_parts=parts)
        with mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': ref_part}), \
                mock.patch.object(lb, '_book_chapters', return_value=()):
            found = lb.parenthesized_address(linker, rr, text, None)
        self.assertEqual((found[0].normal(), text[slice(*found[1])]), ('I Samuel 9:20', 'שמ"א ט, כ'))

    def test_the_split_off_verse_does_not_break_the_ibid_chain(self):
        # Sefaria fails the lone "כ" it split off, and the "(שם שם כא)" after it, as the live
        # resolver does: the "כ" is part of the anchored address, and the "שם" continues 9:20.
        text = 'כשאמר לו שמואל (שמ"א ט, כ) ולמי כל חמדת ישראל, והשיב (שם שם כא) ולמה דברת אלי כדבר הזה'
        lone = citation(text, 'כ)', [('NUMBERED', 'כ')], failed=True)
        lone.raw_entity.span = Span(text, lone.raw_entity.span.range[0], lone.raw_entity.span.range[0] + 1)
        ibid = citation(text, 'שם שם כא', [('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'כא')], failed=True)
        linker = NS(bulk_link=lambda texts, **_k: [NS(resolved_refs=[self.chapter(text, 'שמ"א', 'ט'), lone, ibid])
                                                   for _t in texts])
        context = lb.IbidContext()
        context.resolve = lambda _linker, invoke: invoke()
        # The live resolver reads the failed "שם" from its antecedent (contextual_ibid_ref).
        def from_antecedent(_linker, _rr, _content, _start, _end, antecedent, ref_factory, gap=None):
            return ref_factory('I Samuel 9:21') if antecedent and antecedent.normal() == 'I Samuel 9:20' else None
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=()), \
                mock.patch.object(lb, 'contextual_ibid_ref', from_antecedent):
            records, _ = lb.process_batch(linker, lb.BookKey('Sefaria', 'ראשית חכמה'),
                                          [(4156, text, 'Reshit Chokhmah')], lambda _m: None,
                                          context_ref_factory=factory, ibid_context=context)
        self.assertEqual([(text[r.start:r.end], r.target_ref) for r in records],
                         [('שמ"א ט, כ', 'I Samuel 9:20'), ('שם שם כא', 'I Samuel 9:21')])

    def test_a_rival_reads_the_printed_verse_within_its_sentence(self):
        pick = FifthReviewTest.pick.__get__(self)
        # "וזה דבר" opens I Kings 9:15; the citation is 9:20, and its sentence has ended.
        self.assertEqual(pick('ועיין עוד (שמ"א ט, כ). וזה דבר אחר שצריך ביאור.', 'שמ"א', 'ט'), 'I Samuel 9:20')
        self.assertEqual(pick('ועיין עוד (שמ"א ט, כ) וזה דבר אחר שצריך ביאור.', 'שמ"א', 'ט'), 'I Samuel 9:20')
        # I Kings 9:20 itself quoted in the sentence is still the other reading; in the next, it is
        # not ("כל העם" opens 9:20, but the sentence has ended). A whole verse quoted there is
        # still another verse's evidence (_quote_contradicts), and the citation is dropped.
        self.assertIsNone(pick('ועיין עוד (שמ"א ט, כ) כל העם הנותר מן האמרי החתי', 'שמ"א', 'ט'))
        self.assertIsNone(pick('ועיין עוד (שמ"א ט, כ) כל העם ידעו זאת', 'שמ"א', 'ט'))
        self.assertEqual(pick('ועיין עוד (שמ"א ט, כ). כל העם ידעו זאת', 'שמ"א', 'ט'), 'I Samuel 9:20')

    def test_evidence_is_ranked_against_the_whole_commentary(self):
        commentary = factory('Ibn Ezra on Exodus 5:3')
        text = 'כמו נקרא נקריתי (ש"ב א ו) ועוד אפרש טעמו (למטה ה ג):'
        context = (text, text.index('(למטה'), len(text) - 1, factory('Exodus 5:3'))
        source = factory('Ibn Ezra on Exodus 3:18:2')
        self.assertTrue(lb._explains(commentary, source, context))
        # The same words in two of forty other verses' commentary outrank it: no evidence.
        crowded = dict(_units_from_verses('Ibn Ezra on Exodus'))
        crowded.update({(900, 1): crowded[(5, 3)], (900, 2): crowded[(5, 3)] | {'נקרא'}, (900, 3): crowded[(5, 3)]})
        with mock.patch.object(lb, '_commentary_units', lambda _title: crowded):
            self.assertFalse(lb._explains(commentary, source, context))
        self.assertFalse(lb._explains(commentary, source, None))
        # A verse two away holding them three times over is where they are (another numbering).
        near = dict(_units_from_verses('Ibn Ezra on Exodus'))
        near[(5, 5)] = near[(5, 3)] | {lb._skeleton_word(w) for w in ('נקרא', 'נקריתי', 'ועוד', 'אפרש', 'טעמו')}
        near[(5, 3)] = frozenset({lb._skeleton_word('נקריתי')})
        with mock.patch.object(lb, '_commentary_units', lambda _title: near):
            self.assertFalse(lb._explains(commentary, source, context))
            del near[(5, 5)]
            self.assertTrue(lb._explains(commentary, source, context))


SEVENTH_REVIEW_VERSES = {
    'II Samuel 23:5': 'כי לא כן ביתי עם אל כי ברית עולם שם לי ערוכה בכל ושמרה כי כל ישעי וכל חפץ כי לא יצמיח',
    'Genesis 3:17': 'ולאדם אמר כי שמעת לקול אשתך ותאכל מן העץ אשר צויתיך לאמר לא תאכל ממנו ארורה האדמה בעבורך '
                    'בעצבון תאכלנה כל ימי חייך',
    'Rashi on Genesis 3:17': 'ארורה האדמה בעבורך. תעלה לך דברים ארורים, כגון זבובים ופרעושים ונמלים, משל ליוצא '
                             'לתרבות רעה והבריות מקללות שדים שינק מהם',
    'Exodus 19:24': 'ויאמר אליו יהוה לך רד ועלית אתה ואהרן עמך והכהנים והעם אל יהרסו לעלת אל יהוה פן יפרץ בם',
    'Rashi on Exodus 19:24': 'ועלית אתה ואהרן עמך והכהנים. אמור מעתה אתה מחיצה לעצמך ואהרן מחיצה לעצמו '
                             'והכהנים מחיצה לעצמם',
    'Genesis 6:9': 'אלה תולדת נח נח איש צדיק תמים היה בדרתיו את האלהים התהלך נח',
    'Ibn Ezra on Genesis 6:9': 'איש צדיק תמים. במעשיו ובלבו, ותמים תאר השם מגזרת תמם',
    'Exodus 3:13': 'ויאמר משה אל האלהים הנה אנכי בא אל בני ישראל ואמרתי להם אלהי אבותיכם שלחני אליכם ואמרו לי מה '
                   'שמו מה אמר אלהם',
    'Ibn Ezra HaKatzar on Exodus 3:13': 'ואמרו לי מה שמו. השם מקרה הוא, כי יקרא שם על שם המאורע כמו משה כי מן '
                                        'המים משיתהו',
    'Exodus 35:3': 'לא תבערו אש בכל משבתיכם ביום השבת',
    'Ibn Ezra HaKatzar on Exodus 35:3': 'לא תבערו אש. שניהם נקראו יום, והערב קודם הבקר, והלילה הולך אחר היום',
}

# The real loaders, before any test replaces them.
COMMENTARY_UNITS = lb._commentary_units.__wrapped__
TARGUM_TITLES = lb._targum_titles.__wrapped__
VERSE_NUMBERING = lb._verse_numbering.__wrapped__
VERSE_NUMBERING_FITS = lb._verse_numbering_fits

# Sefaria lists no base text for the short commentary and numbers its levels as Integer.
HAKATZAR = (NS(title='Ibn Ezra HaKatzar on Exodus', dependence='Commentary', base_text_titles=None,
               categories=['Tanakh', 'Rishonim on Tanakh', 'Ibn Ezra', 'Torah'],
               nodes=NS(sectionNames=['Chapter', 'Verse', 'Paragraph'])),
            _node(['Integer', 'Integer', 'Integer'], full_title='Ibn Ezra HaKatzar on Exodus',
                  section_names=['Chapter', 'Verse', 'Paragraph']))


class SeventhReviewTest(Fixtures, unittest.TestCase):
    """The seventh review: the words a citation owns, and commentaries the evidence could not read."""

    records = ThirdReviewTest.records
    relative = FifthReviewTest.relative
    chapter = staticmethod(FifthReviewTest.chapter)

    def setUp(self):
        super().setUp()
        mock.patch.dict(VERSES, {**REVIEW_VERSES, **SECOND_REVIEW_VERSES, **THIRD_REVIEW_VERSES,
                                 **FIFTH_REVIEW_VERSES, **SIXTH_REVIEW_VERSES, **SEVENTH_REVIEW_VERSES}).start()
        gur_aryeh = COMMENTARIES['Gur Aryeh on Shemot']
        mock.patch.dict(COMMENTARIES, {
            **THIRD_REVIEW_COMMENTARIES,
            'Rashi on Genesis': _commentary('Rashi on Genesis', 'Genesis'),
            'Rashi on Exodus': _commentary('Rashi on Exodus', 'Exodus'),
            'Ibn Ezra on Genesis': _commentary('Ibn Ezra on Genesis', 'Genesis'),
            'Gur Aryeh on Shemot': (NS(**{**vars(gur_aryeh[0]), 'collective_title': 'Gur Aryeh'}), gur_aryeh[1]),
            'Ibn Ezra HaKatzar on Exodus': HAKATZAR,
        }).start()
        rashi = {'Rashi on Genesis': {'רש"י'}, 'Rashi on Exodus': {'רש"י'}}
        mock.patch.object(lb, '_collective_he_names', lambda title: frozenset(rashi.get(title, ()))).start()
        mock.patch.object(lb, '_sibling_commentaries', lambda _authors, collective, book: (
            (f'Rashi on {book}',) if collective == 'Rashi' and book in ('Genesis', 'Exodus') else ())).start()
        mock.patch.object(lb, '_commentary_units', _units_from_verses).start()
        mock.patch.object(lb, '_bavli_chapter_books', return_value=()).start()

    def full(self, text, name, numbers, refs):
        rr = citation(text, f'{name} {" ".join(numbers)}' if ',' not in text[text.index(name):text.index(')')]
                      else text[text.index(name):text.index(')')],
                      [('NAMED', name)] + [('NUMBERED', n) for n in numbers], refs=[factory(r) for r in refs])
        found = lb.exact_alias_ref(rr, text)
        return None if found is None else found.normal()

    def test_a_colon_opens_the_quotation_it_introduces(self):
        pick = FifthReviewTest.pick.__get__(self)
        # "כל העם הנותר" is I Kings 9:20: printed address and quotation disagree, with or without the colon.
        for text in ('כמו שנאמר (שמ"א ט, כ) "כל העם הנותר" ושם', 'כמו שנאמר (שמ"א ט, כ): "כל העם הנותר" ושם',
                     'כמו שנאמר (שמ"א ט, כ): כל העם הנותר ושם', 'ועיין (שמ"א ט, כ): "כל העם הנותר" ושם'):
            with self.subTest(text=text):
                self.assertIsNone(pick(text, 'שמ"א', 'ט'))
        # Elsewhere the colon ends the sentence, like a period.
        self.assertEqual(pick('ועיין עוד (שמ"א ט, כ): וזה דבר אחר שצריך ביאור.', 'שמ"א', 'ט'), 'I Samuel 9:20')
        # Kushiyot 655: "דכתיב (שמ"ב כג ה): ערוכה בכל ושמורה" quotes the verse it cites.
        text = 'משום דכתיב (שמ"ב כג ה): ערוכה בכל ושמורה ולכן'
        self.assertEqual(self.full(text, 'שמ"ב', ('כג', 'ה'), ['II Samuel 23:5', 'II Kings 23:5']), 'II Samuel 23:5')
        self.assertEqual(lb._sentence_tail(text, text.index('('), text.index(')') + 1).split(),
                         ['ערוכה', 'בכל', 'ושמורה', 'ולכן'])

    def test_every_comparison_reads_the_sentence_of_the_citation(self):
        pick = FifthReviewTest.pick.__get__(self)
        # The next sentence quotes I Kings 9:20 whole; it is not this citation's quotation.
        self.assertEqual(pick('ועיין עוד (שמ"א ט, כ). כל העם הנותר מן האמרי החתי', 'שמ"א', 'ט'), 'I Samuel 9:20')
        self.assertIsNone(pick('ועיין עוד (שמ"א ט, כ) כל העם הנותר מן האמרי החתי', 'שמ"א', 'ט'))

    def test_evidence_is_read_from_the_citing_sentence(self):
        # Siftei Chakhamim 2015: Rashi on 42:2 holds "ועשר", and a sentence that moves on brings it.
        context = 'Siftei Chakhamim, Genesis 43:20:1'
        lead = 'ולא כתיב לשון הליכה כדפריש\' על רדו שמה (לעיל מב ב)'
        self.assertIsNone(self.relative(lead + ' עיי"ש ואף על גב דדברה תורה', 'לעיל מב ב', context))
        for added in (' ועתה לענין אחר. ועשר המכות הנותרות מפורשות בספר שמות.',
                      ' עיי"ש. ועשר המכות הנותרות מפורשות בספר שמות.'):
            with self.subTest(added=added):
                self.assertIsNone(self.relative(lead + added, 'לעיל מב ב', context))
        # In the citing sentence the same word is the writer's: here it is evidence.
        self.assertEqual(self.relative(lead + ' ועשר המכות הנותרות.', 'לעיל מב ב', context),
                         ('Rashi on Genesis 42:2', 'Genesis 42:2'))
        # Abbreviations are dropped whole, before their marks are read as word breaks.
        self.assertEqual(lb._context_words('אמר הקב"ה עיי"ש פי\' וכו\' לעצמו\' "איש <b>שם</b>'),
                         ['אמר', 'לעצמו', 'איש', 'שם'])

    def test_an_explanation_after_the_citation_is_its_evidence(self):
        # Siftei Chakhamim on Genesis 1:11 (58): "דפי' אצל" at the verse, and Rashi's parable after it.
        text = ('<b>נפקדה גם היא על עונה.</b> והא דפי\' אצל ארורה האדמה (להלן ג יז) משל ליוצא לתרבות רעה וכו\' '
                'דמשמע שלא בעוונה נתקללה')
        context = 'Siftei Chakhamim, Genesis 1:11:5'
        self.assertEqual(self.relative(text, 'להלן ג יז', context), ('Rashi on Genesis 3:17', 'Genesis 3:17'))
        with mock.patch.dict(VERSES, {'Rashi on Genesis 3:17': 'ארורה האדמה בעבורך. כגון זבובים'}):
            self.assertIsNone(self.relative(text, 'להלן ג יז', context))
        # The abbreviated verb counts only at the verse; Ibn Ezra's "ופי'" is "its meaning".
        verse = factory('Genesis 3:17')
        for lead, expected in (('והא דפי\' אצל ארורה האדמה', 'other'), ('והא דפי\' ארורה האדמה', None),
                               ('ופי\' אצל ארורה האדמה', None)):
            with self.subTest(lead=lead):
                line = lead + ' (להלן ג יז) משל'
                at = line.index('(')
                before, after, _lead = lb._adjoining_words(line, at, line.index(')') + 1)
                self.assertEqual(lb._citation_attribution(line, at, verse, before, after, []), expected)

    def test_gur_aryeh_naming_rashi_is_rashi(self):
        # Gur Aryeh on Exodus 5:1 (150): Sefaria lists only Exodus, but he explains Rashi.
        text = ('ולע\' זקנים מחיצה בפני עצמה, וכמו שפירש רש"י אצל "ועלית אתה ואהרן" (להלן יט, כד) '
                '\'אתה מחיצה לעצמך ואהרן מחיצה לעצמו\', וכיון')
        self.assertEqual(self.relative(text, 'להלן יט, כד', 'Gur Aryeh on Shemot 5:1:1'),
                         ('Rashi on Exodus 19:24', 'Exodus 19:24'))
        # Another writer named is not Rashi: the explanation cannot be located.
        self.assertIsNone(self.relative(text.replace('רש"י', 'הרמב"ן'), 'להלן יט, כד', 'Gur Aryeh on Shemot 5:1:1'))

    def test_the_explained_commentary_of_a_section_locator(self):
        # Mechokekei Yehudah 5241: "כדרך שפי' בפ' "איש צדיק תמים"" is Ibn Ezra on Genesis 6:9.
        text = ('ואין מלת "רובה" סמוך אל "קשת", כדרך שפי\' בפ\' "איש צדיק תמים" (למעלה ו ט) שמלת תמים תאר, וכן '
                'פי\' רש"י ז"ל')
        context = 'Mechokekei Yehudah; Yahel Ohr, Genesis 21:28:1'
        book = lb.BookKey('Sefaria', 'מחוקקי יהודה יהל אור')
        rr = citation(text, 'למעלה ו ט', [('NAMED', 'למעלה'), ('NUMBERED', 'ו'), ('NUMBERED', 'ט')], failed=True)
        self.assertEqual(self.records(book, [(5241, text, context)], [(text, [rr])]),
                         [(5241, 'למעלה ו ט', 'Ibn Ezra on Genesis 6:9')])
        with mock.patch.dict(VERSES, {'Ibn Ezra on Genesis 6:9': 'איש צדיק. במעשיו'}):
            self.assertEqual(self.records(book, [(5241, text, context)], [(text, [rr])]), [])

    def test_the_body_of_a_commentary_with_an_introduction(self):
        import sys
        body = NS(index_node=NS(sectionNames=['Chapter', 'Verse', 'Comment']),
                  text=lambda lang: NS(text=[[], [['<b>מלה.</b> ותמים תאר השם']]]))
        root = NS(index_node=NS(sectionNames=None, has_default_child=lambda: True),
                  default_child_ref=lambda: body)
        notes = NS(index_node=NS(sectionNames=['Chapter', 'Comment', 'Paragraph']),
                   text=lambda lang: NS(text=[[['הערה']]]))
        model = types.ModuleType('sefaria.model')
        model.Ref = lambda title: {'Ibn Ezra on Genesis': root, 'Mechokekei Yehudah; Yahel Ohr, Genesis': notes}[title]
        with mock.patch.dict(sys.modules, {'sefaria': types.ModuleType('sefaria'), 'sefaria.model': model}):
            units = COMMENTARY_UNITS('Ibn Ezra on Genesis')
            # Each word in its base form: "ותמים" is "תמם" (_evidence_form).
            self.assertEqual(units, {(2, 1): frozenset({'תמם', 'תאר', 'השם'})})
            # A section numbered by chapter and note is never read as verses.
            self.assertEqual(COMMENTARY_UNITS('Mechokekei Yehudah; Yahel Ohr, Genesis'), {})

    def test_a_commentary_titled_by_its_book(self):
        source = factory('Ibn Ezra HaKatzar on Exodus 2:10:1')
        self.assertEqual(lb._base_titles(source.index, factory), ['Exodus'])
        self.assertEqual(lb._tanakh_source_position(source, factory), ('Exodus', 2, 10))
        # Levels named otherwise (a note number) leave it without a book.
        notes = NS(**{**vars(HAKATZAR[0]), 'nodes': NS(sectionNames=['Chapter', 'Comment', 'Paragraph'])})
        self.assertEqual(lb._base_titles(notes, factory), [])
        # Ibn Ezra's short commentary on 2:10 (58) promises the explanation at 3:13, and keeps it.
        text = ('ועוד הוסיפו לו שמעיה וטוביה ואחימלך והתימה כי השם מקרה הוא, כאשר אפרש בפ\' הזאת בפ\' ואמרו לי מה '
                'שמו (למטה ג יג) ואיך יאמר הכתוב')
        self.assertEqual(self.relative(text, 'למטה ג יג', 'Ibn Ezra HaKatzar on Exodus 2:10:1'),
                         ('Ibn Ezra HaKatzar on Exodus 3:13', 'Exodus 3:13'))

    def test_the_address_inside_a_longer_entity(self):
        # Ibn Ezra's short commentary on 19:16 (793): the recognizer starts the citation at "בפ'".
        text = 'זה האות כי יקרא גם הלילה יום ועוד אפרשנו בפ\' לא תבערו אש (למטה לה ג):'
        book = lb.BookKey('Sefaria', 'אבן עזרא על שמות; פירוש הקצר')
        rr = citation(text, "בפ' לא תבערו אש (למטה לה ג", [('NAMED', "בפ' לא תבערו"), ('NAMED', 'למטה'),
                                                            ('NUMBERED', 'לה'), ('NUMBERED', 'ג')], failed=True)
        self.assertEqual(self.records(book, [(793, text, 'Ibn Ezra HaKatzar on Exodus 19:16:1')], [(text, [rr])]),
                         [(793, 'למטה לה ג', 'Ibn Ezra HaKatzar on Exodus 35:3')])
        self.assertEqual(lb.relative_parenthesis_span(text, rr.raw_entity.span.range[0], rr.raw_entity.span.range[1]),
                         (text.index('למטה'), text.index(')')))
        # A relative word before the parenthesis is the recognizer's own reading: the span stays.
        other = 'וכן לקמן (שמ"א ט כ) אל'
        self.assertEqual(lb.relative_parenthesis_span(other, 4, other.index(')')), (4, other.index(')')))


EIGHTH_REVIEW_VERSES = {
    'Leviticus 13:37': 'ואם בעיניו עמד הנתק ושער שחר צמח בו נרפא הנתק טהור הוא וטהרו הכהן',
    'Exodus 12:37': 'ויסעו בני ישראל מרעמסס סכתה כשש מאות אלף רגלי הגברים לבד מטף',
    'Exodus 19:22': 'וגם הכהנים הנגשים אל יהוה יתקדשו פן יפרץ בהם יהוה',
    'Exodus 24:5': 'וישלח את נערי בני ישראל ויעלו עלת ויזבחו זבחים שלמים ליהוה פרים',
    'Rashi on Exodus 19:22': 'וגם הכהנים. אף הבכורות שהעבודה בהם',
    'Rashi on Exodus 24:5': 'את נערי. הבכורות',
    'Exodus 23:21': 'השמר מפניו ושמע בקלו אל תמר בו כי לא ישא לפשעכם כי שמי בקרבו',
    'Ibn Ezra on Exodus 23:21:1': 'השמר. כל מלאך עושה דבר השם לא יוסיף ולא יגרע',
    'Ibn Ezra on Exodus 23:21:4': 'וטעם בקרבו. משל לעגול שהנקודה היא קרובה אל כל מרחק על כן היה כבוד השם בקרב המחנה',
    'Esther 1:16': 'ויאמר מומכן לפני המלך והשרים לא על המלך לבדו עותה ושתי המלכה',
    'Esther 2:22': 'ויודע הדבר למרדכי ויגד לאסתר המלכה ותאמר אסתר למלך בשם מרדכי',
    'Esther 3:6': 'ויבז בעיניו לשלח יד במרדכי לבדו כי הגידו לו את עם מרדכי',
    'Esther 3:7': 'בחדש הראשון הוא חדש ניסן בשנת שתים עשרה למלך אחשורוש הפיל פור הוא הגורל לפני המן',
    'Esther 9:30': 'וישלח ספרים אל כל היהודים אל שבע ועשרים ומאה מדינה מלכות אחשורוש דברי שלום ואמת',
    'Ohr Chadash 3:7': 'הפיל פור. כי הגורל הוא מן השם יתברך',
    'Ohr Chadash 9:30': 'דברי שלום ואמת. פירושו דברי שלום שהיו מבקשים מהם',
    'Deuteronomy 19:17': 'ועמדו שני האנשים אשר להם הריב לפני יהוה לפני הכהנים והשפטים',
    'Rashi on Deuteronomy 19:17': 'ועמדו שני האנשים. בעדים הכתוב מדבר',
    'Genesis 21:26': 'ויאמר אבימלך לא ידעתי מי עשה את הדבר הזה וגם אתה לא הגדת לי וגם אנכי לא שמעתי בלתי היום',
    'Genesis 20:13': 'ויהי כאשר התעו אתי אלהים מבית אבי ואמר לה זה חסדך אשר תעשי עמדי אל כל המקום אשר נבוא שמה '
                     'אמרי לי אחי הוא',
    'Exodus 14:3': 'ואמר פרעה לבני ישראל נבכים הם בארץ סגר עליהם המדבר',
    'Ibn Ezra on Genesis 20:13:2': 'אמרי לי. בשבילי וכן ואמר פרעה לבני ישראל',
    'Genesis 20:1': 'ויסע משם אברהם ארצה הנגב וישב בין קדש ובין שור ויגר בגרר',
    'Leviticus 13:5': 'וראהו הכהן ביום השביעי והנה הנגע עמד בעיניו לא פשה הנגע בעור',
}


def _root_node(title, section_names, address_types, *, under=None):
    """A schema node named by a book of Tanakh under a complex index, or its unnamed default node."""
    return _node(address_types, title, under or _ROOT, title and f'{title}', section_names)


EIGHTH_REVIEW_COMMENTARIES = {
    'Ramban on Leviticus': (NS(title='Ramban on Leviticus', dependence='Commentary', base_text_titles=['Leviticus'],
                               categories=['Tanakh', 'Rishonim on Tanakh', 'Ramban', 'Torah']),
                            _node(['Perek', 'Pasuk', 'Integer'], full_title='Ramban on Leviticus')),
    # Ohr Chadash: an introduction, then a default node of chapter, verse and paragraph, typed Integer.
    'Ohr Chadash': (NS(title='Ohr Chadash', dependence='Commentary', base_text_titles=['Esther'],
                       categories=['Tanakh', 'Acharonim on Tanakh']),
                    _node(['Integer', 'Integer', 'Integer'], None, _ROOT, 'Ohr Chadash',
                          ['Chapter', 'Verse', 'Paragraph'])),
    'Divrei David on Rashi, Genesis': (
        NS(title='Divrei David on Rashi', dependence='Commentary', base_text_titles=['Genesis', 'Rashi on Genesis'],
           categories=['Tanakh', 'Acharonim on Tanakh', 'Divrei David']),
        _node(['Integer', 'Integer', 'Integer'], 'Genesis', _ROOT, 'Divrei David on Rashi, Genesis',
              ['Chapter', 'Verse', 'Paragraph'])),
    # Pardes Yosef: Sefaria lists Genesis alone, and its Exodus is a section of the same work.
    'Pardes Yosef, Exodus': (
        NS(title='Pardes Yosef', dependence='Commentary', base_text_titles=['Genesis'],
           categories=['Tanakh', 'Acharonim on Tanakh']),
        _node(['Integer', 'Integer', 'Integer'], 'Exodus', _ROOT, 'Pardes Yosef, Exodus',
              ['Chapter', 'Verse', 'Paragraph'])),
    'Gur Aryeh on Devarim': (NS(title='Gur Aryeh on Devarim', dependence='Commentary', base_text_titles=['Deuteronomy'],
                                categories=['Tanakh', 'Acharonim on Tanakh', 'Gur Aryeh', 'Torah'],
                                collective_title='Gur Aryeh'),
                             _node(['Perek', 'Pasuk', 'Integer'], full_title='Gur Aryeh on Devarim')),
    'Rashi on Deuteronomy': _commentary('Rashi on Deuteronomy', 'Deuteronomy'),
    'Ibn Ezra on Exodus': _commentary('Ibn Ezra on Exodus', 'Exodus'),
}


def _eighth_review_fixtures():
    """The verses, commentaries and lookups of the eighth review's cases."""
    mock.patch.dict(BOOK_CATEGORY, {'Leviticus': 'Torah', 'Esther': 'Writings'}).start()
    mock.patch.dict(CHAPTER_COUNT, {'Leviticus': 27, 'Esther': 10}).start()
    mock.patch.dict(VERSES, {**REVIEW_VERSES, **SECOND_REVIEW_VERSES, **THIRD_REVIEW_VERSES,
                             **FIFTH_REVIEW_VERSES, **SIXTH_REVIEW_VERSES, **SEVENTH_REVIEW_VERSES,
                             **EIGHTH_REVIEW_VERSES}).start()
    gur_aryeh = COMMENTARIES['Gur Aryeh on Shemot']
    yahel = COMMENTARIES['Mechokekei Yehudah; Yahel Ohr, Exodus']
    mock.patch.dict(COMMENTARIES, {
        **THIRD_REVIEW_COMMENTARIES, **EIGHTH_REVIEW_COMMENTARIES,
        'Rashi on Genesis': _commentary('Rashi on Genesis', 'Genesis'),
        'Rashi on Exodus': _commentary('Rashi on Exodus', 'Exodus'),
        'Ibn Ezra on Genesis': (NS(**{**vars(_commentary('Ibn Ezra on Genesis', 'Genesis')[0]),
                                      'collective_title': 'Ibn Ezra'}),
                                _commentary('Ibn Ezra on Genesis', 'Genesis')[1]),
        'Gur Aryeh on Shemot': (NS(**{**vars(gur_aryeh[0]), 'collective_title': 'Gur Aryeh'}), gur_aryeh[1]),
        # Sefaria's Mechokekei Yehudah lists Ibn Ezra on Genesis, not on Exodus.
        'Mechokekei Yehudah; Yahel Ohr, Exodus': yahel,
    }).start()
    rashi = {f'Rashi on {book}': {'רש"י'} for book in ('Genesis', 'Exodus', 'Deuteronomy')}
    mock.patch.object(lb, '_collective_he_names', lambda title: frozenset(rashi.get(title, ()))).start()
    siblings = {('Rashi', 'Genesis'): ('Rashi on Genesis',), ('Rashi', 'Exodus'): ('Rashi on Exodus',),
                ('Rashi', 'Deuteronomy'): ('Rashi on Deuteronomy',), ('Ibn Ezra', 'Exodus'): ('Ibn Ezra on Exodus',)}
    mock.patch.object(lb, '_sibling_commentaries',
                      lambda _authors, collective, book: siblings.get((collective, book), ())).start()
    mock.patch.object(lb, '_commentary_units', _units_from_verses).start()
    mock.patch.object(lb, '_bavli_chapter_books', return_value=()).start()



class EighthReviewTest(Fixtures, unittest.TestCase):
    """The eighth review: the work a citation names, the writer it continues, and every verse-numbered commentary."""

    records = ThirdReviewTest.records
    relative = FifthReviewTest.relative

    def setUp(self):
        super().setUp()
        _eighth_review_fixtures()

    def test_a_work_named_before_the_address_keeps_it(self):
        # Ramban on Leviticus 13:5 (236): the address locates the Sifra's words on 13:37.
        text = ('וכן כעין הקרח הנורא. אבל בתורת כהנים (להלן פסוק לז) שנינו, אין לי אלא בעיני עצמו, בעיני '
                'תלמידו מנין, תלמוד לומר "ואם בעיניו עמד הנתק"')
        book = lb.BookKey('Sefaria', 'רמב"ן על ויקרא')
        rr = citation(text, 'בתורת כהנים (להלן פסוק לז', [('NAMED', 'בתורת כהנים'), ('RELATIVE', 'להלן'),
                                                          ('NUMBERED', 'פסוק לז')], failed=True)
        self.assertEqual(self.records(book, [(236, text, 'Ramban on Leviticus 13:5:1')], [(text, [rr])]), [])
        self.assertTrue(lb.entity_names_another_work('אבל בתורת כהנים (', factory))
        # Free text the parser trips on names nothing; it never fails the book.
        def tripping(_name):
            raise ValueError('not an address')
        self.assertFalse(lb.entity_names_another_work('כמו שנאמר בזה (', tripping))
        for words in ("ועוד אפרשנו בפ' לא תבערו אש (", 'כמו שנאמר באסתר (', 'בהך פרשה ('):
            with self.subTest(words=words):
                self.assertFalse(lb.entity_names_another_work(words, factory))

    def test_a_continuing_locator_keeps_the_writer(self):
        # Gur Aryeh on Exodus 30:16 (1325): both verses are where Rashi said it.
        text = ('ואף על גב דרש"י כתב בפסוק (לעיל יט, כב) "וגם הכהנים הנגשים אל ה\' יתקדשו" ובפסוק (לעיל כד, ה) '
                '"וישלח את נערי בני ישראל" דהם הבכורות')
        context = 'Gur Aryeh on Shemot 30:16:1'
        self.assertEqual(self.relative(text, 'לעיל יט, כב', context), ('Rashi on Exodus 19:22', 'Exodus 19:22'))
        self.assertEqual(self.relative(text, 'לעיל כד, ה', context), ('Rashi on Exodus 24:5', 'Exodus 24:5'))
        # The first citation must follow its own locator: after a reason or a bare verb its
        # clause is not read as the second one's.
        for first in ('דפירש רש"י משום', 'וכן כתב'):
            with self.subTest(first=first):
                other = text.replace('דרש"י כתב בפסוק', first)
                self.assertEqual(self.relative(other, 'לעיל כד, ה', context), ('Exodus 24:5', 'Exodus 24:5'))
        # Only another relative address is continued: a printed source note is not.
        noted = text.replace('(לעיל יט, כב)', '(רש"י שם)')
        self.assertEqual(self.relative(noted, 'לעיל כד, ה', context), ('Exodus 24:5', 'Exodus 24:5'))
        # Without a writer before the first, the second is the verse too.
        plain = text.replace('דרש"י כתב בפסוק', 'דכתיב בפסוק')
        self.assertEqual(self.relative(plain, 'לעיל כד, ה', context), ('Exodus 24:5', 'Exodus 24:5'))

    def test_the_commentators_words_after_his_quotation_of_the_verse(self):
        # Yahel Ohr on Exodus 3 (11363): Ibn Ezra quotes "כי שמי בקרבו" and goes on with his parable.
        text = 'ולזה כל מלאך עושה דבר השם, ואמר בפ\' (למטה כג כא) כי שמי בקרבו, משל לעגול שהנקודה הוא קרובה אל כל מרחק'
        context = 'Mechokekei Yehudah; Yahel Ohr, Exodus 3:412:1'
        self.assertEqual(self.relative(text, 'למטה כג כא', context), ('Ibn Ezra on Exodus 23:21:4', 'Exodus 23:21'))
        # The verse alone, or the writer's own words after it, are the verse.
        self.assertEqual(self.relative(text.split(',  משל')[0].split(', משל')[0], 'למטה כג כא', context),
                         ('Exodus 23:21', 'Exodus 23:21'))
        self.assertEqual(self.relative(text.replace('משל לעגול', 'והנה הדבר ברור לעגול'), 'למטה כג כא', context),
                         ('Exodus 23:21', 'Exodus 23:21'))
        # Scripture introduced, or quoted before the address, is the verse whatever follows.
        for lead in ('ואמר בפ\' כדכתיב', 'וזהו דכתיב כי לא ישא לפשעכם כי שמי בקרבו'):
            with self.subTest(lead=lead):
                other = text.replace("ואמר בפ'", lead)
                if 'בקרבו (' in other:
                    other = other.replace('(למטה כג כא) כי שמי בקרבו,', '(למטה כג כא)')
                self.assertEqual(self.relative(other, 'למטה כג כא', context), ('Exodus 23:21', 'Exodus 23:21'))
        # "וגו'" closing the verse's words before the address does not hide them.
        closed = 'וזהו כי שמי בקרבו וגו\' (למטה כג כא) משל לעגול שהנקודה הוא קרובה אל כל מרחק'
        self.assertEqual(self.relative(closed, 'למטה כג כא', context), ('Exodus 23:21', 'Exodus 23:21'))
        # A phrase the commentary uses on other verses too is not his words on this one.
        with mock.patch.dict(VERSES, {'Ibn Ezra on Exodus 12:1:1': 'החדש. משל לעגול שהנקודה היא באמצע'}):
            self.assertEqual(self.relative(text, 'למטה כג כא', context), ('Exodus 23:21', 'Exodus 23:21'))
        # Without the whole commentary, or the Tanakh to tell Scripture apart, nothing is moved.
        at = text.index('(')
        verse, source = factory('Exodus 23:21'), factory(context)
        self.assertEqual(lb.base_commentary_quote_ref(verse, text, at, text.index(')') + 1, source, factory).normal(),
                         'Ibn Ezra on Exodus 23:21:4')
        for missing in ('_commentary_skeleton_text', '_tanakh_skeleton_index'):
            with self.subTest(missing=missing), mock.patch.object(lb, missing, lambda *_a: None):
                self.assertIsNone(lb.base_commentary_quote_ref(verse, text, at, text.index(')') + 1, source, factory))

    def test_rashi_called_the_rav_and_a_heading_closed_by_etc(self):
        # Siftei Chakhamim 428: "הרב" is Rashi, and his words follow the verse's.
        context = 'Siftei Chakhamim, Genesis 8:1:1'
        rashi = {'Rashi on Genesis 8:17': 'ושרצו בארץ. מגיד שאף הבהמה וחיה נאסרו בתשמיש',
                 'Genesis 8:17': 'כל החיה אשר אתך מכל בשר בעוף ובבהמה ובכל הרמש הרמש על הארץ הוצא אתך '
                                 'ושרצו בארץ ופרו ורבו על הארץ'}
        text = 'והא דכ\' הרב (להלן פסוק יז) ושרצו בארץ מגיד שאף הבהמה וחיה נאסרו בתשמיש י"ל דמעצמם קבלו'
        with mock.patch.dict(VERSES, rashi):
            self.assertEqual(self.relative(text, 'להלן פסוק יז', context), ('Rashi on Genesis 8:17', 'Genesis 8:17'))
        # "וכ"כ רש"י" names Rashi's words; outside a supercommentary on Rashi nothing is linked
        # (HaKtav VeHaKabalah 488).
        verse = factory('Genesis 8:17')
        for lead, expected in (('וכ"כ רש"י', 'other'), ('וכ"כ', None)):
            with self.subTest(lead=lead):
                line = lead + ' (להלן פסוק יז) טרם שאני מכלה'
                at = line.index('(')
                before, after, _lead = lb._adjoining_words(line, at, line.index(')') + 1)
                self.assertEqual(lb._citation_attribution(line, at, verse, before, after, []), expected)
        # Elsewhere "הרב" is some rabbi: the verse stands, as before.
        self.assertEqual(self.relative('כמו שכתב הרב (לעיל פסוק ה) "והנה הנגע עמד בעיניו"', 'לעיל פסוק ה',
                                       'Ramban on Leviticus 13:37:1'), ('Leviticus 13:5', 'Leviticus 13:5'))
        # Siftei Chakhamim 987: "ויהי כאשר התעו וגו' (לעיל כ יג)" quotes the verse; Rashi's heading
        # quotes it the same way and is not his words.
        heading = {'Rashi on Genesis 20:13:1': 'ויהי כאשר התעו וגו\'. אונקלוס תרגם מה שתרגם',
                   'Genesis 20:13': 'ויהי כאשר התעו אתי אלהים מבית אבי'}
        line = 'והוא ע"ד ויהי כאשר התעו וגו\' (לעיל כ יג) לפי שתרגם אונקלוס'
        with mock.patch.dict(VERSES, heading):
            self.assertEqual(self.relative(line, 'לעיל כ יג', 'Siftei Chakhamim, Genesis 21:14:3'),
                             ('Genesis 20:13', 'Genesis 20:13'))

    def test_another_verse_quoted_beside_the_address_is_scripture(self):
        # Yahel Ohr 3195: Ibn Ezra on 20:13 pairs the same two verses; Exodus 14:3 is no word of his.
        text = 'ופי\' בעבור נפשותיכם, כמו "אמרי לי" (למטה כ יג) ואמר פרעה לבני ישראל" (שמות יד ג):'
        context = 'Mechokekei Yehudah; Yahel Ohr, Genesis 9:20:1'
        self.assertEqual(self.relative(text, 'למטה כ יג', context), ('Genesis 20:13', 'Genesis 20:13'))
        # Ibn Ezra's own word beside it is his.
        with mock.patch.dict(VERSES, {'Ibn Ezra on Genesis 20:13:2': 'אמרי לי. בשבילי וכן ואמר פרעה לבני ישראל '
                                                                  'בשבילם כמשפט הלשון'}):
            own = text.replace('ואמר פרעה לבני ישראל" (שמות יד ג)', 'בשבילי וכן ואמר פרעה')
            self.assertEqual(self.relative(own, 'למטה כ יג', context), ('Ibn Ezra on Genesis 20:13:2', 'Genesis 20:13'))

    def test_a_separate_sentence_never_moves_the_target(self):
        context = 'Mechokekei Yehudah; Yahel Ohr, Genesis 22:13:1'
        cite = 'והטעם כמו שמצינו (דבר\' יד כב).'
        quote = 'ודע אם תחל ממעל הנה האחד ראש.'
        source = factory(context)
        for text in (cite, cite + ' ועתה לענין אחר. ' + quote, quote + ' ' + cite):
            with self.subTest(text=text):
                at = text.index('(')
                verse = factory('Deuteronomy 14:22')
                self.assertIsNone(lb.base_commentary_quote_ref(verse, text, at, text.index(')') + 1, source, factory))
        # Words before another citation in the sentence are that citation's.
        split = 'ודע אם תחל ממעל (שמות יב ב) הנה האחד (דבר\' יד כב).'
        self.assertIsNone(lb.base_commentary_quote_ref(factory('Deuteronomy 14:22'), split, split.rindex('('),
                                                       split.rindex(')') + 1, source, factory))
        # Quoted in the citing sentence, the words are Ibn Ezra's.
        text = 'וכן (דבר\' יד כב) יאמר "ודע אם תחל ממעל הנה האחד ראש".'
        found = lb.base_commentary_quote_ref(factory('Deuteronomy 14:22'), text, text.index('('),
                                             text.index(')') + 1, source, factory)
        self.assertEqual(found.normal(), 'Ibn Ezra on Deuteronomy 14:22:2')

    def test_only_the_nearest_heading_is_the_citations(self):
        # Siftei Chakhamim 2015: an earlier heading's "ועשר" is not what this citation explains.
        context = 'Siftei Chakhamim, Genesis 43:20:1'
        line = ('<b>ירידה היא לנו כו\'.</b> ולא כתיב לשון הליכה כדפריש\' על רדו שמה (לעיל מב ב) עיי"ש ואף על גב '
                'דדברה תורה')
        self.assertIsNone(self.relative('<b>ועשר המכות.</b> רדו שמה ומשם. ' + line, 'לעיל מב ב', context))
        line_of_two = '<b>א.</b> ב. <b>ג ד.</b> ה ('
        self.assertEqual(lb._citation_heading(line_of_two, line_of_two.index('(')), 'ג ד.')
        # Bold inside a sentence is emphasis, not a heading.
        emphasis = '<b>א.</b> ב <b>ג</b> ה ('
        self.assertEqual(lb._citation_heading(emphasis, emphasis.index('(')), 'א.')
        # Its own heading still counts (Gur Aryeh 283's "והלא יפת הוא הגדול").
        self.assertEqual(self.relative('<b>ועשר שנים.</b> ' + line.split('</b> ')[1], 'לעיל מב ב', context),
                         ('Rashi on Genesis 42:2', 'Genesis 42:2'))

    def test_a_verse_numbered_level_typed_integer(self):
        # Ohr Chadash names its levels Chapter, Verse, Paragraph and types them Integer.
        self.assertEqual(lb._tanakh_source_position(factory('Ohr Chadash 2:21:1'), factory), ('Esther', 2, 21))
        self.assertEqual(self.relative('דכתיב (להלן פסוק כב) "ויודע הדבר למרדכי", עד כאן.', 'להלן פסוק כב',
                                       'Ohr Chadash 2:21:1'), ('Esther 2:22', 'Esther 2:22'))
        self.assertEqual(self.relative('ובזה יתורץ הקושיא במה שאמר הכתוב (להלן פסוק ו) "ויבז המן לשלוח יד במרדכי".',
                                       'להלן פסוק ו', 'Ohr Chadash 3:2:4'), ('Esther 3:6', 'Esther 3:6'))
        # Divrei David's Genesis: "בלתי היום (לעיל כ"א כ"ו)".
        self.assertEqual(self.relative('האחד כמו רק כמ"ש בלתי היום (לעיל כ"א כ"ו) ותרגום שלו', 'לעיל כ"א כ"ו',
                                       'Divrei David on Rashi, Genesis 43:3:1'), ('Genesis 21:26', 'Genesis 21:26'))
        # Numbers that run past a chapter's verses are something else.
        with mock.patch.object(lb, '_verse_numbering_fits', lambda title, book, chapter: False):
            self.assertEqual(lb._tanakh_source_position(factory('Ohr Chadash 2:21:1'), factory), ('Esther', None, None))
        # A section titled by another book than the one Sefaria lists has no position.
        self.assertIsNone(lb._tanakh_source_position(factory('Pardes Yosef, Exodus 3:2:1'), factory))
        # Mechokekei Yehudah names its second level Comment: a note number, however it fits.
        self.assertEqual(lb._tanakh_source_position(factory('Mechokekei Yehudah; Yahel Ohr, Exodus 17:3:1'), factory),
                         ('Exodus', 17, None))

    def test_the_numbering_is_checked_against_the_book(self):
        import sys
        texts = {'Ohr Chadash': [[], [['א'], [], ['ב']]], 'Esther': [['x'] * 22, ['y'] * 23],
                 'Pardes Yosef, Genesis': [['a'] * 40]}
        model = types.ModuleType('sefaria.model')
        model.Ref = lambda title: NS(index_node=NS(sectionNames=['Chapter', 'Verse', 'Paragraph']),
                                     text=lambda lang: NS(text=texts[title]))
        numbering = VERSE_NUMBERING
        with mock.patch.dict(sys.modules, {'sefaria': types.ModuleType('sefaria'), 'sefaria.model': model}):
            self.assertEqual(numbering('Ohr Chadash', 'Esther'), frozenset())
            texts['Genesis'] = [['g'] * 31]
            self.assertIsNone(numbering('Pardes Yosef, Genesis', 'Genesis'))
            texts['Deuteronomy'] = [['v'] * 30] * 34
            # Ten chapters more than the book has: something else is numbered.
            texts['Longer, Deuteronomy'] = [['v'] * 30] * 44
            self.assertIsNone(numbering('Longer, Deuteronomy', 'Deuteronomy'))
            # Notes numbered 1, 2, 3 in every chapter: no gaps, and far from the chapters' ends.
            texts['Notes, Deuteronomy'] = [['a', 'b', 'c']] * 34
            self.assertIsNone(numbering('Notes, Deuteronomy', 'Deuteronomy'))
            # A commentary on nearly every verse reaches the end; a sparse one skips verses.
            texts['Dense, Deuteronomy'] = [['a'] * 28] * 34
            texts['Sparse, Deuteronomy'] = [['a', '', '', 'b', '', 'c']] * 34
            self.assertEqual(numbering('Dense, Deuteronomy', 'Deuteronomy'), frozenset())
            self.assertEqual(numbering('Sparse, Deuteronomy', 'Deuteronomy'), frozenset())

    def test_a_chapter_that_runs_past_the_verses_is_set_aside_alone(self):
        import sys
        texts = {'Deuteronomy': [['v'] * 30] * 34}
        model = types.ModuleType('sefaria.model')
        model.Ref = lambda title: NS(index_node=NS(sectionNames=['Chapter', 'Verse', 'Paragraph']),
                                     text=lambda lang: NS(text=texts[title]))
        numbering = VERSE_NUMBERING
        sparse = ['a', '', '', 'b', '', 'c']
        with mock.patch.dict(sys.modules, {'sefaria': types.ModuleType('sefaria'), 'sefaria.model': model}):
            # Netinah LaGer on Genesis: a few chapters file notes past their verses; only they are set aside.
            texts['Netinah, Deuteronomy'] = [sparse] * 12 + [sparse + [''] * 30 + ['x']] + [sparse] * 21
            texts['Netinah, Deuteronomy'][30] = sparse + [''] * 30 + ['y']
            self.assertEqual(numbering('Netinah, Deuteronomy', 'Deuteronomy'), frozenset({13, 31}))
            # Four in thirty-four is more than one in ten: the node numbers something else.
            for chapter in (5, 20):
                texts['Netinah, Deuteronomy'][chapter - 1] = sparse + [''] * 30 + ['z']
            self.assertIsNone(numbering('Netinah, Deuteronomy', 'Deuteronomy'))
            # Bekhor Shor on Deuteronomy: an empty chapter 44 is no chapter it comments on.
            texts['Bekhor Shor, Deuteronomy'] = [sparse] * 34 + [[]] * 9 + [['']]
            self.assertEqual(numbering('Bekhor Shor, Deuteronomy', 'Deuteronomy'), frozenset())
            # A chapter the book lacks is set aside like the others.
            texts['Bekhor Shor, Deuteronomy'] = [sparse] * 35
            self.assertEqual(numbering('Bekhor Shor, Deuteronomy', 'Deuteronomy'), frozenset({35}))
        # The position: the verse in the other chapters; none in those set aside.
        stray = frozenset({13})
        with mock.patch.object(lb, '_verse_numbering', lambda title, book: stray), \
                mock.patch.object(lb, '_verse_numbering_fits', VERSE_NUMBERING_FITS):
            self.assertEqual(lb._tanakh_source_position(factory('Ohr Chadash 2:21:1'), factory), ('Esther', 2, 21))
            stray = frozenset({2})
            lb._TARGET_TEXT_CACHE.clear()
            self.assertEqual(lb._tanakh_source_position(factory('Ohr Chadash 2:21:1'), factory), ('Esther', None, None))

    def test_the_writers_passive_explanation(self):
        # Ohr Chadash 1114 and 553: his own words at that verse.
        self.assertEqual(self.relative('ומצד הזה היה נצוח המן כמו שהתבאר בפסוק (למעלה ג, ז) "הפיל פור הוא הגורל".',
                                       'למעלה ג, ז', 'Ohr Chadash 9:32:2'), ('Ohr Chadash 3:7', 'Esther 3:7'))
        self.assertEqual(self.relative('ועוד יתבאר בסוף המגילה בפסוק (להלן ט, ל) "דברי שלום ואמת".', 'להלן ט, ל',
                                       'Ohr Chadash 3:7:18'), ('Ohr Chadash 9:30', 'Esther 9:30'))
        # Without his words there, a promise leaves the verse.
        lb._TARGET_TEXT_CACHE.clear()
        with mock.patch.dict(VERSES, {'Ohr Chadash 9:30': ''}):
            del VERSES['Ohr Chadash 9:30']
            self.assertEqual(self.relative('ועוד יתבאר בסוף המגילה בפסוק (להלן ט, ל) "דברי שלום ואמת".', 'להלן ט, ל',
                                           'Ohr Chadash 3:7:18'), ('Esther 9:30', 'Esther 9:30'))
        # Without his words there the passive may be Scripture's statement: the verse, not nothing.
        lb._TARGET_TEXT_CACHE.clear()
        self.assertEqual(self.relative('כמו שהתבאר בפסוק (לעיל פסוק ה) "והנה הנגע עמד בעיניו"', 'לעיל פסוק ה',
                                       'Ramban on Leviticus 13:37:1'), ('Leviticus 13:5', 'Leviticus 13:5'))
        # "נתפרש" ("stated explicitly"), or a passive placed in a section, is not his.
        verse = factory('Esther 3:7')
        for lead in ('כמו שנתפרש בפסוק', 'כמו שנתבאר בפרשת הגורל'):
            with self.subTest(lead=lead):
                line = lead + ' (למעלה ג, ז) "הפיל פור"'
                at = line.index('(')
                before, after, _lead = lb._adjoining_words(line, at, line.index(')') + 1)
                self.assertIsNone(lb._citation_attribution(line, at, verse, before, after, []))
        # His own words are looked up only where the numbers are verses.
        source = factory('Ohr Chadash 9:32:2')
        self.assertEqual(lb._own_commentary_verse(source, verse, factory).normal(), 'Ohr Chadash 3:7')
        with mock.patch.object(lb, '_verse_numbering_fits', lambda title, book, chapter: False):
            self.assertIsNone(lb._own_commentary_verse(source, verse, factory))
        # In a supercommentary the passive may be Scripture's own statement: the verse, even
        # where the supercommentary itself has words on that verse.
        lb._TARGET_TEXT_CACHE.clear()
        gur_aryeh = COMMENTARIES['Gur Aryeh on Bereishit']
        with mock.patch.dict(VERSES, {'Gur Aryeh on Bereishit 42:2': 'רדו שמה. ירידה היא לנו'}), \
                mock.patch.dict(COMMENTARIES, {'Gur Aryeh on Bereishit': (
                    NS(**{**vars(gur_aryeh[0]), 'collective_title': 'Gur Aryeh'}), gur_aryeh[1])}):
            text = 'כמו שהתבאר בפסוק (לעיל מב ב) רדו שמה ושברו לנו משם'
            self.assertEqual(self.relative(text, 'לעיל מב ב', 'Gur Aryeh on Bereishit 43:20:1'),
                             ('Genesis 42:2', 'Genesis 42:2'))
            # His own first-person word there is his.
            self.assertEqual(self.relative(text.replace('שהתבאר', 'שביארתי'), 'לעיל מב ב',
                                           'Gur Aryeh on Bereishit 43:20:1'), ('Gur Aryeh on Bereishit 42:2', 'Genesis 42:2'))

    def test_the_targum_named_before_the_address(self):
        # Ohr Chadash 333: "בתרגום שלנו, שאמר (להלן פסוק טז)" cites the Targum's words.
        text = '<b>וכך מוכח</b> בתרגום שלנו, שאמר (להלן פסוק טז) "ויאמר ממוכן", "הוא המן".'
        self.assertIsNone(self.relative(text, 'להלן פסוק טז', 'Ohr Chadash 1:13:14'))
        self.assertEqual(self.relative(text.replace('בתרגום שלנו, שאמר', 'בכתוב שלנו, שאמר'), 'להלן פסוק טז',
                                       'Ohr Chadash 1:13:14'), ('Esther 1:16', 'Esther 1:16'))
        # The Targum of the verse whose words adjoin the address: the verse (Gur Aryeh 1145).
        quoted = 'לפי שתרגום של "בין קדש ובין שור" (לעיל כ, א) בין חגר'
        self.assertEqual(self.relative(quoted, 'לעיל כ, א', 'Gur Aryeh on Bereishit 24:62:1'),
                         ('Genesis 20:1', 'Genesis 20:1'))

    def test_a_verse_given_as_the_reason_is_the_verse(self):
        # Gur Aryeh on Deuteronomy 25:8 (834): Rashi on Yevamot gives the verse as his reason.
        text = ('ובפרק מצות חליצה קאמר התם \'בתי עמודי\', פירש רש"י דמצוה לעמוד משום "ועמדו שני האנשים" '
                '(לעיל יט, יז), ואם כן')
        context = 'Gur Aryeh on Devarim 25:8:1'
        self.assertEqual(self.relative(text, 'לעיל יט, יז', context), ('Deuteronomy 19:17', 'Deuteronomy 19:17'))
        # Rashi's words located at the verse are Rashi there.
        self.assertEqual(self.relative(text.replace('משום', 'אצל'), 'לעיל יט, יז', context),
                         ('Rashi on Deuteronomy 19:17', 'Deuteronomy 19:17'))



NINTH_REVIEW_VERSES = {
    'Leviticus 23:14': 'ולחם וקלי וכרמל לא תאכלו עד עצם היום הזה עד הביאכם את קרבן אלהיכם חקת עולם לדרתיכם',
    'Onkelos Leviticus 23:14': 'ולחם וקלי ופרוכן לא תיכלון עד כרן יומא הדין עד איתואיכון ית קורבן אלהכון',
    'Exodus 28:28': 'וירכסו את החשן מטבעתו אל טבעת האפד בפתיל תכלת להיות על חשב האפוד ולא יזח החשן מעל האפוד',
    'Onkelos Exodus 28:28': 'ויחדון ית חושנא מעזקתיה לעזקתא דאפודא בחוטא דתכלתא ולא יתפרק חושנא מעלוי אפודא',
    'Exodus 18:26': 'ושפטו את העם בכל עת את הדבר הקשה יביאון אל משה וכל הדבר הקטן ישפוטו הם',
    'Onkelos Exodus 18:26': 'ודינין ית עמא בכל עדן ית פתגם קשי מיתין לות משה וכל פתגם זעיר דינין אנון',
    'Targum Jonathan on Exodus 18:26': 'ודיינין ית עמא בכל עידן וית פתגם קשי מייתן לות משה',
    'Deuteronomy 32:21': 'הם קנאוני בלא אל כעסוני בהבליהם ואני אקניאם בלא עם בגוי נבל אכעיסם',
    'Onkelos Deuteronomy 32:21': 'אנון אקניאו קדמי בלא דחלא ארגיזו קדמי בפלחן טעון ואנא אקנינון בלא עם בעמא טפשא',
    'Deuteronomy 26:13': 'ואמרת לפני יהוה אלהיך בערתי הקדש מן הבית וגם נתתיו ללוי ולגר ליתום ולאלמנה',
    'Onkelos Deuteronomy 26:13': 'ותימר קדם יהוה אלהך פלתי קדש מעשרא מן ביתא ואף יהבתיה לליואי',
    'Exodus 10:17': 'ועתה שא נא חטאתי אך הפעם והעתירו ליהוה אלהיכם ויסר מעלי רק את המות הזה',
    'Onkelos Exodus 10:17': 'וכען שבוק כען לחובי ברם זמנא הדא וצלו קדם יהוה אלהכון ויעדי מני לחוד ית מותא הדין',
    'Exodus 23:19': 'ראשית בכורי אדמתך תביא בית יהוה אלהיך לא תבשל גדי בחלב אמו',
    'Ibn Ezra on Exodus 23:19': 'לא תבשל גדי. הזכיר הבכורים כי בזמן הבאת הבכורים יגדלו הגדיים',
    'Deuteronomy 26:5': 'וענית ואמרת לפני יהוה אלהיך ארמי אבד אבי וירד מצרימה',
    'Ibn Ezra on Deuteronomy 26:5': 'וענית. בהרמת קול כמו ויען איוב',
    'Leviticus 25:40': 'כשכיר כתושב יהיה עמך עד שנת היבל יעבד עמך',
    'Leviticus 26:44': 'ואף גם זאת בהיותם בארץ איביהם לא מאסתים ולא געלתים לכלתם להפר בריתי אתם',
    'Genesis 1:1': 'בראשית ברא אלהים את השמים ואת הארץ',
}


class NinthReviewTest(Fixtures, unittest.TestCase):
    """The ninth review: the Targum a citation quotes, the sentence it owns, his promise after it, stray chapters."""

    relative = FifthReviewTest.relative
    records = ThirdReviewTest.records

    def setUp(self):
        super().setUp()
        _eighth_review_fixtures()
        mock.patch.dict(VERSES, NINTH_REVIEW_VERSES).start()
        ibn_ezra = _commentary('Ibn Ezra on Exodus', 'Exodus')
        mock.patch.dict(COMMENTARIES, {
            **{title: _commentary(title, title.split()[-1]) for title in (
                'Onkelos Leviticus', 'Onkelos Exodus', 'Onkelos Deuteronomy')},
            'Targum Jonathan on Exodus': _commentary('Targum Jonathan on Exodus', 'Exodus'),
            'Ibn Ezra on Exodus': (NS(**{**vars(ibn_ezra[0]), 'collective_title': 'Ibn Ezra'}), ibn_ezra[1]),
        }).start()
        mock.patch.dict(TARGUMIM, {'Leviticus': ('Onkelos Leviticus',), 'Deuteronomy': ('Onkelos Deuteronomy',),
                                   'Exodus': ('Onkelos Exodus', 'Targum Jonathan on Exodus')}).start()
        siblings = {('Ibn Ezra', 'Deuteronomy'): ('Ibn Ezra on Deuteronomy',), ('Rashi', 'Exodus'): ('Rashi on Exodus',)}
        mock.patch.object(lb, '_sibling_commentaries',
                          lambda _authors, collective, book: siblings.get((collective, book), ())).start()

    def test_the_targum_quoted_beside_the_address(self):
        # Netinah LaGer 1647: "שת'" and the Aramaic "ופירוכן" after the address: Onkelos.
        text = 'רק לפ"ז צ"ע על הת"א שת\' (לקמן כ"ג י"ד) "וקלי וכרמל, וקלי ופירוכן" ולמה לא ת\' "רכיכין" וצ"ע.'
        self.assertEqual(self.relative(text, 'לקמן כ"ג י"ד', 'Ramban on Leviticus 2:14:1'),
                         ('Onkelos Leviticus 23:14', 'Leviticus 23:14'))
        # Netinah LaGer 1465: the verse's words before, the Targum's after.
        text = 'ובזה ניחא מה שת\' "ולא יזח החשן" (לעיל פסוק כ"ח) "דלא יתפרק חושנא" הלא רז"ל למדו מזה'
        self.assertEqual(self.relative(text, 'לעיל פסוק כ"ח', 'Gur Aryeh on Shemot 28:32:1'),
                         ('Onkelos Exodus 28:28', 'Exodus 28:28'))
        # Without a Targum on the book, or with its words nowhere beside the address, the verse.
        with mock.patch.dict(TARGUMIM, {'Exodus': ()}):
            self.assertEqual(self.relative(text, 'לעיל פסוק כ"ח', 'Gur Aryeh on Shemot 28:32:1'),
                             ('Exodus 28:28', 'Exodus 28:28'))
        # "מה שת' "ולא יזח החשן" (...)" names the Targum of the verse at the address, as "תרגום של" does
        # (the tenth review): its words there are not needed. Unnamed, the verse.
        self.assertEqual(self.relative(text.replace('"דלא יתפרק חושנא"', 'ועוד'), 'לעיל פסוק כ"ח',
                                       'Gur Aryeh on Shemot 28:32:1'), ('Onkelos Exodus 28:28', 'Exodus 28:28'))
        self.assertEqual(self.relative(text.replace('"דלא יתפרק חושנא"', 'ועוד').replace("מה שת'", 'מה שכתוב'),
                                       'לעיל פסוק כ"ח', 'Gur Aryeh on Shemot 28:32:1'), ('Exodus 28:28', 'Exodus 28:28'))
        # Unnamed, its words touching the address are the Targum's; in the next sentence they are not
        # this citation's.
        unnamed = text.replace("מה שת'", 'מה שכתוב').replace('"דלא יתפרק', '"יתפרק')
        self.assertEqual(self.relative(unnamed, 'לעיל פסוק כ"ח', 'Gur Aryeh on Shemot 28:32:1'),
                         ('Onkelos Exodus 28:28', 'Exodus 28:28'))
        self.assertEqual(self.relative(unnamed.replace(') "יתפרק', '). "יתפרק'), 'לעיל פסוק כ"ח',
                                       'Gur Aryeh on Shemot 28:32:1'), ('Exodus 28:28', 'Exodus 28:28'))

    def test_one_aramaic_word_needs_the_targum_named(self):
        # Siftei Chakhamim 3078: "מתרגם ודיינין". Both Targumim hold it: Onkelos.
        text = 'אבל ושפטו השני (להלן פסוק כו) מתרגם ודיינין, שהיו דנין בכל עת'
        context = 'Gur Aryeh on Shemot 18:22:1'
        self.assertEqual(self.relative(text, 'להלן פסוק כו', context), ('Onkelos Exodus 18:26', 'Exodus 18:26'))
        # Targum Jonathan named: his.
        self.assertEqual(self.relative(text.replace('מתרגם', 'ת"י'), 'להלן פסוק כו', context),
                         ('Targum Jonathan on Exodus 18:26', 'Exodus 18:26'))
        # No Targum named: one word is not enough.
        self.assertEqual(self.relative(text.replace('מתרגם ', ''), 'להלן פסוק כו', context),
                         ('Exodus 18:26', 'Exodus 18:26'))
        # A word Hebrew Tanakh holds proves nothing.
        with mock.patch.object(lb, '_TARGUM_WORD_TANAKH_MAX', -1):
            self.assertEqual(self.relative(text, 'להלן פסוק כו', context), ('Exodus 18:26', 'Exodus 18:26'))

    def test_two_aramaic_words_touching_the_address(self):
        # Minei Targuma 666: no Targum named, "בעמא טפשא" right after the address.
        text = 'וכן אמר (בעם צ"ל) בגוי נבל (לקמן פסוק כ"א) בעמא טפשא שנלאו להיות חכמים'
        context = 'Gur Aryeh on Devarim 32:6:1'
        self.assertEqual(self.relative(text, 'לקמן פסוק כ"א', context),
                         ('Onkelos Deuteronomy 32:21', 'Deuteronomy 32:21'))
        # Further from it, and nothing named: the verse.
        self.assertEqual(self.relative(text.replace(') בעמא טפשא שנלאו', ') שנלאו בעמא טפשא'), 'לקמן פסוק כ"א',
                                       context), ('Deuteronomy 32:21', 'Deuteronomy 32:21'))
        # Words Onkelos shares with the verse ("בלא עם") are the verse's.
        self.assertEqual(self.relative('אקניאם בלא עם (לקמן פסוק כ"א) שנלאו', 'לקמן פסוק כ"א', context),
                         ('Deuteronomy 32:21', 'Deuteronomy 32:21'))

    def test_the_verse_quoted_in_a_book_on_the_targum(self):
        # Netinah LaGer 1078: the Hebrew verse is quoted, though the Targum is spoken of.
        text = 'ולכן ת\' יקרית כמ"ש (לקמן פסוק י"ז) "ויסר מעלי רק את המות הזה" וזה עשה'
        self.assertEqual(self.relative(text, 'לקמן פסוק י"ז', 'Gur Aryeh on Shemot 10:1:1'),
                         ('Exodus 10:17', 'Exodus 10:17'))

    def test_a_targum_quoted_beside_a_full_address(self):
        # Netinah LaGer 2975: "וכמו שת' "בערתי הקדש" [...] "פליתי"".
        text = 'וכמו שת\' "בערתי הקדש" (דבר\' כו יג) "פליתי" ואפשר'
        verse = factory('Deuteronomy 26:13')
        at = text.index('(')
        self.assertEqual(lb.targum_quote_ref(verse, text, at, text.index(')') + 1, factory).normal(),
                         'Onkelos Deuteronomy 26:13')
        # A Targum named as the writer is no reason to drop the address its words prove.
        text = 'וכן תרגם אונקלוס (דבר\' כו יג) "פליתי" ואפשר'
        pick = lambda line: lb.exact_alias_ref(citation(
            line, "דבר' כו יג", [('NAMED', "דבר'"), ('NUMBERED', 'כו'), ('NUMBERED', 'יג')],
            refs=[factory('Genesis 26:13'), verse]), line, factory('Gur Aryeh on Devarim 24:20:1'), factory)
        self.assertEqual(pick(text).normal(), 'Deuteronomy 26:13')
        # Named as the work at the address, Onkelos is shown there even without his words (the
        # tenth review); named only as a writer further back, nothing is.
        self.assertEqual(pick(text.replace('"פליתי"', 'ועוד')).normal(), 'Deuteronomy 26:13')
        at = text.index('(')
        self.assertEqual(lb.targum_quote_ref(verse, text.replace('"פליתי"', 'ועוד'), at, text.index(')') + 1,
                                             factory).normal(), 'Onkelos Deuteronomy 26:13')
        self.assertIsNone(pick(text.replace('"פליתי"', 'ועוד').replace('אונקלוס (', 'אונקלוס כמו שאמר (')))

    def test_his_promise_after_the_address(self):
        # Ibn Ezra on Exodus 21:1 (879): "(למטה כג יט) ועוד אבארנהו" is his words there.
        text = 'ובעבור גדול הגדיים בזמן הבאת הבכורים, הזכיר לא תבשל גדי (למטה כג יט) ועוד אבארנהו:'
        context = 'Ibn Ezra on Exodus 21:1:1'
        self.assertEqual(self.relative(text, 'למטה כג יט', context), ('Ibn Ezra on Exodus 23:19', 'Exodus 23:19'))
        # After the sentence ends, or without his words there, the verse.
        self.assertEqual(self.relative(text.replace(') ועוד', '). ועוד'), 'למטה כג יט', context),
                         ('Exodus 23:19', 'Exodus 23:19'))
        with mock.patch.dict(VERSES, {'Ibn Ezra on Exodus 23:19': 'לא תבשל. מנהג הגוים'}):
            self.assertEqual(self.relative(text, 'למטה כג יט', context), ('Exodus 23:19', 'Exodus 23:19'))
        # "ועוד" alone promises nothing.
        self.assertEqual(self.relative(text.replace('ועוד אבארנהו', 'ועוד אחר'), 'למטה כג יט', context),
                         ('Exodus 23:19', 'Exodus 23:19'))
        # Ibn Ezra on Exodus 15:21 (624): "וענית ואמרת (דבר' כו ה) ובמקומו אפרשנו", his Deuteronomy.
        text = 'ענו לשון הרמת קול, כמו ויען איוב וענית ואמרת (דבר\' כו ה) ובמקומו אפרשנו'
        at = text.index('(')
        shown = lb.alias_attributed_ref(factory('Deuteronomy 26:5'), text, at, text.index(')') + 1,
                                        factory('Ibn Ezra on Exodus 15:21:1'), factory)
        self.assertEqual(shown.normal(), 'Ibn Ezra on Deuteronomy 26:5')

    def test_the_sentence_after_the_address_is_not_its_quotation(self):
        # Hoffmann on Leviticus 25:53 (3673), with a quotation of Genesis 1:1 in the next sentence.
        context = 'Ramban on Leviticus 25:53:1'
        text = 'אלא כעם שכיר שמשכיר את עצמו שנה שנה (עיין לעיל פסוק מ). בראשית ברא אלהים את השמים ואת הארץ.'
        self.assertEqual(self.relative(text, 'לעיל פסוק מ', context), ('Leviticus 25:40', 'Leviticus 25:40'))
        # In the same sentence the quotation is the citation's, and names another verse.
        self.assertIsNone(self.relative(text.replace('). בראשית', ') בראשית'), 'לעיל פסוק מ', context))
        # Hoffmann on Leviticus 26:11 (3790): the period before the address closes the quotation it cites.
        text = 'אמר לא מאסתים ולא געלתים". (לקמן פסוק מד). בראשית ברא אלהים את השמים ואת הארץ.'
        self.assertEqual(self.relative(text, 'לקמן פסוק מד', 'Ramban on Leviticus 26:11:1'),
                         ('Leviticus 26:44', 'Leviticus 26:44'))


    def test_words_that_only_look_like_a_targum(self):
        context = 'Gur Aryeh on Shemot 18:22:1'
        # "בכת"י" is a manuscript, not Targum Jonathan: Onkelos's spelling stays Onkelos's.
        text = 'אבל ושפטו השני (להלן פסוק כו) מתרגם ודינין, וכן בכת"י'
        self.assertEqual(self.relative(text, 'להלן פסוק כו', context), ('Onkelos Exodus 18:26', 'Exodus 18:26'))
        self.assertIsNone(lb._TARGUM_SIGNAL_RE.fullmatch('בכת"י'))
        self.assertIsNone(lb._JONATHAN_TARGUM_RE.fullmatch('כת"י'))
        # "ת' איש" is four hundred, and a word of the writer's prose is no quotation.
        for lead in ("והיו ת' איש ושפטו", 'ואין לפרש כתרגומו אלא ושפטו'):
            with self.subTest(lead=lead):
                self.assertEqual(self.relative(lead + ' (להלן פסוק כו) שהיו דנין בכל עת', 'להלן פסוק כו', context),
                                 ('Exodus 18:26', 'Exodus 18:26'))
        # Jonathan the man is no Targum; "תרגום יונתן" is.
        text = 'ויאמר יונתן ושפטו השני (להלן פסוק כו) מתרגם ודיינין'
        self.assertEqual(self.relative(text, 'להלן פסוק כו', context), ('Onkelos Exodus 18:26', 'Exodus 18:26'))
        self.assertEqual(self.relative(text.replace('ויאמר יונתן', 'ובתרגום יונתן'), 'להלן פסוק כו', context),
                         ('Targum Jonathan on Exodus 18:26', 'Exodus 18:26'))
        # Jonathan named, and only Onkelos holds the words: no Targum is shown, the verse stands.
        with mock.patch.dict(VERSES, {'Targum Jonathan on Exodus 18:26': 'ושפטון ית עמא'}):
            self.assertEqual(self.relative(text.replace('מתרגם', 'ת"י'), 'להלן פסוק כו', context),
                             ('Exodus 18:26', 'Exodus 18:26'))

    def test_aramaic_words_before_the_address(self):
        context = 'Gur Aryeh on Devarim 32:6:1'
        # Netinah LaGer 1060: "מדוע לא תרגם פה "לית בר מני" כאשר ת' ע"פ "מי כמכה" (לקמן ט"ו י"א)":
        # "ת'" before "ע"פ" is the Targum, and "תרגם" eleven words back names it too.
        text = 'ומה שהעיר מדוע לא תרגם פה "בעמא טפשא" כאשר ת\' ע"פ "בגוי נבל" (לקמן פסוק כ"א) הדבר פשוט'
        self.assertEqual(self.relative(text, 'לקמן פסוק כ"א', context),
                         ('Onkelos Deuteronomy 32:21', 'Deuteronomy 32:21'))
        self.assertEqual(self.relative(text.replace('מדוע לא תרגם פה', 'מדוע לא אמר פה'), 'לקמן פסוק כ"א',
                                       context), ('Onkelos Deuteronomy 32:21', 'Deuteronomy 32:21'))
        self.assertEqual(self.relative(text.replace('מדוע לא תרגם פה', 'מדוע לא אמר פה').replace("ת' ע\"פ", 'אמר'),
                                       'לקמן פסוק כ"א', context), ('Deuteronomy 32:21', 'Deuteronomy 32:21'))
        # Touching the address, two Aramaic words need no Targum named.
        self.assertEqual(self.relative('וכן אמר בעמא טפשא (לקמן פסוק כ"א) ועוד', 'לקמן פסוק כ"א', context),
                         ('Onkelos Deuteronomy 32:21', 'Deuteronomy 32:21'))
        self.assertEqual(self.relative('וכן אמר בעמא טפשא שנלאו (לקמן פסוק כ"א) ועוד', 'לקמן פסוק כ"א',
                                       context), ('Deuteronomy 32:21', 'Deuteronomy 32:21'))
        self.assertEqual(self.relative('ות"א בעמא טפשא שנלאו (לקמן פסוק כ"א) ועוד', 'לקמן פסוק כ"א', context),
                         ('Onkelos Deuteronomy 32:21', 'Deuteronomy 32:21'))

    def test_a_targum_whose_address_differs_is_no_evidence(self):
        verse = factory('Exodus 18:26')
        text = 'מתרגם (להלן פסוק כו) ודיינין'
        at = text.index('(')
        # Sefaria answering another work or another verse for the Targum's address: nothing.
        for answer in ('Onkelos Exodus 18:25', 'Onkelos Leviticus 18:26'):
            with self.subTest(answer=answer):
                with mock.patch.dict(TARGUMIM, {'Exodus': ('Onkelos Exodus',)}), \
                        mock.patch.dict(VERSES, {answer: 'ודינין'}), \
                        mock.patch.object(lb, '_targum_words', lambda normal: ('ודינין',)):
                    real = factory
                    shifted = lambda ref: real(answer) if ref.startswith('Onkelos Exodus') else real(ref)
                    self.assertIsNone(lb.targum_quote_ref(verse, text, at, text.index(')') + 1, shifted))
        self.assertEqual(lb.targum_quote_ref(verse, text, at, text.index(')') + 1, factory).normal(),
                         'Onkelos Exodus 18:26')

    def test_the_targum_shown_for_a_recovered_full_address(self):
        # The display step of process_batch: the alias citation's Targum is the link, the verse the antecedent.
        text = 'וכמו שת\' "בערתי הקדש" (דבר\' כו יג) "פליתי" ואפשר'
        rr = citation(text, "דבר' כו יג", [('NAMED', "דבר'"), ('NUMBERED', 'כו'), ('NUMBERED', 'יג')],
                      refs=[factory('Genesis 26:13'), factory('Deuteronomy 26:13')])
        book = lb.BookKey('Sefaria', 'גור אריה על דברים')
        records = self.records(book, [(1, text, 'Gur Aryeh on Devarim 24:20:1')], [(text, [rr])])
        self.assertEqual([target for _line, _anchor, target in records], ['Onkelos Deuteronomy 26:13'])

    def test_a_promise_must_close_its_clause_and_be_nobody_elses(self):
        context = 'Ibn Ezra on Exodus 21:1:1'
        text = 'ובעבור גדול הגדיים בזמן הבאת הבכורים, הזכיר לא תבשל גדי (למטה כג יט) ועוד אבארנהו:'
        for promise, shown in (('ושם אפרשנו', 'Ibn Ezra on Exodus 23:19'), ('ובמקומה אבארנה', 'Ibn Ezra on Exodus 23:19'),
                               ('ועוד אבארנהו, והטעם', 'Ibn Ezra on Exodus 23:19'),
                               ('ואבארנו בפרשת בהר', 'Exodus 23:19'), ('ואפרש עתה הטעם', 'Exodus 23:19')):
            with self.subTest(promise=promise):
                self.assertEqual(self.relative(text.replace('ועוד אבארנהו', promise), 'למטה כג יט', context),
                                 (shown, 'Exodus 23:19'))
        # Another writer's words before the address stay his: nothing is linked, as without the promise.
        other = text.replace('הזכיר לא תבשל', 'כמו שפירש רש"י הזכיר לא תבשל')
        self.assertIsNone(self.relative(other.replace(' ועוד אבארנהו', ''), 'למטה כג יט', context))
        self.assertIsNone(self.relative(other, 'למטה כג יט', context))

    def test_one_stray_chapter_in_ten_is_the_limit(self):
        import sys
        texts = {'Deuteronomy': [['v'] * 30] * 30}
        model = types.ModuleType('sefaria.model')
        model.Ref = lambda title: NS(index_node=NS(sectionNames=['Chapter', 'Verse', 'Paragraph']),
                                     text=lambda lang: NS(text=texts[title]))
        sparse = ['a', '', '', 'b', '', 'c']
        stray = sparse + [''] * 30 + ['x']
        with mock.patch.dict(sys.modules, {'sefaria': types.ModuleType('sefaria'), 'sefaria.model': model}):
            texts['Three'] = [stray] * 3 + [sparse] * 27
            self.assertEqual(VERSE_NUMBERING('Three', 'Deuteronomy'), frozenset({1, 2, 3}))
            texts['Four'] = [stray] * 4 + [sparse] * 26
            self.assertIsNone(VERSE_NUMBERING('Four', 'Deuteronomy'))

    def test_what_counts_as_the_targums_words(self):
        context = 'Ramban on Leviticus 2:14:1'
        text = 'רק צ"ע על הת"א שת\' (לקמן כ"ג י"ד) "ופירוכן" ולמה לא'
        self.assertEqual(self.relative(text, 'לקמן כ"ג י"ד', context), ('Onkelos Leviticus 23:14', 'Leviticus 23:14'))
        # One quoted word the verse itself holds ("וקלי"), or of two letters ("ית"), is no evidence,
        # and the unlabeled address, without two of the verse's words, is not linked.
        for word in ('"וקלי"', '"ית"'):
            with self.subTest(word=word):
                self.assertIsNone(self.relative(text.replace('"ופירוכן"', word), 'לקמן כ"ג י"ד', context))
        # Two words that Hebrew Tanakh holds elsewhere are no evidence either ("קדם יהוה").
        text = 'ולכן שת\' "קדם ה\'" (לקמן פסוק י"ז) וזה'
        context = 'Gur Aryeh on Shemot 10:1:1'
        self.assertEqual(self.relative(text, 'לקמן פסוק י"ז', context), ('Onkelos Exodus 10:17', 'Exodus 10:17'))
        # ("קדם" itself is common in Hebrew Tanakh: alone it proves nothing.)
        # (Nor, with a quotation before it and none of the verse, is the address itself proven.)
        with mock.patch.dict(VERSES, {'Isaiah 66:1': 'והלכו קדם יהוה', 'Isaiah 66:2': 'קדם קדם קדם'}):
            self.assertIsNone(self.relative(text, 'לקמן פסוק י"ז', context))
        # "ת' איש" (four hundred) names no Targum: Aramaic words away from the address prove nothing.
        context = 'Gur Aryeh on Devarim 32:6:1'
        self.assertEqual(self.relative('והיו ת\' איש בעמא טפשא שנלאו (לקמן פסוק כ"א) ועוד', 'לקמן פסוק כ"א',
                                       context), ('Deuteronomy 32:21', 'Deuteronomy 32:21'))
        self.assertEqual(self.relative('והיו ת\' "בעמא טפשא" שנלאו (לקמן פסוק כ"א) ועוד', 'לקמן פסוק כ"א',
                                       context), ('Onkelos Deuteronomy 32:21', 'Deuteronomy 32:21'))

    def test_the_verse_in_the_writers_spelling_is_no_targum(self):
        context = 'Gur Aryeh on Bereishit 41:1:1'
        with mock.patch.dict(VERSES, {'Genesis 47:2': 'ומקצה אחיו לקח חמשה אנשים ויצגם לפני פרעה',
                                      'Targum Jonathan on Genesis 47:2': 'ומקצת אחוי דבר חמשא גוברין',
                                      'Isaiah 66:3': 'ומקצת כלי בית'}), \
                mock.patch.dict(TARGUMIM, {'Genesis': ('Targum Jonathan on Genesis',)}), \
                mock.patch.dict(COMMENTARIES, {'Targum Jonathan on Genesis': _commentary(
                    'Targum Jonathan on Genesis', 'Genesis')}):
            # Siftei Chakhamim 1855: "כמו ומקצת אחיו (להלן מז ב)" is the verse, spelled as Targum Jonathan
            # spells it; with no Targum named and no word Hebrew Tanakh lacks, it proves nothing.
            self.assertIsNone(self.relative('ופעם קצת כמו ומקצת אחיו (להלן מז ב) ואף', 'להלן מז ב', context))
            # Named, it is the Targum's.
            self.assertEqual(self.relative('ות"י ומקצת אחיו (להלן מז ב) ואף', 'להלן מז ב', context),
                             ('Targum Jonathan on Genesis 47:2', 'Genesis 47:2'))
        # Siftei Chakhamim 8311: the abbreviated "והי' אם" is spelled as Onkelos's "ויהי אם".
        with mock.patch.dict(VERSES, {'Deuteronomy 25:2': 'והיה אם בן הכות הרשע והפילו השפט',
                                      'Onkelos Deuteronomy 25:2': 'ויהי אם בר חיבא לאלקאה',
                                      'Genesis 1:3': 'ויהי אור'}):
            self.assertIsNone(self.relative("ובמלקות כתיב (להלן כה ב) והי' אם בן הכות וגו'", 'להלן כה ב',
                                            'Gur Aryeh on Devarim 22:18:1'))

    def test_the_word_hebrew_tanakh_lacks_has_three_letters(self):
        # "ית" is no Hebrew word, but two letters are too few to tell Aramaic from a skeleton.
        with mock.patch.dict(VERSES, {'Isaiah 66:4': 'מתא מתא'}):
            # "הלשון", a word Hebrew Tanakh lacks before the parenthesis, lets the runs be read.
            for lead in ('כמו שכתוב', 'כמו הלשון'):
                with self.subTest(lead=lead):
                    self.assertEqual(self.relative(f'{lead} (לקמן פסוק י"ז) ית מותא ועוד', 'לקמן פסוק י"ז',
                                                   'Gur Aryeh on Shemot 10:1:1'), ('Exodus 10:17', 'Exodus 10:17'))
        self.assertEqual(self.relative('כמו שכתוב (לקמן פסוק י"ז) ית מותא ועוד', 'לקמן פסוק י"ז',
                                       'Gur Aryeh on Shemot 10:1:1'), ('Onkelos Exodus 10:17', 'Exodus 10:17'))

    def test_a_word_right_after_a_bare_targum_mark(self):
        # The rule behind Netinah LaGer 165 ("ת' מדינחא", unquoted), on another verse; the line
        # itself is TenthReviewTest's.
        context = 'Gur Aryeh on Shemot 18:22:1'
        self.assertEqual(self.relative('אבל ושפטו השני (להלן פסוק כו) ת\' ודיינין ולא אחר', 'להלן פסוק כו', context),
                         ('Onkelos Exodus 18:26', 'Exodus 18:26'))
        # A common word after it is four hundred of something.
        with mock.patch.object(lb, '_TARGUM_WORD_TANAKH_MAX', -1):
            self.assertEqual(self.relative('אבל ושפטו השני (להלן פסוק כו) ת\' ודיינין ולא אחר', 'להלן פסוק כו',
                                           context), ('Exodus 18:26', 'Exodus 18:26'))


TENTH_REVIEW_VERSES = {
    'Genesis 2:14': 'ושם הנהר השלישי חדקל הוא ההלך קדמת אשור והנהר הרביעי הוא פרת',
    'Onkelos Genesis 2:14': 'ושום נהרא תליתאה דיגלת הוא מהלך למדינחא דאתור ונהרא רביעאה הוא פרת',
    'Targum Jonathan on Genesis 2:14': 'ושום נהרא תליתאה דיגלת הוא דמהליך למידנח אתור ונהרא רביעאה הוא פרת',
    'Deuteronomy 21:19': 'ותפשו בו אביו ואמו והוציאו אותו אל זקני עירו ואל שער מקמו',
    'Onkelos Deuteronomy 21:19': 'ויחדון ביה אבוהי ואמיה ויפקון יתיה לקדם סבי קרתיה ולתרע בית דין אתריה',
    'Targum Jonathan on Deuteronomy 21:19': 'ויחדון ביה אבוי ואמיה ויפקון יתיה לקדם חכימי קרתא לתרע בי דינא דבאתריה',
    'II Samuel 17:25': 'ואת עמשא שם אבשלם תחת יואב על הצבא ועמשא בן איש ושמו יתרא הישראלי',
    'Targum Jonathan on II Samuel 17:25': 'וית עמשא מני אבשלום חלף יואב על חילא ועמשא בר גברא ושמיה יתרא ישראלא',
    # "חלף" is Hebrew too, five times (Hebrew Tanakh's count).
    'Isaiah 66:5': 'חלף חלף חלף חלף חלף',
    'Genesis 24:59': 'וישלחו את רבקה אחתם ואת מנקתה ואת עבד אברהם ואת אנשיו',
    'Onkelos Genesis 24:59': 'ושלחו ית רבקה אחתהון וית מנקתה וית עבדא דאברהם וית גברוהי',
    'Targum Jonathan on Genesis 24:59': 'ואלויו ית רבקה אחתהום וית פדגוותה וית עבדא דאברהם וית גוברוי',
    'Genesis 27:18': 'ויבא אל אביו ויאמר אבי ויאמר הנני מי אתה בני',
    'Onkelos Genesis 27:18': 'ועל לות אבוהי ואמר אבא ואמר הא אנא מן את ברי',
    'Targum Jonathan on Genesis 27:18': 'ואעיל לות אבוי ואמר אבא ואמר האנא מן אנת ברי',
    'Genesis 20:1': 'ויסע משם אברהם ארצה הנגב וישב בין קדש ובין שור ויגר בגרר',
    'Onkelos Genesis 20:1': 'ונטל מתמן אברהם לארעא דרומא ויתב בין רקם ובין חגרא ואתותב בגרר',
    'Targum Jonathan on Genesis 20:1': 'ונטל מתמן אברהם לארעא דרומא ויתיב ביני רקם וביני חגרא ואתנתיב בגרר',
    'Genesis 16:14': 'על כן קרא לבאר באר לחי ראי הנה בין קדש ובין ברד',
    'Onkelos Genesis 16:14': 'על כן קרא לבארא בארא דמלאך קימא אתחזי עלה הא היא בין רקם ובין חגרא',
    'Targum Jonathan on Genesis 16:14': 'בגין כן קרא לבירא בירא דאתגלי עלה חי וקים והא היא יהיבא בין רקם ובין חלוצה',
    'Genesis 17:22': 'ויכל לדבר אתו ויעל אלהים מעל אברהם',
    'Onkelos Genesis 17:22': 'ושיצי למללא עמיה ואסתלק יקרא דיי מעלווהי דאברהם',
    'Targum Jonathan on Genesis 17:22': 'ופסיק מלמללא עמיה ואסתלק יקרא דיי מעלוי אברהם',
    'Genesis 18:33': 'וילך יהוה כאשר כלה לדבר אל אברהם ואברהם שב למקמו',
    'Genesis 2:2': 'ויכל אלהים ביום השביעי מלאכתו אשר עשה',
    'Exodus 22:2': 'אם זרחה השמש עליו דמים לו שלם ישלם אם אין לו ונמכר בגנבתו',
    'Ibn Ezra on Exodus 22:2': 'אם זרחה השמש שלם ישלם שב אל הכתוב למעלה כמו לעם נכרי כי הוא שב אל הפסוק',
    'Deuteronomy 32:8': 'בהנחל עליון גוים בהפרידו בני אדם יצב גבלת עמים למספר בני ישראל',
    # The real line shares only "אשר" (its heading "אשר הכינתי") and "כאשר" with it: function words,
    # no evidence (_FUNCTION_WORDS).
    'Ibn Ezra on Deuteronomy 32:8': 'בהנחל עליון גוים אמרו המפרשים על דור הפלגה שנפצה כל הארץ והטעם כמו אשר '
                                    'חלק ה אלהיך',
    'Genesis 42:2': 'ויאמר הנה שמעתי כי יש שבר במצרים רדו שמה ושברו לנו משם ונחיה ולא נמות',
    'Rashi on Genesis 42:2': 'רדו שמה ולא אמר לכו רמז למאתים ועשר שנים שנשתעבדו למצרים כמנין רדו',
    'Deuteronomy 6:3': 'ושמעת ישראל ושמרת לעשות אשר ייטב לך ואשר תרבון מאד',
    'Genesis 6:3': 'ויאמר יהוה לא ידון רוחי באדם לעלם',
}


def _tenth_review_fixtures():
    _eighth_review_fixtures()
    mock.patch.dict(VERSES, {**NINTH_REVIEW_VERSES, **TENTH_REVIEW_VERSES}).start()
    ibn_ezra = _commentary('Ibn Ezra on Exodus', 'Exodus')
    mock.patch.dict(COMMENTARIES, {
        **{title: _commentary(title, title.split()[-1]) for title in (
            'Onkelos Genesis', 'Onkelos Exodus', 'Onkelos Deuteronomy')},
        **{f'Targum Jonathan on {book}': _commentary(f'Targum Jonathan on {book}', book) for book in (
            'Genesis', 'Exodus', 'Deuteronomy', 'II Samuel')},
        'Rashi on Genesis': (NS(title='Rashi on Genesis', dependence='Commentary', base_text_titles=['Genesis'],
                                categories=['Tanakh', 'Rishonim on Tanakh', 'Rashi', 'Torah'],
                                collective_title='Rashi'),
                             _node(['Perek', 'Pasuk', 'Integer'], full_title='Rashi on Genesis')),
        'Ibn Ezra on Exodus': (NS(**{**vars(ibn_ezra[0]), 'collective_title': 'Ibn Ezra'}), ibn_ezra[1]),
        'Ibn Ezra on Deuteronomy': (NS(**{**vars(_commentary('Ibn Ezra on Deuteronomy', 'Deuteronomy')[0]),
                                        'collective_title': 'Ibn Ezra'}),
                                    _commentary('Ibn Ezra on Deuteronomy', 'Deuteronomy')[1]),
    }).start()
    mock.patch.dict(TARGUMIM, {'Genesis': ('Onkelos Genesis', 'Targum Jonathan on Genesis'),
                               'Exodus': ('Onkelos Exodus', 'Targum Jonathan on Exodus'),
                               'Deuteronomy': ('Onkelos Deuteronomy', 'Targum Jonathan on Deuteronomy'),
                               'II Samuel': ('Targum Jonathan on II Samuel',)}).start()
    siblings = {('Ibn Ezra', 'Deuteronomy'): ('Ibn Ezra on Deuteronomy',), ('Rashi', 'Genesis'): ('Rashi on Genesis',)}
    mock.patch.object(lb, '_sibling_commentaries',
                      lambda _authors, collective, book: siblings.get((collective, book), ())).start()


class TenthReviewTest(Fixtures, unittest.TestCase):
    """The tenth review: the Targum the writer names, addresses listed together, "כאשר אפרש", the sentence's end."""

    relative = FifthReviewTest.relative
    records = ThirdReviewTest.records

    def setUp(self):
        super().setUp()
        _tenth_review_fixtures()

    def at(self, text, anchor, context, occurrence=0):
        name, *numbers = anchor.split()
        rr = citation(text, anchor, [('RELATIVE', name)] + [('NUMBERED', n) for n in numbers], failed=True,
                      occurrence=occurrence)
        found = lb.tanakh_relative_ref(rr, text, *rr.raw_entity.span.range, factory(context), factory)
        return None if found is None else (found[0].normal(), found[2].normal())

    def targum(self, text, verse):
        at = text.index('(')
        found = lb.targum_quote_ref(factory(verse), text, at, text.index(')', at) + 1, factory)
        return None if found is None else found.normal()

    def test_the_targums_word_with_a_prefix_letter(self):
        # Netinah LaGer 165, the line itself: Onkelos has "למדינחא", the writer "ת' מדינחא".
        text = ('<b>מקדם, מקדמיתא.</b> ולא ת\' ממדינתא כמ"ש רש"י, יפן כי אררט היה מצפון לבבל, וכן על קדמת אשור '
                '(לעיל ב\' י"ד) ת\' מדינחא, ועל קדמת עדן (שם ד\' ט"ז) ת\' דמלקדמין, וכן בכמה מקומות שנה מפני הלחץ.')
        context = 'Gur Aryeh on Bereishit 11:2:1'
        self.assertEqual(self.relative(text, 'לעיל ב\' י"ד', context), ('Onkelos Genesis 2:14', 'Genesis 2:14'))
        # A letter the writer adds is no difference either ("ולמדינחא"); "אונקלס" names Onkelos too.
        for lead in ("ת' ולמדינחא", 'אונקלס מדינחא'):
            with self.subTest(lead=lead):
                self.assertEqual(self.relative(text.replace("ת' מדינחא", lead), 'לעיל ב\' י"ד', context),
                                 ('Onkelos Genesis 2:14', 'Genesis 2:14'))
        # One letter exchanged ("ומדינחא"), a word neither Targum has, or no name: the verse.
        for lead in ("ת' ומדינחא", "ת' מערבא", 'מדינחא'):
            with self.subTest(lead=lead):
                self.assertEqual(self.relative(text.replace("ת' מדינחא", lead), 'לעיל ב\' י"ד', context),
                                 ('Genesis 2:14', 'Genesis 2:14'))

    def test_jonathan_by_his_initials(self):
        # Yahel Ohr 20058: "ותיוב"ע" and the words Jonathan has there.
        text = 'כמש"כ, והוציאו אותו אל זקני עירו ואל שער מקומו (דבר\' כא יט) ותיוב"ע "לִתְרַע בֵית דִינא דִבְאַתְרֵיה":'
        for name in ('ותיוב"ע', 'ויוב"ע', 'תיב"ע', 'בתיב"ע', 'וכתיב"ע', 'ות"י', 'יב"ע', 'ותרגום יונתן'):
            with self.subTest(name=name):
                self.assertEqual(self.targum(text.replace('ותיוב"ע', name), 'Deuteronomy 21:19'),
                                 'Targum Jonathan on Deuteronomy 21:19')
        # Unnamed, the Targum holding more of the quotation: Onkelos has only "לתרע".
        self.assertEqual(self.targum(text.replace('ותיוב"ע', 'ותרגום'), 'Deuteronomy 21:19'),
                         'Targum Jonathan on Deuteronomy 21:19')
        self.assertEqual(self.targum(text.replace('ותיוב"ע', 'ותרגום').replace(' דִינא דִבְאַתְרֵיה', ''),
                                     'Deuteronomy 21:19'), 'Onkelos Deuteronomy 21:19')
        # Not initials: "הראב"ע" is Ibn Ezra, "בכת"י" a manuscript.
        for word in ('הראב"ע', 'שב"ע', 'בכת"י'):
            with self.subTest(word=word):
                self.assertIsNone(lb._JONATHAN_TARGUM_RE.fullmatch(word))
        self.assertIsNone(self.targum(text.replace('ותיוב"ע', 'הראב"ע'), 'Deuteronomy 21:19'))

    def test_a_common_word_quoted_as_the_targums(self):
        # Karnei Ohr 696: "בתרגום "חלף"", a word Hebrew Tanakh has five times.
        text = 'וכן ואת עמשא שם אבשלום תחת יואב (שמ"ב יז כה) בתרגום "חלף", ומזה תבין'
        self.assertEqual(self.targum(text, 'II Samuel 17:25'), 'Targum Jonathan on II Samuel 17:25')
        # Quoted, but not as the Targum's: the name further than three words, or no name.
        self.assertIsNone(self.targum(text.replace('בתרגום "חלף"', 'בתרגום יש מלה אחרת "חלף"'), 'II Samuel 17:25'))
        self.assertIsNone(self.targum(text.replace('בתרגום "חלף"', 'ואמר "חלף"'), 'II Samuel 17:25'))
        # While the address is still to be proven, a common word proves nothing.
        at = text.index('(')
        self.assertIsNone(lb.targum_quote_ref(factory('II Samuel 17:25'), text, at, text.index(')') + 1, factory,
                                              address_proven=False))
        # Two letters ("ית", Jonathan's "וית" with a prefix) tell nothing, quoted as the Targum's or not.
        self.assertIsNone(self.targum(text.replace('"חלף"', '"ית"'), 'II Samuel 17:25'))

    def test_the_targums_spelling_is_not_the_verses(self):
        # Karnei Ohr 1256: Onkelos's "ושלחו" against the verse's "וישלחו" (one skeleton).
        text = ('פה ת"א "ואלויאו", ואצל רבקה "וישלחו את רבקה" (למטה כד נט) תרגם עפ"י הפשוט "ושלחו" נראה כי '
                'הכא הוא מוכרח')
        context = 'Gur Aryeh on Bereishit 12:20:1'
        self.assertEqual(self.relative(text, 'למטה כד נט', context), ('Onkelos Genesis 24:59', 'Genesis 24:59'))
        # The verse's own spelling quoted is the verse.
        self.assertEqual(self.relative(text.replace('"ושלחו"', '"וישלחו"'), 'למטה כד נט', context),
                         ('Genesis 24:59', 'Genesis 24:59'))

    def test_identical_targumim_and_the_name_that_chooses(self):
        # Netinah LaGer 743: both Targumim read "ואמר אבא".
        text = 'כמו "ויאמר אבי" (לעיל כ"ז י"ח) ת\' "ואמר אבא" יקום אבי'
        context = 'Gur Aryeh on Bereishit 41:51:1'
        self.assertEqual(self.relative(text, 'לעיל כ"ז י"ח', context), ('Onkelos Genesis 27:18', 'Genesis 27:18'))
        for name in ('תרגום יונתן', 'תרגום יוב"ע', 'ותיוב"ע', 'ת"י'):
            with self.subTest(name=name):
                self.assertEqual(self.relative(text.replace("ת' \"ואמר", f'{name} "ואמר'), 'לעיל כ"ז י"ח', context),
                                 ('Targum Jonathan on Genesis 27:18', 'Genesis 27:18'))
        # The Jerusalem Targum is not linked, and its words are not Onkelos's: the verse.
        self.assertEqual(self.relative(text.replace("ת' \"ואמר", 'תרגום ירושלמי "ואמר'), 'לעיל כ"ז י"ח', context),
                         ('Genesis 27:18', 'Genesis 27:18'))

    def test_four_addresses_of_one_line(self):
        # Gur Aryeh on Genesis 24:62 (1145): two "תרגום של", then two "כתיב".
        text = ('<b>ושם היה אותו הבאר וכו\'.</b> לפי שתרגום של "בין קדש ובין שור" (לעיל כ, א) ותרגום של "בין קדש '
                'ובין ברד" (לעיל טז, יד) בשניהם \'בין חגר ובין רקם\', ובאחד מהם כתיב (לעיל כ, א) "ארצה הנגב בין קדש '
                'ובין שור", ובמקום אחר כתיב (לעיל טז, יד) "הנה בין קדש ובין ברד", שהבאר היה בין קדש ובין ברד')
        context = 'Gur Aryeh on Bereishit 24:62:1'
        self.assertEqual([self.at(text, 'לעיל כ, א', context), self.at(text, 'לעיל טז, יד', context),
                          self.at(text, 'לעיל כ, א', context, 1), self.at(text, 'לעיל טז, יד', context, 1)],
                         [('Onkelos Genesis 20:1', 'Genesis 20:1'), ('Onkelos Genesis 16:14', 'Genesis 16:14'),
                          ('Genesis 20:1', 'Genesis 20:1'), ('Genesis 16:14', 'Genesis 16:14')])
        # Jonathan named: his.
        self.assertEqual(self.at(text.replace('לפי שתרגום של', 'לפי שת"י של'), 'לעיל כ, א', context),
                         ('Targum Jonathan on Genesis 20:1', 'Genesis 20:1'))
        # The name must govern the address: "תרגום" with a word of prose between is not the address's.
        self.assertEqual(self.at(text.replace('לפי שתרגום של', 'לפי שתרגום אמר'), 'לעיל כ, א', context),
                         ('Genesis 20:1', 'Genesis 20:1'))
        # Named alone, without words of the verse or of the Targum, it proves no address.
        self.assertIsNone(self.at('ותרגום של (לעיל כ, א) ועוד', 'לעיל כ, א', context))
        # No Targum is the work at the address after "ת'" alone (four hundred) or a lone "יונתן".
        for lead in ("והיו ת'", 'ויאמר יונתן'):
            with self.subTest(lead=lead):
                self.assertIsNone(self.targum(f'{lead} (לעיל כ, א) ועוד', 'Genesis 20:1'))
        self.assertEqual(self.targum('ות"א של (לעיל כ, א) ועוד', 'Genesis 20:1'), 'Onkelos Genesis 20:1')
        # A quotation longer than the words read for a name still leaves the name governing the address.
        long = 'ותרגום של "ויסע משם אברהם ארצה הנגב וישב בין קדש ובין שור ויגר בגרר" (לעיל כ, א) ועוד'
        self.assertEqual(self.targum(long, 'Genesis 20:1'), 'Onkelos Genesis 20:1')

    def test_two_addresses_listed_then_their_targumim(self):
        # Netinah LaGer 371: two verses, then both Targumim in order.
        text = ('וכן "ויכל לדבר אתו" (לעיל י"ז כ"ב) "כאשר כלה לדבר" (שם י"ח ל"ג) ת\' "ושיצי למללא, כד שיצי '
                'למללא" יען כי')
        context = 'Gur Aryeh on Bereishit 24:19:1'
        self.assertEqual(self.relative(text, 'לעיל י"ז כ"ב', context), ('Onkelos Genesis 17:22', 'Genesis 17:22'))
        # Every word beside the first address Hebrew Tanakh has: the listed words alone decide.
        self.assertEqual(self.relative(text.replace('וכן "ויכל', '"ויכל'), 'לעיל י"ז כ"ב', context),
                         ('Onkelos Genesis 17:22', 'Genesis 17:22'))
        # Without a Targum named, with more than a quotation between the addresses (a word that is
        # no Targum's name before "של"), or after the second address's sentence ends: the verse.
        for listed in (text.replace("ת' \"ושיצי", "ח' \"ושיצי"),
                       text.replace('"כאשר כלה לדבר" (שם', '"כאשר כלה לדבר" ועוד דבר (שם'),
                       text.replace('"כאשר כלה לדבר" (שם', 'ופירוש של "כאשר כלה לדבר" (שם'),
                       text.replace('ל"ג) ת\'', 'ל"ג). ת\'')):
            with self.subTest(listed=listed):
                self.assertEqual(self.relative(listed, 'לעיל י"ז כ"ב', context), ('Genesis 17:22', 'Genesis 17:22'))
        # The line itself: "מתורגם" earlier in the sentence names the Targum.
        line = ('ולכן "ויכל אלהים ביום השביעי" מתורגם "ושיצי" וכן "ויכל לדבר אתו" (לעיל י"ז כ"ב) "כאשר כלה לדבר" '
                '(שם י"ח ל"ג) ח\' "ושיצי למללא, כד שיצי למללא" וכן')
        self.assertEqual(self.relative(line, 'לעיל י"ז כ"ב', context), ('Onkelos Genesis 17:22', 'Genesis 17:22'))

    def test_the_name_that_governs_decides(self):
        # The independent review of this round. Onkelos named: his, whatever the prose shares with
        # Jonathan ("חכמי" / "חכימי"); unnamed, the quotation alone is compared.
        for lead in ('ות"א "ויפקון יתיה"', 'ותרגום "ויפקון יתיה"'):
            with self.subTest(lead=lead):
                self.assertEqual(self.targum(f"{lead} כלומר לפני חכמי העיר (דבר' כא יט) ועוד", 'Deuteronomy 21:19'),
                                 'Onkelos Deuteronomy 21:19')
        # A bare "ת'" (four hundred) or a general "מתרגמים"/"המתורגם" names no Targum at the address.
        context = 'Gur Aryeh on Bereishit 24:62:1'
        for lead in ("והיו עמו ת'", 'ויש מתרגמים', 'בספר הכוזרי המתורגם על'):
            with self.subTest(lead=lead):
                self.assertEqual(self.at(f'{lead} "ויסע משם אברהם ארצה הנגב" (לעיל כ, א) ולא יותר', 'לעיל כ, א',
                                         context), ('Genesis 20:1', 'Genesis 20:1'))
        # A word quoted as the Targum's before the address may be of another verse: only after it counts.
        with mock.patch.dict(VERSES, {'Isaiah 66:6': 'ואמר ואמר ואמר ואמר ואמר'}):
            self.assertEqual(self.at('ת"א "ואמר" ולא "ומליל", שאינו כמו "ויאמר אבי ויאמר הנני" (לעיל כ"ז י"ח) שהוא '
                                     'דיבור', 'לעיל כ"ז י"ח', 'Gur Aryeh on Bereishit 41:51:1'),
                             ('Genesis 27:18', 'Genesis 27:18'))
        # The Jerusalem Targum compared, further from the address than Onkelos: Onkelos.
        for text in ('ותרגום ירושלמי מפרש בענין אחר, אבל ת"א "ונטל מתמן אברהם" (לעיל כ, א) כפשוטו',
                     'ויסע משם אברהם (לעיל כ, א) ת"א ונטל, ותרגום ירושלמי אחרת'):
            with self.subTest(text=text):
                self.assertEqual(self.at(text, 'לעיל כ, א', context), ('Onkelos Genesis 20:1', 'Genesis 20:1'))

    def test_the_name_that_governs_decides_more(self):
        context = 'Gur Aryeh on Bereishit 24:62:1'
        # Onkelos named, and only Jonathan holds the words: no Targum is shown.
        self.assertIsNone(self.targum('ות"א "חכימי קרתא" (דבר\' כא יט) ועוד', 'Deuteronomy 21:19'))
        # "ירושלמי" after a word that names no Targum ("בגמרא") designates nothing.
        self.assertEqual(self.at('בגמרא ירושלמי "ויסע משם אברהם" (לעיל כ, א) ות\' "ונטל מתמן" ועוד', 'לעיל כ, א',
                                 context), ('Onkelos Genesis 20:1', 'Genesis 20:1'))
        # Jonathan named at the address before a quotation longer than the words read for names.
        long = 'ות"י של "ויסע משם אברהם ארצה הנגב וישב בין קדש ובין שור ויגר בגרר" (לעיל כ, א) ועוד'
        self.assertEqual(self.targum(long, 'Genesis 20:1'), 'Targum Jonathan on Genesis 20:1')
        # A name five words after the address does not make the next quotation the Targum's.
        self.assertIsNone(self.targum('תחת יואב (שמ"ב יז כה) ועוד דבר אחר כאן בתרגום "חלף"', 'II Samuel 17:25'))

    def test_a_run_of_the_verses_own_words_is_no_targum(self):
        # Onkelos's "אלהים מלאכתו" joins two words of the verse; Hebrew Tanakh never has them side by side.
        with mock.patch.dict(VERSES, {'Onkelos Genesis 2:2': 'ושיצי אלהים מלאכתו ביום שביעאה'}):
            self.assertIsNone(self.relative('ות"א כמו שכתוב (לעיל ב, ב) אלהים מלאכתו ועוד', 'לעיל ב, ב',
                                            'Gur Aryeh on Bereishit 24:19:1'))

    def test_his_promise_as_a_comparison(self):
        # Ibn Ezra on Exodus 21:8 (1513): "(למטה כב ב) כאשר אפרש".
        text = 'ואל תתמה בעבור מרחק לעם נכרי מזה הפסוק כי כמוהו שלם ישלם (למטה כב ב) כאשר אפרש, אמר הגאון'
        context = 'Ibn Ezra on Exodus 21:8:1'
        for promise in ('כאשר אפרש', 'כמו שאפרש', 'וכאשר אבארנו'):
            with self.subTest(promise=promise):
                self.assertEqual(self.relative(text.replace('כאשר אפרש', promise), 'למטה כב ב', context),
                                 ('Ibn Ezra on Exodus 22:2', 'Exodus 22:2'))
        for other in ('כאשר אמר', 'כאשר אפרש בפרשת משפטים', 'כמו אפרש'):
            with self.subTest(other=other):
                self.assertEqual(self.relative(text.replace('כאשר אפרש', other), 'למטה כב ב', context),
                                 ('Exodus 22:2', 'Exodus 22:2'))
        # Ibn Ezra on Exodus 23:20 (1716), a full address: his promise after the words he quotes,
        # and his commentary there opens with them (see EleventhReviewTest).
        text = '<b>אשר הכינתי.</b> לך כדרך בהנחל עליון גוים (דבר\' לב ח) כאשר אפרש:'
        at = text.index('(')
        verse = factory('Deuteronomy 32:8')
        before, after, _lead = lb._adjoining_words(text, at, text.index(')') + 1)
        self.assertEqual(lb._citation_attribution(text, at, verse, before, after, [], close_end=text.index(')') + 1),
                         'promise-after')
        shown = lb.alias_attributed_ref(factory('Deuteronomy 32:8'), text, at, text.index(')') + 1,
                                        factory('Ibn Ezra on Exodus 23:20:4'), factory)
        self.assertEqual(shown.normal(), 'Ibn Ezra on Deuteronomy 32:8')

    def test_a_sentence_ends_at_a_question_or_an_exclamation(self):
        # Siftei Chakhamim 2015: "כדפריש' על רדו שמה (לעיל מב ב) עיי"ש" shows Rashi only with his words.
        text = 'דייק מדכתיב ל\' ירידה ולא כתיב לשון הליכה כדפריש\' על רדו שמה (לעיל מב ב) עיי"ש ואף על גב'
        context = 'Siftei Chakhamim, Genesis 43:20:1'
        self.assertIsNone(self.relative(text, 'לעיל מב ב', context))
        self.assertEqual(self.relative(text.replace(') עיי"ש', ') ועשר שנים'), 'לעיל מב ב', context),
                         ('Rashi on Genesis 42:2', 'Genesis 42:2'))
        for mark in ('?', '!', '.'):
            with self.subTest(mark=mark):
                self.assertIsNone(self.relative(text.replace(') עיי"ש', f'){mark} ועשר שנים'), 'לעיל מב ב', context))

    def test_the_alias_paths_words_end_with_the_sentence(self):
        # "וכן כתב (דבר' ו ג)." hands the verse to a writer; the next sentence's quotation does not undo it.
        pick = lambda line: lb.exact_alias_ref(citation(
            line, "דבר' ו ג", [('NAMED', "דבר'"), ('NUMBERED', 'ו'), ('NUMBERED', 'ג')],
            refs=[factory('Genesis 6:3'), factory('Deuteronomy 6:3')]), line, factory('Gur Aryeh on Devarim 1:1:1'),
            factory)
        self.assertIsNone(pick("וכן כתב (דבר' ו ג). ועוד דבר."))
        self.assertIsNone(pick("וכן כתב (דבר' ו ג). ושמעת ישראל ושמרת לעשות."))
        self.assertEqual(pick("וכן כתב (דבר' ו ג) ושמעת ישראל ושמרת לעשות.").normal(), 'Deuteronomy 6:3')
        # A colon opens the quotation, as before.
        self.assertEqual(pick("וכן כתב (דבר' ו ג): ושמעת ישראל ושמרת לעשות.").normal(), 'Deuteronomy 6:3')



ELEVENTH_REVIEW_VERSES = {
    'Esther 1:16': 'ויאמר ממוכן לפני המלך והשרים לא על המלך לבדו עותה ושתי המלכה',
    'Aramaic Targum to Esther 1:16': 'ואמר ממוכן הוא המן בר בריה דאגג רשיעא קדם מלכא ורברבניא',
    'Targum Sheni on Esther 1:16': 'ואמר ממוכן דהוא דניאל ולמה מיתקרי שמיה ממוכן',
    'Genesis 21:26': 'ויאמר אבימלך לא ידעתי מי עשה את הדבר הזה וגם אתה לא הגדת לי וגם אנכי לא שמעתי בלתי היום',
    'Onkelos Genesis 21:26': 'ואמר אבימלך לא ידעית מאן עבד ית פתגמא הדין ואף את לא חוית לי ואף אנא לא שמעית '
                             'אלהין יומא דין',
    'Deuteronomy 16:22': 'ולא תקים לך מצבה אשר שנא יהוה אלהיך',
    'Ibn Ezra on Deuteronomy 16:22': 'ולא תקים לך מצבה לעבודה זרה והעד אשר שנא רק מצבה שלא לעבודה זרה איננה אסורה '
                                     'והעד הנאמן בפרשת וישלח יעקב',
    'Deuteronomy 14:21': 'לא תאכלו כל נבלה לגר אשר בשעריך תתננה ואכלה או מכר לנכרי כי עם קדוש אתה ליהוה אלהיך '
                         'לא תבשל גדי בחלב אמו',
    'Ibn Ezra on Deuteronomy 14:21': 'לא תאכלו כל נבילה מהעוף ומהבהמה לגר אשר בשעריך דאינו מתיהד כאשר פירשתי או מכור '
                                     'לנכרי שאיננו דר בארצך וטעם הסמך לא תבשל גדי כי הוא בשר וכבר פירשתיו',
}


class EleventhReviewTest(Fixtures, unittest.TestCase):
    """The eleventh review: Targum Sheni, a Targum named between two addresses, the words of a promise."""

    relative = FifthReviewTest.relative
    at = TenthReviewTest.at
    targum = TenthReviewTest.targum

    def setUp(self):
        super().setUp()
        _tenth_review_fixtures()
        mock.patch.dict(VERSES, ELEVENTH_REVIEW_VERSES).start()
        mock.patch.dict(BOOK_CATEGORY, {'Esther': 'Writings'}).start()
        mock.patch.dict(CHAPTER_COUNT, {'Esther': 10}).start()
        mock.patch.dict(COMMENTARIES, {title: _commentary(title, 'Esther') for title in (
            'Aramaic Targum to Esther', 'Targum Sheni on Esther')}).start()
        mock.patch.dict(TARGUMIM, {'Esther': ('Aramaic Targum to Esther', 'Targum Sheni on Esther')}).start()

    def shown(self, text, anchor, verse, source):
        at = text.index(anchor) - 1
        found = lb.alias_attributed_ref(factory(verse), text, at, at + len(anchor) + 2, factory(source), factory)
        return None if found is None else found.normal()

    def test_targum_sheni_when_named_or_alone_quoted(self):
        # Ohr Chadash 333: "בתרגום שלנו ... "ויאמר ממוכן", "הוא המן"" is the Targum beside the verse.
        line = 'וכך מוכח בתרגום שלנו, שאמר (להלן פסוק טז) "ויאמר ממוכן", "הוא המן". ותרגם אחר כך'
        self.assertEqual(self.targum(line, 'Esther 1:16'), 'Aramaic Targum to Esther 1:16')
        # The review's line: "בתרגום שני" quoting Daniel is Targum Sheni, though "ואמר" is both's.
        daniel = 'ויאמר ממוכן (להלן פסוק טז) בתרגום שני "ואמר ממוכן דהוא דניאל".'
        self.assertEqual(self.targum(daniel, 'Esther 1:16'), 'Targum Sheni on Esther 1:16')
        # Unnamed, the Targum holding more of the quotation; named, never the other's words.
        self.assertEqual(self.targum(daniel.replace('בתרגום שני', 'בתרגום'), 'Esther 1:16'),
                         'Targum Sheni on Esther 1:16')
        self.assertIsNone(self.targum(daniel.replace('ואמר ממוכן דהוא דניאל', 'ממוכן הוא המן'), 'Esther 1:16'))
        # Named as the work at the address, without words: Targum Sheni; "תרגום" alone, the first.
        self.assertEqual(self.targum('ותרגום שני על "ויאמר ממוכן" (להלן פסוק טז) מאריך', 'Esther 1:16'),
                         'Targum Sheni on Esther 1:16')
        self.assertEqual(self.targum('ותרגום על "ויאמר ממוכן" (להלן פסוק טז) מאריך', 'Esther 1:16'),
                         'Aramaic Targum to Esther 1:16')

    def test_second_is_targum_sheni_only_where_there_is_one(self):
        # "ותרגם השני", "תרגום שני המקראות": the second verse, two verses; Genesis has no Targum Sheni.
        context = 'Gur Aryeh on Bereishit 24:62:1'
        for text in ('וכן הראשון תרגם "ונטל", ותרגם השני (לעיל כ, א) "ונטל מתמן אברהם" ועוד',
                     'ותרגום שני המקראות "בין רקם ובין חגרא" (לעיל כ, א) ועוד',
                     'ותרגום שני הפסוקים שוה (לעיל כ, א) "בין רקם ובין חגרא" ועוד'):
            with self.subTest(text=text):
                self.assertEqual(self.at(text, 'לעיל כ, א', context), ('Onkelos Genesis 20:1', 'Genesis 20:1'))

    def test_the_catalog_tags_targum_sheni_in_lower_case(self):
        import sys
        indices = {
            'Targum': [NS(title='Aramaic Targum to Esther', base_text_titles=['Esther']),
                       NS(title='Targum Neofiti', base_text_titles=['Genesis', 'Esther'])],
            'targum': [NS(title='Targum Sheni on Esther', base_text_titles=['Esther'])]}
        model = types.ModuleType('sefaria.model')
        model.library = NS(get_dependant_indices=lambda book, dependence_type, full_records: indices[dependence_type])
        model.Term = lambda: NS(load=lambda query: NS(get_titles=lambda lang: {
            'Aramaic Targum': ['תרגום'], 'Targum Sheni': ['תרגום שני']}[query['name']]))
        indices['Commentary'] = []
        for index in indices['Targum'] + indices['targum']:
            index.collective_title = 'Targum Sheni' if 'Sheni' in index.title else 'Aramaic Targum'
        with mock.patch.dict(sys.modules, {'sefaria': types.ModuleType('sefaria'), 'sefaria.model': model}):
            self.assertEqual(TARGUM_TITLES('Esther'),
                             ('Aramaic Targum to Esther', 'Targum Sheni on Esther'))
            # Its name names it in the alias path too ("וכן כתב תרגום שני (...)").
            self.assertEqual(lb._commentaries_named.__wrapped__('Esther'),
                             {'תרגום': ('Aramaic Targum to Esther',), 'תרגום שני': ('Targum Sheni on Esther',)})

    def test_a_targum_named_before_the_second_address_is_the_seconds(self):
        # Gur Aryeh 1145, the first attributed to Scripture: the Targum is only the second address's.
        context = 'Gur Aryeh on Bereishit 24:62:1'
        line = ('במקרא כתוב "בין קדש ובין שור" (לעיל כ, א) ותרגום של "בין קדש ובין ברד" (לעיל טז, יד) תרגומו "בין '
                'רקם ובין חגרא", ובאחד מהם כתיב (לעיל כ, א) "ארצה הנגב בין קדש ובין שור"')
        self.assertEqual([self.at(line, 'לעיל כ, א', context), self.at(line, 'לעיל טז, יד', context),
                          self.at(line, 'לעיל כ, א', context, 1)],
                         [('Genesis 20:1', 'Genesis 20:1'), ('Onkelos Genesis 16:14', 'Genesis 16:14'),
                          ('Genesis 20:1', 'Genesis 20:1')])
        # "בשניהם": the writer gives the words to both (the line itself, both named: see TenthReviewTest).
        both = line.replace('במקרא כתוב', 'ותרגום של').replace('תרגומו "בין', 'בשניהם "בין')
        self.assertEqual(self.at(both, 'לעיל כ, א', context), ('Onkelos Genesis 20:1', 'Genesis 20:1'))
        self.assertEqual(lb._listed_tail(both, both.index(')') + 1)[0][:5], ['בשניהם', 'בין', 'רקם', 'ובין', 'חגרא'])
        self.assertEqual(lb._listed_tail(line, line.index(')') + 1), ((), ()))
        # Two quotations after the second, matched in order, though a Targum is named before it; not
        # for an address the writer gives to Scripture ("במקרא כתוב").
        two = line.replace('תרגומו "בין רקם ובין חגרא"', 'תרגומו "בין רקם ובין חגרא, הא היא בין רקם ובין חגרא"')
        self.assertEqual(self.at(two, 'לעיל כ, א', context), ('Genesis 20:1', 'Genesis 20:1'))
        listed = two.replace('במקרא כתוב "בין', 'ועל "בין')
        self.assertEqual(self.at(listed, 'לעיל כ, א', context), ('Onkelos Genesis 20:1', 'Genesis 20:1'))

    def test_a_quotation_listed_after_two_addresses_goes_in_order(self):
        context = 'Gur Aryeh on Bereishit 24:19:1'
        text = ('וכן "ויכל לדבר אתו" (לעיל י"ז כ"ב) "כאשר כלה לדבר" (שם י"ח ל"ג) ת\' "ושיצי למללא, כד שיצי '
                'למללא" יען כי')
        self.assertEqual(lb._listed_tail(text, text.index(')') + 1)[0], ['ת', 'ושיצי', 'למללא'])
        # Two quotations in a row are matched in order too.
        for pair in ('"ושיצי למללא" "כד שיצי למללא"', '"ושיצי למללא" ו"כד שיצי למללא"',
                     '"ושיצי למללא" וכן "כד שיצי למללא"'):
            with self.subTest(pair=pair):
                listed = text.replace('"ושיצי למללא, כד שיצי למללא"', pair)
                self.assertEqual(self.relative(listed, 'לעיל י"ז כ"ב', context),
                                 ('Onkelos Genesis 17:22', 'Genesis 17:22'))
                self.assertEqual(lb._listed_tail(listed, listed.index(')') + 1)[0], ['ת', 'ושיצי', 'למללא'])
        # "בשניהם" after the Targum's name too.
        for both in ('ת"א בשניהם', 'ות"א בשניהם', 'ות"א בשתיהן'):
            with self.subTest(both=both):
                line = f'וכן "בין קדש ובין שור" (לעיל כ, א) "בין קדש ובין ברד" (לעיל טז, יד) {both} "בין רקם ובין חגרא"'
                self.assertEqual(self.at(line, 'לעיל כ, א', 'Gur Aryeh on Bereishit 24:62:1'),
                                 ('Onkelos Genesis 20:1', 'Genesis 20:1'))
        # One quotation after the second address is the second's alone, even in the first's words.
        for quote in ('"כד שיצי למללא"', '"ושיצי למללא עמיה"'):
            with self.subTest(quote=quote):
                one = text.replace('"ושיצי למללא, כד שיצי למללא"', quote)
                self.assertEqual(self.relative(one, 'לעיל י"ז כ"ב', context), ('Genesis 17:22', 'Genesis 17:22'))

    def test_scripture_set_against_the_targum_before_it(self):
        context = 'Gur Aryeh on Bereishit 24:62:1'
        # "ובמקרא כתוב" ends what was said of the Targum: the verse.
        for text in ('ותרגומו "חגרא", ובמקרא כתוב "בין קדש ובין ברד" (לעיל טז, יד) ועוד',
                     'ותרגום של "בין קדש ובין שור" (לעיל כ, א) "בין רקם ובין חגרא", ובמקרא כתוב "הנה בין קדש ובין '
                     'ברד" (לעיל טז, יד) ועוד',
                     'ות"א "חגרא" (לעיל כ, א) ועוד "בין קדש ובין ברד" (לעיל טז, יד) ועוד'):
            with self.subTest(text=text):
                self.assertEqual(self.at(text, 'לעיל טז, יד', context), ('Genesis 16:14', 'Genesis 16:14'))
        # Nor does a Targum named before it make a quotation after the address the Targum's.
        self.assertEqual(self.at('ותרגומו "רקם", ובמקרא כתוב "בין קדש ובין ברד" (לעיל טז, יד) "חגרא"', 'לעיל טז, יד',
                                 context), ('Genesis 16:14', 'Genesis 16:14'))
        # Without it, the Targum's word quoted in the sentence is this address's.
        self.assertEqual(self.at('ותרגומו "חגרא", "בין קדש ובין ברד" (לעיל טז, יד) ועוד', 'לעיל טז, יד', context),
                         ('Onkelos Genesis 16:14', 'Genesis 16:14'))
        # "שכתוב" ends the Targum's words before it, not its name: "ותרגם על מה שכתוב" and the words after.
        self.assertEqual(self.targum('ותרגם על מה שכתוב "בין קדש ובין ברד" (לעיל טז, יד) "בין רקם ובין חגרא"',
                                     'Genesis 16:14'), 'Onkelos Genesis 16:14')
        self.assertEqual(lb._after_scripture_contrast('ת"א "חגרא" ובמקרא כתוב "בין"'), 'כתוב "בין"')
        self.assertEqual(lb._after_scripture_contrast('ת"א "חגרא", ובאחד כתיב "בין"', scripture=True), 'ובאחד כתיב "בין"')
        self.assertEqual(lb._after_scripture_contrast('ת"א "חגרא", ובאחד כתיב "בין"'), 'ת"א "חגרא", ובאחד כתיב "בין"')
        # With no break between, Scripture's word is what the Targum renders: Onkelos, as before;
        # nor is "שבמקרא" ("that is in Scripture") set against it.
        for text, verse in (('ות"א "ונטל מתמן" על מה שכתוב (לעיל כ, א) ועוד', 'Genesis 20:1'),
                            ('ות"א "ונטל מתמן" על מה שכתוב "ויסע משם" (לעיל כ, א) ועוד', 'Genesis 20:1'),
                            ('ות"א "בארא דמלאך קימא" על מה שקרא לבאר באר (לעיל טז, יד) ועוד', 'Genesis 16:14'),
                            ('ותרגם אונקלוס "ויסע" שבמקרא (לעיל כ, א) "ונטל" ועוד', 'Genesis 20:1')):
            with self.subTest(text=text):
                anchor = 'לעיל כ, א' if verse == 'Genesis 20:1' else 'לעיל טז, יד'
                self.assertEqual(self.at(text, anchor, context), ('Onkelos ' + verse, verse))

    def test_the_word_after_his_targum(self):
        # Divrei David on Rashi 829: "ותרגום שלו אלהין", the Targum's word unquoted.
        text = 'האחד כמו רק כמ"ש בלתי היום (לעיל כ"א כ"ו) ותרגום שלו אלהין. והשני'
        context = 'Gur Aryeh on Bereishit 43:3:1'
        self.assertEqual(self.relative(text, 'לעיל כ"א כ"ו', context), ('Onkelos Genesis 21:26', 'Genesis 21:26'))
        # Not a Targum's name before "שלו", or a word the Targum lacks: the verse.
        for other in ('ופירוש שלו אלהין', 'ותרגום שלו אחרים', 'ותרגום אינו אלהין'):
            with self.subTest(other=other):
                self.assertEqual(self.relative(text.replace('ותרגום שלו אלהין', other), 'לעיל כ"א כ"ו', context),
                                 ('Genesis 21:26', 'Genesis 21:26'))

    def test_a_promise_needs_a_word_of_what_it_promises(self):
        # Ibn Ezra on Exodus 1716: he promises to explain the words he quotes, and his commentary on
        # Deuteronomy 32:8 opens with them; in any wording of the promise.
        line = '<b>אשר הכינתי.</b> לך כדרך בהנחל עליון גוים (דבר\' לב ח) כאשר אפרש:'
        source = 'Ibn Ezra on Exodus 23:20:4'
        for text in (line, line.replace('כאשר אפרש', 'ובמקומו אפרשנו'), line.replace('כאשר אפרש', 'ושם אפרשנו')):
            with self.subTest(text=text):
                self.assertEqual(self.shown(text, "דבר' לב ח", 'Deuteronomy 32:8', source),
                                 'Ibn Ezra on Deuteronomy 32:8')
        # "אשר"/"כאשר" alone decide nothing: without the quotation, with another subject, the verse;
        # and so with the quotation where no heading of his opens with it.
        hooks = '<b>אשר הכינתי.</b> מספר הקרסים אשר ביריעות המשכן (דבר\' לב ח) כאשר אפרש:'
        self.assertIsNone(self.shown(hooks, "דבר' לב ח", 'Deuteronomy 32:8', source))
        with mock.patch.dict(HEADINGS, {'Ibn Ezra on Deuteronomy 32:8': ('יצב',)}):
            self.assertIsNone(self.shown(line, "דבר' לב ח", 'Deuteronomy 32:8', source))
            # A word of the subject is evidence.
            self.assertEqual(self.shown(line.replace('לך כדרך', 'לך, כי גזר על דור הפלגה, כדרך'), "דבר' לב ח",
                                        'Deuteronomy 32:8', source), 'Ibn Ezra on Deuteronomy 32:8')
        # A heading longer than the quotation, or the quotation closed by "וגו'", is the same; one word
        # of the verse is no quotation of it.
        with mock.patch.dict(HEADINGS, {'Ibn Ezra on Deuteronomy 32:8': ('בהנחל עליון גוים בהפרידו',)}):
            self.assertEqual(self.shown(line, "דבר' לב ח", 'Deuteronomy 32:8', source),
                             'Ibn Ezra on Deuteronomy 32:8')
        self.assertEqual(self.shown(line.replace("גוים (דבר'", "גוים וגו' (דבר'"), "דבר' לב ח", 'Deuteronomy 32:8',
                                    source), 'Ibn Ezra on Deuteronomy 32:8')
        with mock.patch.dict(HEADINGS, {'Ibn Ezra on Deuteronomy 32:8': ('גוים',)}):
            self.assertIsNone(self.shown(line.replace('בהנחל עליון גוים', 'כמו גוים'), "דבר' לב ח",
                                         'Deuteronomy 32:8', source))
        # Only after the address: a promise before it ("כאשר אפרש בפ' ...") needs the evidence.
        before = '<b>אשר הכינתי.</b> לך כאשר אפרש בפ\' בהנחל עליון גוים (דבר\' לב ח):'
        self.assertIsNone(self.shown(before, "דבר' לב ח", 'Deuteronomy 32:8', source))
        for word in ('אשר', 'כאשר', 'וכאשר', 'אפרשנו', 'ובמקומו', 'ובגעתי', 'מקומו', 'שפירשתי'):
            with self.subTest(word=word):
                self.assertTrue(lb._says_nothing_of_topic(word))
        for word in ('מצבה', 'הבשר', 'גדי', 'הפלגה', 'אשור', 'היום', 'היכל'):
            with self.subTest(word=word):
                self.assertFalse(lb._says_nothing_of_topic(word))

    def test_a_promise_after_a_comma_and_on_reaching_its_place(self):
        # Ibn Ezra on Genesis 1239: ""לא תקים לך מצבה אשר שנא" (דבר' טז כב), ובגעתי אל מקומו אפרשנו".
        line = ('ורבים יתמהו איך הקים יעקב מצבה והנה שכחו כי י"ב מצבות הקים משה והכתוב לא אסר לשום מצבה לשם, רק אמר '
                '"לא תקים לך מצבה אשר שנא" (דבר\' טז כב), ובגעתי אל מקומו אפרשנו:')
        source = 'Ibn Ezra on Genesis 28:17:1'
        for text in (line, line.replace('), ובגעתי', ') ובגעתי')):
            with self.subTest(text=text):
                self.assertEqual(self.shown(text, "דבר' טז כב", 'Deuteronomy 16:22', source),
                                 'Ibn Ezra on Deuteronomy 16:22')
        # Its subject replaced: the verse.
        other = line.replace('ורבים יתמהו איך הקים יעקב מצבה והנה שכחו כי י"ב מצבות הקים משה והכתוב לא אסר לשום '
                             'מצבה לשם', 'ורבים יתמהו על מספר הקרסים ביריעות')
        self.assertIsNone(self.shown(other, "דבר' טז כב", 'Deuteronomy 16:22', source))
        at = line.index('(')
        self.assertTrue(lb._promises_after(line, at, line.index(')') + 1))
        for tail in ('), ובגעתי אל מקומו נלך:', '), ובגעתי אל ביתו אפרשנו:'):
            with self.subTest(tail=tail):
                text = line.replace('), ובגעתי אל מקומו אפרשנו:', tail)
                self.assertFalse(lb._promises_after(text, at, text.index(')') + 1))

    def test_a_word_in_its_base_form(self):
        # Ibn Ezra's short commentary 1094: "עם הבשר" against his "כי הוא בשר" on Deuteronomy 14:21.
        line = ('וכל זה למה הוצרכה בעבור שהוא דבק עם ראשית בכורי אדמתך, והלא קראו במשנה תורה שהוא דבק עם הבשר, '
                'בפ\' לא תאכלו כל נבלה (דבר\' יד כא) ובמקומו אפרשנו:')
        source = 'Ibn Ezra on Exodus 23:19:1'
        self.assertEqual(self.shown(line, "דבר' יד כא", 'Deuteronomy 14:21', source), 'Ibn Ezra on Deuteronomy 14:21')
        self.assertIsNone(self.shown(line.replace('עם הבשר', 'עם הכבש'), "דבר' יד כא", 'Deuteronomy 14:21', source))
        for word, form in (('הבשר', 'בשר'), ('והבשר', 'בשר'), ('הנה', 'הנה'), ('בשר', 'בשר')):
            with self.subTest(word=word):
                self.assertEqual(lb._evidence_form(lb._skeleton_word(word)), form)


if __name__ == '__main__':
    unittest.main()
