"""Bounded chapter/address recovery; real resolver replay is a separate check."""
import gzip
import json
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

from test_chapter_daf_recovery import Chapter, Ref as BaseRef
from test_recovery_evidence import NS, Raw, citation, lb


class Ref(BaseRef):
    BASES = {**BaseRef.BASES, 'Kiddushin': [], 'Yevamot': [], 'Bava Kamma': [],
             'Tosafot on Yevamot': ['Yevamot'], 'Rashi on Yevamot': ['Yevamot']}


BOOKS = (
    ('Yevamot', ('יבמות',), (
        (Chapter('Yevamot', 3, 130), {'פרק ראשון'}),
        (Chapter('Yevamot', 131, 139), {'פרק אלמנה לכהן גדול', 'אלמנה לכהן גדול'}),
    )),
    ('Kiddushin', ('קידושין', 'קדושין'), (
        (Chapter('Kiddushin', 3, 136), {'פרק ראשון'}),
        (Chapter('Kiddushin', 137, 164), {'פרק עשרה יוחסין', 'עשרה יוחסין'}),
    )),
    ('Shevuot', ('שבועות',), (
        (Chapter('Shevuot', 3, 27), {'פרק שבועות שתים', 'שבועות שתים', 'פ"ק'}),
        (Chapter('Shevuot', 28, 38), {'פרק שני'}),
    )),
    ('Bava Kamma', ('בבא קמא', 'ב"ק'), (
        (Chapter('Bava Kamma', 124, 165), {'פרק מרובה', 'מרובה'}),
    )),
)
SOURCE = 'Tosafot on Yevamot 16b:2:1'


class ReportedChapterCitationsTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        lb._chapter_alias_works.cache_clear()
        self.addCleanup(lb._chapter_alias_works.cache_clear)
        self.addCleanup(mock.patch.stopall)
        # A printed '(דף עה:)' beside a chapter is linked by its own rule (test_paren_daf_zparen.py).
        mock.patch.object(lb, 'paren_daf_citations', return_value=[]).start()
        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.RawRef, module.LEAF_TRIE_ENTRY = Raw, 'leaf'
        mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module}).start()
        # Only the NER citations are under test: the text pass over "בגיטין (דף עד.)" would add
        # its own (correct) link, or not, depending on which test filled its caches first.
        mock.patch.object(lb, 'paren_daf_citations', return_value=[]).start()
        mock.patch.object(lb, 'paren_daf_misnumbered', return_value=False).start()
        mock.patch.object(lb, 'quoted_amud_beside', return_value=None).start()
        self.books = BOOKS
        mock.patch.object(lb, '_bavli_chapter_books', side_effect=lambda: self.books).start()
        mock.patch.object(lb, '_book_chapters', side_effect=lambda title: next(
            (chapters for book, _, chapters in self.books if title == book), ())).start()
        def continuation(phrase, **_):
            for title, aliases, _chapters in self.books:
                if any(phrase in (alias, 'ב' + alias, 'מ' + alias, 'ד' + alias)
                       for alias in aliases):
                    return {'leaf': [NS(ref=lambda title=title: Ref(title))]}, None
            return None, None
        self.linker = NS(_ref_resolver=NS(get_ref_part_title_trie=lambda: NS(
            get_continuations=continuation)))

    def rows(self, text, citations, source=SOURCE):
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=citations)]
        return lb.process_batch(self.linker, lb.BookKey('Sefaria', source), [(7, text, source)],
                                self.fail, context_ref_factory=Ref)[0]

    def one(self, anchor, parts, *, before='כדאמרינן ', after=')', source=SOURCE, refs=()):
        text = before + anchor + after
        rr = citation(text, anchor, parts, [Ref(ref) for ref in refs], failed=not refs)
        return text, self.rows(text, [rr], source)

    def assert_anchor(self, text, row, expected):
        self.assertEqual(text.encode('utf-16-le')[2 * row.start:2 * row.end].decode('utf-16-le'),
                         expected)
        self.assertEqual(row.source_hash, lb.content_hash(text))

    def test_reported_adjacent_titled_amud_uses_the_printed_address(self):
        anchor = 'בפרק עשרה יוחסין'
        text, rows = self.one(anchor, [('NAMED', anchor)], before='😀 כדאמרינן ',
                              after=' (קידושין עה: ושם)')
        self.assertEqual([row.target_ref for row in rows], ['Kiddushin 75b'])
        self.assert_anchor(text, rows[0], anchor + ' (קידושין עה:')
        self.assertIsNone(rows[0].relative_direction)
        self.assertIsNone(rows[0].context_ref)

    def test_reported_relative_short_chapter_retains_direction_and_scope_proof(self):
        anchor = 'לקמן בפרק אלמנה (דף סט:'
        fixture = Path(__file__).parent / 'fixtures/issue18_complete_books_v41.json.gz'
        captured = json.loads(gzip.decompress(fixture.read_bytes()))
        [reported] = [row for row in captured['rows'] if (row['source'], row['title'], row['index'])
                      == ('Sefaria', 'תוספות על יבמות', 200)]
        text = reported['content']
        rr = citation(text, anchor, [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'),
                       ('NUMBERED', 'דף סט:')], failed=True)
        rows = self.rows(text, [rr])
        self.assertEqual([row.target_ref for row in rows], ['Yevamot 69b', 'Kiddushin 75b', 'Bava Kamma 69b'])
        # The last two are printed whole: "בפרק עשרה יוחסין (קידושין עה:", "ובמרובה (ב"ק סט:)".
        self.assert_anchor(text, rows[0], anchor)
        self.assertEqual(rows[0].relative_direction, 'below')
        self.assertEqual(rows[0].context_ref, SOURCE)

    def test_adjacent_foreign_work_still_blocks_a_native_predicate(self):
        anchor = 'לקמן בפרק אלמנה (דף סט:'
        _, rows = self.one(anchor, [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'),
                           ('NUMBERED', 'דף סט:')],
                           before='בדין אחר הוזכר קידושין וכדאמרינן ')
        self.assertEqual(rows, [])

    def test_short_chapter_preserves_existing_base_and_commentary_candidates(self):
        anchor = 'לקמן בפרק אלמנה (דף סט:'
        parts = [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'), ('NUMBERED', 'דף סט:')]
        cases = (
            ('וכדאמרינן ', 'Yevamot 69b:2', 'Yevamot 69b:2', 'below', SOURCE),
            ('פירש רש"י ', 'Yevamot 69b:2', 'Rashi on Yevamot 69b', None, None),
            ('פירש רש"י ', 'Rashi on Yevamot 69b:2', 'Rashi on Yevamot 69b:2', 'below', SOURCE),
            ('כתבנו ', 'Tosafot on Yevamot 69b:1:1', 'Tosafot on Yevamot 69b:1:1', 'below', SOURCE),
        )
        for before, target, expected, direction, context in cases:
            with self.subTest(before=before, target=target):
                text = before + anchor + ')'
                rr = citation(text, anchor, parts, [Ref(target)])
                rr.context_type = NS(name='CURRENT_BOOK')
                rows = self.rows(text, [rr])
                self.assertEqual([row.target_ref for row in rows], [expected])
                self.assertEqual(rows[0].relative_direction, direction)
                self.assertEqual(rows[0].context_ref, context)
                self.assert_anchor(text, rows[0], anchor)

    def test_nominal_quotation_is_scoped_by_another_chapters_actual_address(self):
        anchor = 'לעיל בפ"ק (דף ב.'
        _, rows = self.one(anchor, [('RELATIVE', 'לעיל'), ('NAMED', 'בפ"ק'),
                           ('NUMBERED', 'דף ב.')],
                           before='בקידושין הוזכר דין אחר ויש כאן דיון נוסף ודאיכא סתמא אחרינא ',
                           source='Tosafot on Shevuot 19a:1:1')
        self.assertEqual([row.target_ref for row in rows], ['Shevuot 2a'])
        self.assertEqual(rows[0].relative_direction, 'above')

    def test_nominal_quotation_keeps_foreign_writer_negation_and_scope_guards(self):
        anchor = 'לקמן בפרק אלמנה (דף סט:'
        parts = [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'), ('NUMBERED', 'דף סט:')]
        for before in ('בקידושין דאיכא סתמא אחרינא ', 'פירש רש"י דאיכא סתמא אחרינא ',
                       'כתבנו דאיכא סתמא אחרינא ', 'בקידושין הוזכר ולא דאיכא סתמא אחרינא ',
                       'אב"ג דאיכא סתמא אחרינא ', 'הרב אע"ג דאיכא סתמא אחרינא ',
                       'בקידושין הוזכר דין אחר ויש כאן דיון נוסף דאיכא סתמא אחרת ',
                       'בקידושין הוזכר דין אחר ויש כאן דיון נוסף דאיכא סתמא אחרינא ועוד '):
            with self.subTest(before=before):
                _, rows = self.one(anchor, parts, before=before)
                self.assertEqual(rows, [])
        before = 'בקידושין הוזכר דין אחר ויש כאן דיון נוסף דאיכא סתמא אחרינא '
        for scope_anchor, scope_parts in (
                ('לקמן (דף סט:', [('RELATIVE', 'לקמן'), ('NUMBERED', 'דף סט:')]),
                ('לעיל בפרק אלמנה (דף סט:', [('RELATIVE', 'לעיל'), ('NAMED', 'בפרק אלמנה'),
                                           ('NUMBERED', 'דף סט:')]),
                ('לקמן בפרק אלמנה (דף ס:', [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'),
                                          ('NUMBERED', 'דף ס:')])):
            with self.subTest(anchor=scope_anchor):
                _, rows = self.one(scope_anchor, scope_parts, before=before)
                self.assertEqual(rows, [])

    def test_nominal_discourse_cannot_hide_a_named_or_partial_work_alias(self):
        anchor = 'לקמן בפרק אלמנה (דף סט:'
        before = 'בקידושין הוזכר דין אחר ויש כאן דיון נוסף איכא בגמרא ואע"ג דאיכא סתמא אחרינא '
        parts = [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'), ('NUMBERED', 'דף סט:')]
        original = self.linker._ref_resolver.get_ref_part_title_trie().get_continuations
        for node in ({'leaf': [NS(ref=lambda: Ref('Shevuot'))]}, {}):
            with self.subTest(node=node):
                def continuation(phrase, **kwargs):
                    return (node, None) if phrase == 'ואע"ג' else original(phrase, **kwargs)
                self.linker._ref_resolver.get_ref_part_title_trie = lambda: NS(
                    get_continuations=continuation)
                _, rows = self.one(anchor, parts, before=before)
                self.assertEqual(rows, [])

    def test_reported_opening_tractate_requires_first_chapter_membership(self):
        anchor = 'בריש שבועות (דף ד.'
        text, rows = self.one(anchor, [('NAMED', 'בריש שבועות'), ('NUMBERED', 'דף ד.')])
        self.assertEqual([row.target_ref for row in rows], ['Shevuot 4a'])
        self.assert_anchor(text, rows[0], anchor)
        self.assertIsNone(rows[0].relative_direction)

    def test_short_chapter_ambiguity_is_not_resolved_by_the_daf(self):
        title, aliases, chapters = self.books[0]
        self.books = ((title, aliases, chapters + (
            (Chapter(title, 140, 150), {'פרק אלמנה מן האירוסין'}),)),) + self.books[1:]
        anchor = 'לקמן בפרק אלמנה (דף סט:'
        self.assertIsNone(lb.chapter_located_relative_ref(anchor, Ref(SOURCE), Ref))

    def test_short_chapter_rejects_wrong_direction_range_and_source_work(self):
        for anchor, source in (
                ('לעיל בפרק אלמנה (דף סט:', SOURCE),
                ('לקמן בפרק אלמנה (דף ס:', SOURCE),
                ('לקמן בפרק אלמנה (דף סט:', 'Tosafot on Shevuot 3a:1:1'),
                ('לקמן בפרק (דף סט:', SOURCE)):
            with self.subTest(anchor=anchor, source=source):
                self.assertIsNone(lb.chapter_located_relative_ref(anchor, Ref(source), Ref))

    def test_short_chapter_cannot_override_a_foreign_candidate(self):
        anchor = 'לקמן בפרק אלמנה (דף סט:'
        text = 'כדאמרינן ' + anchor + ')'
        rr = citation(text, anchor, [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'),
            ('NUMBERED', 'דף סט:')], [Ref('Shevuot 69b')])
        start, end = rr.raw_entity.span.range
        self.assertIsNone(lb.explicit_own_relative_ref(
            self.linker, rr, text, start, end, Ref(SOURCE), Ref))

    def test_chapter_proof_does_not_remove_writer_or_dh_guards(self):
        anchor = 'לקמן בפרק אלמנה (דף סט:'
        target = Ref('Yevamot 69b')
        proof = (self.books[0][2][1][0],)
        for before, after, dh in (('פירש רש"י ', ')', False),
                                  ('כדאמרינן ', ') בד"ה אחר', False),
                                  ('כדאמרינן ', ')', True)):
            with self.subTest(before=before, after=after, dh=dh):
                text = before + anchor + after
                parts = [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'),
                         ('DH' if dh else 'NUMBERED', 'דף סט:')]
                rr = citation(text, anchor, parts, failed=True)
                start, end = rr.raw_entity.span.range
                self.assertFalse(lb.relative_clause_is_clear(self.linker, rr, text, start, end,
                    Ref(SOURCE), target, chapter_proof=proof))

    def test_opening_locator_rejects_later_chapter_unknown_work_and_end_locator(self):
        for lead, address in (('בריש שבועות', 'דף כ.'), ('בריש מסכת אחרת', 'דף ד.'),
                              ('בסוף שבועות', 'דף ד.'), ('בריש', 'דף ד.')):
            anchor = lead + ' (' + address
            _, rows = self.one(anchor, [('NAMED', lead), ('NUMBERED', address)])
            self.assertEqual(rows, [], anchor)

    def test_opening_locator_keeps_attribution_and_following_qualifier(self):
        anchor = 'בריש שבועות (דף ד.'
        for before, after in (('פירש רש"י ', ')'), ('כדאמרינן ', ') בד"ה אחר')):
            _, rows = self.one(anchor, [('NAMED', 'בריש שבועות'), ('NUMBERED', 'דף ד.')],
                               before=before, after=after)
            self.assertEqual(rows, [], (before, after))

    def test_adjacent_parenthesis_must_be_immediate_bounded_and_fully_explicit(self):
        anchor = 'בפרק עשרה יוחסין'
        for after in (' (דף עה:)', ' (ספר אחר עה:)', ' (יבמות עה:)', ' (קידושין פנ:)',
                      ' (קידושין עה:-עו.)', ' ((קידושין עה:))', ' הסבר (קידושין עה:)',
                      '\n(קידושין עה:)', ' (קידושין עה: שםדבר)', ' (קידושין עה: ועוד)',
                      ' (קידושין עה: ' + 'א' * 121 + ')'):
            with self.subTest(after=after):
                _, rows = self.one(anchor, [('NAMED', anchor)], after=after)
                self.assertEqual(rows, [])

    def test_adjacent_address_must_belong_to_the_named_chapter(self):
        anchor = 'בפרק עשרה יוחסין'
        _, rows = self.one(anchor, [('NAMED', anchor)], after=' (קידושין סו:)')
        self.assertEqual(rows, [])

    def test_inner_and_outer_tractates_must_agree_before_rebuilding(self):
        for lead, body in (('בריש שבועות', 'קידושין ד.'),
                           ('בפרק ראשון דיבמות', 'שבועות ד.'),
                           ('בפרק ראשון דיבמות', 'שבועות קיד.'),
                           ('בפרק ראשון דשבועות', 'יבמות ד.')):
            for absorbed in (False, True):
                anchor = lead + (' (' + body if absorbed else '')
                after = ')' if absorbed else ' (' + body + ')'
                with self.subTest(lead=lead, body=body, absorbed=absorbed):
                    _, rows = self.one(anchor, [('NAMED', lead)], after=after)
                    self.assertEqual(rows, [])

    def test_matching_inner_and_outer_tractates_allow_aliases(self):
        for lead, body, target in (('בריש שבועות', 'שבועות ד.', 'Shevuot 4a'),
                                   ('בפרק עשרה יוחסין דקידושין', 'קדושין עה:', 'Kiddushin 75b')):
            with self.subTest(lead=lead):
                _, rows = self.one(lead, [('NAMED', lead)], after=' (' + body + ')')
                self.assertEqual([row.target_ref for row in rows], [target])

    def test_adjacent_address_keeps_writer_and_following_dh_guards(self):
        anchor = 'בפרק עשרה יוחסין'
        for before, after in (('פירש רש"י ', ' (קידושין עה:)'),
                              ('כדאמרינן ', ' (קידושין עה:) בד"ה אחר')):
            _, rows = self.one(anchor, [('NAMED', anchor)], before=before, after=after)
            self.assertEqual(rows, [])

    def test_an_existing_entity_owns_its_address_and_is_not_duplicated(self):
        chapter, address = 'בפרק עשרה יוחסין', 'קידושין עה:'
        text = 'כדאמרינן ' + chapter + ' (' + address + ')'
        first = citation(text, chapter, [('NAMED', chapter)], failed=True)
        second = citation(text, address, [('NAMED', 'קידושין'), ('NUMBERED', 'עה:')],
                          [Ref('Kiddushin 75b')])
        rows = self.rows(text, [first, second])
        self.assertEqual([row.target_ref for row in rows], ['Kiddushin 75b'])
        self.assert_anchor(text, rows[0], address)

    def test_adjacent_recovery_stops_before_ibid_and_preserves_its_entity(self):
        chapter = 'בפרק עשרה יוחסין'
        text = chapter + ' (קידושין עה: ושם)'
        first = citation(text, chapter, [('NAMED', chapter)], failed=True)
        ibid = citation(text, 'ושם', [('IBID', 'ושם')], failed=True)
        rebuilt = list(lb.recoverable_citations(self.linker, [first, ibid], text, Ref(SOURCE), Ref))
        self.assertEqual(len(rebuilt), 2)
        self.assertTrue(rebuilt[0].text_rebuilt)
        self.assertFalse(rebuilt[0].resets_emitted_history)
        self.assertIs(rebuilt[1], ibid)
        self.assertLess(rebuilt[0].raw_entity.span.range[1], ibid.raw_entity.span.range[0])

    def test_five_targets_keep_two_existing_anchors_and_utf16_source_hash(self):
        anchors = ['קדושין דף סו:', 'בפרק עשרה יוחסין', 'לקמן בפרק אלמנה (דף סט:',
                   'בריש שבועות (דף ד.', 'ובמרובה (ב"ק סט:']
        text = ('😀 כדאמרינן ' + anchors[0] + '; כדאמרינן ' + anchors[1]
                + ' (קידושין עה: ושם); כדאמרינן ' + anchors[2] + '); כדאמרינן '
                + anchors[3] + '); כדאמרינן ' + anchors[4] + ')')
        refs = [citation(text, anchors[0], [('NAMED', 'קדושין'), ('NUMBERED', 'דף סו:')],
                         [Ref('Kiddushin 66b')]),
                citation(text, anchors[1], [('NAMED', anchors[1])], failed=True),
                citation(text, anchors[2], [('RELATIVE', 'לקמן'), ('NAMED', 'בפרק אלמנה'),
                         ('NUMBERED', 'דף סט:')], failed=True),
                citation(text, anchors[3], [('NAMED', 'בריש שבועות'), ('NUMBERED', 'דף ד.')], failed=True),
                citation(text, anchors[4], [('NAMED', 'ובמרובה'), ('NAMED', 'ב"ק'),
                         ('NUMBERED', 'סט:')], [Ref('Bava Kamma 69b')])]
        rows = self.rows(text, refs)
        self.assertEqual([row.target_ref for row in rows],
                         ['Kiddushin 66b', 'Kiddushin 75b', 'Yevamot 69b', 'Shevuot 4a', 'Bava Kamma 69b'])
        for row, anchor in zip(rows, [anchors[0], anchors[1] + ' (קידושין עה:', *anchors[2:]]):
            self.assert_anchor(text, row, anchor)


if __name__ == '__main__':
    unittest.main()
