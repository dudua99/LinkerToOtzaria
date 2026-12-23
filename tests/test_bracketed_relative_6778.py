"""Otzaria/otzaria#6778 (b): an editor's square bracket encloses a relative address.

"לקמן [דף נג.]" and "[לקמן דף נג.]" are read exactly like "לקמן (דף נג.)": the same
position, direction, ownership and scope guards decide. The invariance tests
assert that the bracket never yields a target the parenthesis would not.
Only Sefaria sources: KSK compilations and books placed by their headings
(e.g. Chavruta) keep their brackets as printed; there a bracket often cites
another rishon or the book's own note (QA: 9/60 Chavruta brackets).
"""
import unittest
from unittest import mock

import test_chapter_daf_recovery as helpers
from test_chapter_daf_recovery import Ref, lb
from test_dicta_relative_targets import DictaRelativeTargetsTest, Ref as DictaRef
from test_recovery_evidence import citation, NS

PREFIXES = ('', 'כדאמרינן ', 'וכן אמרינן ', 'כמו שכתבתי ', 'כמו שפירש רש"י ', 'בגיטין ',
            'כתב הרא"ש ז"ל ', 'ועיין בתוס\' ', 'ובחידושי פלוני ')
TAILS = (')', ') אמרו כך', ') ד"ה אחר', ') ושם')


def bracketed(text):
    return text.replace('(', '[').replace(')', ']')


