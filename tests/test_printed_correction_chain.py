"""A tractate correction carries through a chain of "רש"י שם" and back to the Gemara (LinkerToOtzaria#52)."""
import unittest
from unittest import mock

import test_paren_daf_zparen as zp
import link_books as lb


_Base = zp.PrintedTractateHistoryTest  # its helpers, without its tests


class CorrectionThroughRashiTest(unittest.TestCase):
    FIRST = _Base.FIRST
    daf, linker = staticmethod(_Base.daf), staticmethod(_Base.linker)
    book, assert_book = _Base.book, _Base.assert_book

    def rashi(self, text, daf, lead='רש"י שם', parts=(('NAMED', 'רש"י'), ('IBID', 'שם'))):
        anchor = text[text.index(lead.split()[0]):text.index(')')]
        return zp.citation(text, anchor, list(parts) + [('NUMBERED', f'דף {daf}\' ע"א')],
                           [zp.CommentaryRef(f'Rashi on Yevamot {zp_num(daf)}a')])

    def setUp(self):
        _Base.setUp(self)
        aliases = {'Yevamot': frozenset({'יבמות', 'מסכת יבמות'})}
        mock.patch.object(lb, '_index_he_aliases', lambda title: aliases.get(title, frozenset())).start()
        mock.patch.object(lb, '_prefix_stripped_names',
                          lambda name: [name[i:] for i in (1, 2) if len(name) > i]).start()
        lb._TARGET_TEXT_CACHE.clear()

    def test_rashi_after_rashi(self):
        lines = [self.FIRST, 'ועיין רש"י שם (דף ו\' ע"א)', 'ועיין רש"י שם (דף ז\' ע"א)']
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])],
                [self.rashi(lines[1], 'ו')], [self.rashi(lines[2], 'ז')]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Rashi on Ketubot 6a'), (2, 'Rashi on Ketubot 7a')])

    def test_back_to_the_gemara_after_rashi(self):
        lines = [self.FIRST, 'ועיין רש"י שם (דף ו\' ע"א)', 'ועיין בגמרא שם (דף ז\' ע"א)']
        gemara = zp.citation(lines[2], 'בגמרא שם (דף ז\' ע"א', [('NAMED', 'בגמרא'), ('IBID', 'שם'),
                             ('NUMBERED', 'דף ז\' ע"א')], [zp.DafRef('Yevamot 7a')])
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])], [self.rashi(lines[1], 'ו')], [gemara]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Rashi on Ketubot 6a'), (2, 'Ketubot 7a')])

    def test_a_chapter_of_the_printed_tractate_is_not_the_daf_before_it(self):
        """LinkerToOtzaria#50: "שם בפרק המדיר" after a correction to Ketubot."""
        mock.patch.object(lb, 'named_chapters', side_effect=lambda lead, ref: (
            (zp.DafRef('Ketubot 70a'),) if 'המדיר' in lead and ref.index.title == 'Ketubot' else ())).start()
        lines = [self.FIRST, 'ועיין שם בפרק המדיר']
        second = zp.citation(lines[1], 'שם בפרק המדיר', [('IBID', 'שם'), ('NAMED', 'בפרק המדיר')],
                             [zp.DafRef('Yevamot 70a')])
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])], [second]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Ketubot 70a')])

    def test_after_a_rashi_record_the_refuted_numbers_are_not_inherited(self):
        """A "שם" after "רש"י שם (דף ו' ע"א)" goes on from Ketubot 6a, never from the refuted Yevamot."""
        lines = [self.FIRST, 'ועיין רש"י שם (דף ו\' ע"א)', 'ועיין בגמרא שם']
        second = zp.citation(lines[1], 'רש"י שם (דף ו\' ע"א)', [('NAMED', 'רש"י'), ('IBID', 'שם'), ('NUMBERED', 'דף ו\' ע"א')],
                             [zp.CommentaryRef('Rashi on Yevamot 6a')])
        third = zp.citation(lines[2], 'בגמרא שם', [('NAMED', 'בגמרא'), ('IBID', 'שם')], [zp.DafRef('Yevamot 70a')])
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])], [second], [third]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Rashi on Ketubot 6a'), (2, 'Ketubot 6a')])


def zp_num(letter):
    return {'ו': 6, 'ז': 7}[letter]


if __name__ == "__main__":
    unittest.main()
