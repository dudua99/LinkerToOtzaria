"""A dash between chapter and verse, and citations the NER cut inside a word.

"(דברים כג-יט) אתנן" is 23:19 and not chapters 23-19; "(דברים ט"ו כ|"א)" is verse 21 and not
20. Resolver and spans are the stand-ins of test_v42_tanakh_dots.
"""
import unittest
from unittest import mock

import test_v42_tanakh_dots as dots
from test_v42_tanakh_dots import NS, Part, Resolver, lb, raw

VERSES = {'Genesis 9:21': 'וישת מן היין וישכר ויתגל בתוך אהלה', 'Genesis 9:20': 'ויחל נח איש האדמה ויטע כרם',
          'Genesis 12:18': 'ויקרא פרעה לאברם ויאמר מה זאת עשית לי'}
CHAPTERS = {'Numbers': 36, 'Genesis': 50, 'Exodus': 40, 'Deuteronomy': 34, 'Leviticus': 27, 'Isaiah': 66,
            'I Kings': 22, 'Psalms': 150}


class Ref:
    """A chapter, a chapter range or a verse of the stand-in Tanakh."""

    def __init__(self, text):
        title, numbers = text.rsplit(' ', 1)
        if title not in CHAPTERS:
            raise type('InputError', (Exception,), {'__module__': 'sefaria.system.exceptions'})(text)
        first, _, last = numbers.partition('-')
        self.sections = [int(n) for n in first.split(':')]
        self.toSections = [int(last)] if last else list(self.sections)
        self.index = NS(title=title, categories=['Tanakh', 'Torah'], dependence=None, base_text_titles=[])
        self.index_node = NS(addressTypes=['Perek', 'Pasuk'], sectionNames=['Chapter', 'Verse'])
        self._normal = text

    def normal(self):
        return self._normal

    def is_empty(self):
        return self.sections[0] > CHAPTERS[self.index.title]

    def is_range(self):
        return False

    def is_talmud(self):
        return False

    def all_segment_refs(self):
        return [Ref(verse) for verse in VERSES if verse.startswith(f'{self.index.title} {self.sections[0]}:')]


class RangeResolver(Resolver):
    """Sefaria fails a descending range of chapters, or one that ends beyond the book."""

    def resolve_raw_ref(self, book_context_ref, raw_ref):
        if any(part.type.name == 'RANGE' for part in raw_ref.raw_ref_parts):
            return None
        return super().resolve_raw_ref(book_context_ref, raw_ref)


def ranged(content, anchor, title, first, last):
    """The NER's citation ``title first-last``: a title and one RANGE part."""
    cited = raw(content, anchor, [('NAMED', title), ('RANGE', f'{first}-{last}')])
    part = cited.raw_ref_parts[-1]
    at = part.span.range[0]
    part.sections = [Part('NUMBERED', cited.span.subspan(slice(at, at + len(first))))]
    part.toSections = [Part('NUMBERED', cited.span.subspan(slice(part.span.range[1] - len(last), part.span.range[1])))]
    return cited