class SefariaBracketedRelativeTest(unittest.TestCase):
    records = helpers.ChapterDafRecoveryTest.records

    def setUp(self):
        helpers.ChapterDafRecoveryTest.setUp(self)
        mock.patch.object(lb, 'chapter_led_citation', return_value=None).start()

    def targets(self, text, anchor, relative, address, source='Rashi on Shevuot 36b:1:1', refs=()):
        rows = self.records(text, anchor, [('RELATIVE', relative), ('NUMBERED', address)],
                            refs=refs, source=source, context_type='CURRENT_BOOK' if refs else None)
        return [r.target_ref for r in rows], [text[r.start:r.end] for r in rows]

    def test_the_bracket_reads_like_the_parenthesis(self):
        rows, anchors = self.targets('כדאמרינן לעיל [דף כא.] אמרו כך', 'לעיל [דף כא.', 'לעיל', 'דף כא.')
        self.assertEqual(rows, ['Shevuot 21a'])
        self.assertEqual(anchors, ['לעיל [דף כא.'])
        rows, _ = self.targets('כדאמרינן [לעיל דף כא.] אמרו כך', 'לעיל דף כא.', 'לעיל', 'דף כא.')
        self.assertEqual(rows, ['Shevuot 21a'])
        rows, _ = self.targets('וכדתנן דלקמן [מ"ה ע"ב] אמרו', 'דלקמן [מ"ה ע"ב', 'דלקמן', 'מ"ה ע"ב')
        self.assertEqual(rows, ['Shevuot 45b'])

    def test_bracket_and_parenthesis_agree_for_every_guarded_shape(self):
        for source in ('Rashi on Shevuot 36b:1:1', 'Tosafot on Shevuot 36b:1:1', 'Rashba on Shabbat 39b:6'):
            for word, address in (('לעיל', 'דף כא.'), ('לקמן', 'דף כא.'), ('לקמן', 'דף מ.'),
                                  ('דלעיל', 'כא, א'), ('לעיל', 'ע"א')):
                for prefix in PREFIXES:
                    for tail in TAILS:
                        for refs in ((), ):
                            paren = prefix + word + ' (' + address + tail
                            anchor = word + ' (' + address
                            with self.subTest(source=source, text=paren, refs=refs):
                                expected, _ = self.targets(paren, anchor, word, address, source, refs)
                                got, _ = self.targets(bracketed(paren), bracketed(anchor), word, address,
                                                      source, refs)
                                # A bare "[ע"א]" is not rebuilt: often an editor's note, not an address.
                                self.assertEqual(got, [] if address == 'ע"א' else expected)

    def test_wrong_direction_writer_and_dh_stay_unlinked(self):
        for text, anchor, word, address in (
            ('כדאמרינן לקמן [דף כא.]', 'לקמן [דף כא.', 'לקמן', 'דף כא.'),   # 21a is above 36b
            ('כמו שכתבתי לעיל [דף כא.]', 'לעיל [דף כא.', 'לעיל', 'דף כא.'),
            ('כדאמרינן לעיל [דף כא.] [ד"ה אחר]', 'לעיל [דף כא.', 'לעיל', 'דף כא.'),
            ('בגיטין לעיל [דף כא.]', 'לעיל [דף כא.', 'לעיל', 'דף כא.'),
        ):
            with self.subTest(text=text):
                rows, _ = self.targets(text, anchor, word, address)
                self.assertFalse(any(r.startswith('Shevuot ') for r in rows))

    def test_only_the_brackets_of_a_complete_relative_address_change(self):
        for text, expected in (
            ('לקמן [דף נג.] ושם', 'לקמן (דף נג.) ושם'),
            ('[לעיל דף ה.]', '(לעיל דף ה.)'),
            ('דלעיל [מ"ה ע"ב] [ד"ה אחר]', 'דלעיל (מ"ה ע"ב) [ד"ה אחר]'),
            ('לקמן בסמוך [כז, א]', 'לקמן בסמוך (כז, א)'),
        ):
            self.assertEqual(lb.bracketed_relative_as_parenthesized(text), expected)
        for text in ('לקמן [שם]', 'לעיל [פ"ב]', 'לקמן [ד"ה כא.]', 'לעיל [דף נג]', '[לא] לעיל דף נג.',
                     'בגיטין [דף נג.]', 'מלעילא [דף נג.]', 'לעיל [דף נג. ושם]',
                     'לעיל [ריש ע"א]', 'לעיל [סוף ע"ב]', 'לקמן [ד"כ ע"א]', 'לקמן [די"ד ע"א]',
                     'לעיל [שם ע"א]', 'לעיל [שם.]'):
            self.assertEqual(lb.bracketed_relative_as_parenthesized(text), text, text)

    def test_ksk_brackets_stay_as_printed(self):
        text = 'כדאמרינן לעיל [דף כא.] אמרו כך'
        rows = self.records(text, 'לעיל [דף כא.', [('RELATIVE', 'לעיל'), ('NUMBERED', 'דף כא.')],
                            source='קובץ שיטות קמאי על שבועות 7', book_source='KSK')
        self.assertEqual(rows, [])

    def test_offsets_and_hash_are_of_the_original_line(self):
        text = '😀 כדאמרינן לעיל [דף כא.] אמרו כך'
        rows = self.records(text, 'לעיל [דף כא.', [('RELATIVE', 'לעיל'), ('NUMBERED', 'דף כא.')],
                            source='Rashi on Shevuot 36b:1:1')
        self.assertEqual([r.target_ref for r in rows], ['Shevuot 21a'])
        self.assertEqual(rows[0].source_hash, lb.content_hash(text))
        self.assertEqual(text.encode('utf-16-le')[2 * rows[0].start:2 * rows[0].end].decode('utf-16-le'),
                         'לעיל [דף כא.')


class PlacedBracketedRelativeTest(unittest.TestCase):
    """A non-Sefaria "X על <tractate>" placed by its daf headings."""

    def setUp(self):
        DictaRelativeTargetsTest.setUp(self)

    def line(self, text, anchor, number):
        rr = citation(text, anchor, [('RELATIVE', anchor.lstrip('[').split()[0]), ('NUMBERED', number)])
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[rr])]
        source = (352, text, self.context)
        positions = lb.talmud_positions(self.book, sorted(self.headings + [source]), DictaRef)
        rows, _ = lb.process_batch(self.linker, self.book, [source], self.fail,
                                   context_ref_factory=DictaRef, talmud_positions=positions)
        return [row.target_ref for row in rows]

    def test_placed_books_keep_their_brackets(self):
        for prefix in ('', 'כדאמרינן ', 'כתבתי ', 'בגיטין '):
            for word, number in (('לעיל', 'ח:'), ('לקמן', 'קכ.')):
                text = prefix + word + ' [' + number + '] אמרו'
                with self.subTest(text=text):
                    self.assertEqual(self.line(text, word + ' [' + number, number), [])
        # the parenthesized form is unchanged
        self.assertEqual(self.line('כדאמרינן לעיל (ח:) אמרו', 'לעיל (ח:', 'ח:'), ['Yevamot 8b'])

if __name__ == '__main__':
    unittest.main()
