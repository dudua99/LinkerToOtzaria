"""An abbreviation that is also a number, or that two families of printed addresses read differently."""
import re
import time
import unittest
from unittest import mock

import test_printed_address_bavli as pages
import test_printed_tanakh_address as verses
from test_recovery_evidence import NS, lb

CHAPTERS = {'Isaiah': 66, 'Genesis': 50, 'Psalms': 150, 'Jeremiah': 52, 'I Samuel': 31, 'II Kings': 25, 'I Kings': 22}


class Ref:
    """Any verse of these books, any page the page fixtures have, any siman and se'if of a code."""
    index_node = None

    def __new__(cls, name):
        if re.fullmatch(r'\w[\w ]* \d+[ab]?(?:-\d+[ab]?)?', name) and name.rsplit(' ', 1)[0] not in CHAPTERS:
            return pages.PageRef(name)
        return super().__new__(cls)

    def __init__(self, name):
        match = re.fullmatch(r'(.+) (\d+)(?::(\d+))?(?:-(\d+))?', name)
        if match is None or int(match[4] or match[2] if not match[3] else match[2]) > CHAPTERS.get(match[1], 9999):
            raise ValueError(name)
        if match[1] in CHAPTERS and int(match[3] or 1) > 31:
            raise ValueError(name)
        self.name = name
        self.index = NS(title=match[1], categories=['Tanakh' if match[1] in CHAPTERS else 'Halakhah'], dependence=None,
                        base_text_titles=[], primary_category='Tanakh')
        self.sections = [int(n) for n in match.group(2, 3) if n]
        self.toSections = [*self.sections[:-1], int(match[4] or self.sections[-1])]

    def normal(self):
        return self.name


def _words(normal):
    try:
        return verses._words(normal)
    except ValueError:
        return ()


class CollisionTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        for name, value in (
                ('target_has_text', lambda _ref: True), ('_bavli_chapter_books', lambda: pages.BOOKS),
                ('_book_chapters', lambda title: pages.CHAPTERS.get(title, ())), ('_pa_bavli_quoted', lambda *_: 0),
                ('_tanakh_ref_words', _words), ('_hebrew_ref_words', _words),
                ('_tanakh_skeleton_index', verses._index), ('_pa_tanakh_portions', lambda: verses.PORTIONS)):
            mock.patch.object(lb, name, value).start()

    def cites(self, text, read=lb.printed_address_citations):
        return [(text[s:e], ref.normal()) for s, e, ref in read(text, (), Ref)]

    def check(self, *cases, read=lb.printed_address_citations):
        for text, *expected in cases:
            with self.subTest(text=text):
                self.assertEqual([target for _, target in self.cites(text, read)], expected)

    def test_forty_two_is_not_kings_after_forty_one(self):
        self.check(
            ('שנאמר (ישעיה מ"א, י; מ"ב, ג)', 'Isaiah 41:10', 'Isaiah 42:3'),
            ('דכתיב (בראשית מ"א א, מ"ב א)', 'Genesis 41:1', 'Genesis 42:1'),
            ('שנאמר (ישעיה ה, ב; מ"ב, ג)', 'Isaiah 5:2'),  # either
            ('שנאמר (ש"א ב, ג; מ"ב ג, ד)', 'I Samuel 2:3', 'II Kings 3:4'))

    def test_seventy_four_and_two_hundred_are_not_words(self):
        self.check(
            ('(תהלים ע"ג, א; ע"ד, ב)', 'Psalms 73:1', 'Psalms 74:2'),
            ('ועיין בש"ע (או"ח סי\' ע"ג ס"ב, ע"ד ס"א)',), ('ועיין בשו"ע (יו"ד סי\' קצ"ט ס"א, ר\' ס"ב)',),
            ('ציין (ע"ד המג"א בסק"ט) בשם',),
            ('(ע"ד בראשית א, ב)', 'Genesis 1:2'), ('(ר\' ישעיה א, ב)', 'Isaiah 1:2'))
        self.check(('בתהלים (ע"ד, ב ג)', 'Psalms 74:2', 'Psalms 74:3'), ('בישעיה (ר\' יז, ה)', 'Isaiah 17:5'),
                   read=lb.tanakh_name_before_citations)

    def test_psalm_seventy_seven_or_the_tractate(self):
        self.check(('(תהלים ע"ו, ב; ע"ז, יט)', 'Psalms 76:2'))

    def test_the_taz_and_the_shakh_or_simanim(self):
        self.check(('בשו"ע או"ח (ט"ז ב, ג)',), ('ועיין בשו"ע חו"מ (ש"ך ב, ג)',), ('בסמ"ע (ש"ך ס"ק ב)',),
                   ('בשו"ע יו"ד (סי\' ט"ז ס"ב)', "Shulchan Arukh, Yoreh De'ah 16:2"),
                   ('עיין (ש"ך יו"ד סי\' א ס"ק ב)', "Siftei Kohen on Shulchan Arukh, Yoreh De'ah 1:2"))

    def test_a_writer_owns_a_run_of_chapters(self):
        self.check(('(ישעיה מ-מח)', 'Isaiah 40-48'), ('כתב רש"י (ישעיה מ-מח)',))

    def test_the_anchor_and_the_side(self):
        self.assertEqual(lb._pa_view('ל"ז׃')[0], 'ל"ז:')
        text = '(ברכות ה, א&#39;)'
        view, at = lb._pa_view(text)
        self.assertEqual(text[1:lb._pa_raw_end(text, view, at, view.index(')'))], 'ברכות ה, א&#39;')

    def test_long_blanks_do_not_stall(self):
        started = time.perf_counter()
        for read in (lb.writer_daf_citations, lb.paren_daf_citations):
            read('בתוס\' ב"ב (לא' + ' ' * 5000, (), Ref)
        self.assertLess(time.perf_counter() - started, 5)


if __name__ == '__main__':
    unittest.main()