class DashedVerseTest(unittest.TestCase):
    def setUp(self):
        patcher = dots.ref_part_module()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(mock.patch.stopall)
        lb._TARGET_TEXT_CACHE.clear()
        self.addCleanup(lb._TARGET_TEXT_CACHE.clear)
        mock.patch.object(lb, '_tanakh_chapter_exists',
                          side_effect=lambda title, chapter: chapter <= CHAPTERS[title]).start()
        mock.patch.object(lb, '_tanakh_ref_words',
                          side_effect=lambda normal: tuple(VERSES.get(normal, '').split())).start()

    def resolve(self, content, anchor, *parts):
        linker = NS(_ref_resolver=RangeResolver())
        with lb.dotted_tanakh_addresses(linker):
            found = linker._ref_resolver.resolve_raw_ref(None, ranged(content, anchor, *parts))
        return None if found is None or found.resolution_failed else found.ref.normal()

    def test_a_pair_that_cannot_be_a_range_is_a_verse(self):
        for content, anchor, parts, expected in (
            ('(במדבר כא-יט) וממתנה', 'במדבר כא-יט', ('במדבר', 'כא', 'יט'), 'Numbers 21:19'),
            ('שנאמר (ויקרא יט-יט) את', 'ויקרא יט-יט', ('ויקרא', 'יט', 'יט'), 'Leviticus 19:19'),
            ('(במדבר ה-מג)', 'במדבר ה-מג', ('במדבר', 'ה', 'מג'), 'Numbers 5:43'),
        ):
            with self.subTest(content=content):
                self.assertEqual(self.resolve(content, anchor, *parts), expected)

    def test_a_possible_range_and_a_midrash_are_left_alone(self):
        for content, anchor, parts in (
            ('(במדבר ה-כ)', 'במדבר ה-כ', ('במדבר', 'ה', 'כ')),
            ('נזכר מד\' תהילים כא-יט', 'תהילים כא-יט', ('תהילים', 'כא', 'יט')),
            ('(שבת כא-יט)', 'שבת כא-יט', ('שבת', 'כא', 'יט')),
        ):
            with self.subTest(content=content):
                self.assertIsNone(self.resolve(content, anchor, *parts))

    def test_the_chapter_before_is_not_the_chapter_of_a_dashed_pair(self):
        verses = NS(resolution_failed=False, is_ambiguous=False, ref=NS(sections=[25, 25], toSections=[25, 41]))
        with mock.patch.object(RangeResolver, 'resolve_raw_ref', autospec=True, side_effect=lambda self, _c, r: (
                verses if any(p.type.name == 'RANGE' for p in r.raw_ref_parts)
                else Resolver.resolve_raw_ref(self, _c, r))):
            dots.NUMERALS.setdefault('כה', 25)
            self.assertEqual(self.resolve('(ויקרא כה-מ)', 'ויקרא כה-מ', 'ויקרא', 'כה', 'מ'), 'Leviticus 25:40')

    def test_a_range_of_verses_after_its_chapter_stays(self):
        # The model tags "ט' א'" as one number: the resolver reads the verses, and so they stay.
        verses = NS(resolution_failed=False, is_ambiguous=False,
                    ref=NS(sections=[9, 1], toSections=[9, 15], normal=lambda: 'Numbers 9:1-15'))
        with mock.patch.object(RangeResolver, 'resolve_raw_ref', autospec=True, side_effect=lambda self, _c, r: (
                verses if any(p.type.name == 'RANGE' for p in r.raw_ref_parts)
                else Resolver.resolve_raw_ref(self, _c, r))):
            for anchor, first, last in (("במדבר ט' א'-ט\"ו", "ט' א'", 'ט"ו'), ('במדבר ט׳ א׳-ט״ו', 'ט׳ א׳', 'ט״ו'),
                                        ('במדבר ט א-טו', 'ט א', 'טו'), ('במדבר ט, א-טו', 'ט, א', 'טו'),
                                        ('במדבר פרק ט א-טו', 'פרק ט א', 'טו')):
                with self.subTest(anchor=anchor):
                    self.assertEqual(self.resolve(f'({anchor}) וידבר', anchor, 'במדבר', first, last), 'Numbers 9:1-15')

    def misread(self, content, anchor, title, first, last, target):
        cited = ranged(content, anchor, title, first, last)
        found = lb.dashed_verse_misread(NS(raw_entity=cited), Ref(target), content, *cited.span.range, Ref)
        return found and found.normal()

    def test_the_quotation_proves_the_verse_of_an_ascending_pair(self):
        read = ('בראשית ט-כא', 'בראשית', 'ט', 'כא', 'Genesis 9-21')
        for content in ('(בראשית ט-כא) וישת מן היין וישכר', 'וישת מן היין <small>(בראשית ט-כא)</small>',
                        'שנאמר וַיֵּשְׁתְּ מִן הַיַּיִן וגו\' [בראשית ט-כא]'):
            with self.subTest(content=content):
                self.assertEqual(self.misread(content, *read), 'Genesis 9:21')
        for content in ('(בראשית ט-כא) ובהם יסופר', '(בראשית ט-כא) ויחל נח איש האדמה', '(בראשית ט-כא'):
            with self.subTest(content=content):
                self.assertIsNone(self.misread(content, *read))

    def test_through_the_batch(self):
        for content, expected in (('(בראשית ט-כא) וישת מן היין וישכר', 'Genesis 9:21'),
                                  ('(בראשית ט-כא) ובהם יסופר', 'Genesis 9-21')):
            cited = ranged(content, 'בראשית ט-כא', 'בראשית', 'ט', 'כא')
            target = Ref('Genesis 9-21')
            rr = NS(raw_entity=cited, resolution_failed=False, is_ambiguous=False, ref=target, context_type=None,
                    resolved_raw_refs=[NS(ref=target, context_type=None)])
            linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[rr])])
            records = lb.process_batch(linker, lb.BookKey('Dicta', 'ספר'), [(0, content, None)], lambda *_: None,
                                       context_ref_factory=Ref)[0]
            self.assertEqual([r.target_ref for r in records], [expected])


class CutWordTest(unittest.TestCase):
    def setUp(self):
        patcher = dots.ref_part_module()
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, content, anchor, parts):
        found = lb.cut_number_citation(raw(content, anchor, parts))
        return found and (found.text, found.raw_ref_parts[-1].text)

    def test_the_whole_printed_word_is_the_number(self):
        deut = [('NAMED', 'דברים'), ('NUMBERED', 'ט"ו'), ('NUMBERED', 'כ')]
        daf = [('NAMED', 'קידושין'), ('NUMBERED', 'דף נו')]
        for content, anchor, parts, expected in (
            ('(דברים ט"ו כ"א-כ"ב)', 'דברים ט"ו כ', deut, ('דברים ט"ו כ"א', 'כ"א')),
            ('(דברים ט"ו כ״א)', 'דברים ט"ו כ', deut, ('דברים ט"ו כ״א', 'כ״א')),
            ('קידושין דף נו"ן ע"ב', 'קידושין דף נו', daf, ('קידושין דף נו"ן', 'דף נ')),
            ('(דברים ט"ו כ)', 'דברים ט"ו כ', deut, None),
            ('(דברים ט"ו כ" ', 'דברים ט"ו כ', deut, None),
            # the mark opens a quotation
            ('[דברים כא"והיה העיר הקרובה', 'דברים כא', [('NAMED', 'דברים'), ('NUMBERED', 'כא')], None),
        ):
            with self.subTest(content=content):
                self.assertEqual(self.read(content, anchor, parts), expected)

    def test_letters_that_are_no_number(self):
        self.assertIs(self.read('כדתנן ביבמות ד"משולחן גבוה', 'ביבמות ד',
                                [('NAMED', 'ביבמות'), ('NUMBERED', 'ד')]), False)
        self.assertEqual(self.read('בקדושין נב ד"משולחן גבוה', 'בקדושין נב ד', [
            ('NAMED', 'בקדושין'), ('NUMBERED', 'נב'), ('NUMBERED', 'ד')]), ('בקדושין נב', 'נב'))

    def test_a_cut_letter_is_not_recovered_as_a_number(self):
        content = 'כדתנן בברכות ד"משולחן גבוה'
        cited = raw(content, 'בברכות ד', [('NAMED', 'בברכות'), ('NUMBERED', 'ד')])
        rr = NS(raw_entity=cited, resolution_failed=True, is_ambiguous=False, ref=None, context_type=None,
                resolved_raw_refs=[])
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[rr])])
        self.assertEqual(lb.process_batch(linker, lb.BookKey('Dicta', 'ספר'), [(0, content, None)],
                                          lambda *_: None, context_ref_factory=Ref)[0], [])

    def test_a_cut_letter_is_no_verse_after_a_chapter_with_a_geresh(self):
        # "ה"א" is verse 6: "בראשית כא' ה" alone is read as 21:5.
        def factory(text):
            ref = Ref(text.replace('בראשית כא ה', 'Genesis 21:5'))
            ref.primary_category = 'Tanakh'
            return ref

        for content, expected in (('(בראשית כא\' ה) ועוד', ['Genesis 21:5']), ('(בראשית כא\' ה"א) ועוד', [])):
            cited = raw(content, 'בראשית כא\' ה', [('NAMED', 'בראשית'), ('NUMBERED', "כא'"), ('NUMBERED', 'ה')])
            rr = NS(raw_entity=cited, resolution_failed=True, is_ambiguous=False, ref=None, context_type=None,
                    resolved_raw_refs=[])
            linker = NS(bulk_link=lambda *_a, rr=rr, **_k: [NS(resolved_refs=[rr])])
            with self.subTest(content=content):
                records = lb.process_batch(linker, lb.BookKey('Dicta', 'ספר'), [(0, content, None)],
                                           lambda *_: None, context_ref_factory=factory)[0]
                self.assertEqual([r.target_ref for r in records], expected)


class WholeWordAnchorTest(unittest.TestCase):
    def test_the_anchor_covers_the_word_it_cuts(self):
        for content, cut, stop, expected in (
            ('(פָּרָשַׁת נֹחַ)', '(פָּרָשַׁת נֹח', None, '(פָּרָשַׁת נֹחַ'),
            ('תוס\' ד"ה אעפ"י שאמרו', 'תוס\' ד"ה אעפ', None, 'תוס\' ד"ה אעפ"י'),
            ('תוס\' ד"ה אעפ"י שאמרו', 'תוס\' ד"ה אעפ', 13, 'תוס\' ד"ה אעפ'),
            ('דף כ"א ע"ש', 'דף כ', None, 'דף כ'),
            ('(ברכות ב)', '(ברכות ב', None, '(ברכות ב'),
            ('', '', None, ''),
        ):
            with self.subTest(content=content, stop=stop):
                self.assertEqual(content[:lb.whole_word_end(content, 0, len(cut), stop)], expected)


if __name__ == '__main__':
    unittest.main()
