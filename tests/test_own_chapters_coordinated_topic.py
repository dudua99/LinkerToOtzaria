"""Otzaria/otzaria#6778: a coordinated tractate's own subject noun is not a second work.

Reshimot Shiurim on Yevamot (Sefaria, line 1315) quotes Rashi: "ובמס' נדרים
(דף עד.) פליגי בה איכא למ"ד זקוקתו כאשתו להפרת נדרים ... ובפרקין דלעיל (דף יז:)
איפליגו בה". The bare "נדרים" in "להפרת נדרים" (annulment of vows) belongs to
the Nedarim discussion that the new "איפליגו" leaves behind, so it must not veto
the own-tractate address. Every other foreign work/writer still does.

Controlled NER/Ref fixtures, as in test_own_chapters_attribution.py; Gittin
stands in for Nedarim and Sukkah for an unrelated tractate.
"""
import unittest
from unittest import mock

import test_chapter_daf_recovery as helpers
from test_chapter_daf_recovery import Ref, lb

TRIE = {'ובגיטין': 'Gittin', 'בגיטין': 'Gittin', 'גיטין': 'Gittin', 'סוכה': 'Sukkah'}
ANCHOR = 'ובפרקין דלעיל (דף יז:'
SOURCE = 'Tosafot on Shevuot 26a:1:1'


class CoordinatedTopicMentionTest(unittest.TestCase):
    records = helpers.ChapterDafRecoveryTest.records

    def setUp(self):
        helpers.ChapterDafRecoveryTest.setUp(self)
        mock.patch.object(lb, 'chapter_led_citation', return_value=None).start()
        # The printed '(דף עד.)' beside it is a citation of its own (test_paren_daf_zparen.py).
        mock.patch.object(lb, 'paren_daf_citations', return_value=[]).start()
        trie = self.linker._ref_resolver.get_ref_part_title_trie()
        original = trie.get_continuations
        trie.get_continuations = lambda phrase, **kwargs: (
            ({'leaf': [helpers.NS(ref=lambda title=TRIE[phrase]: Ref(title))]}, None)
            if phrase in TRIE else original(phrase, **kwargs))
        self.linker._ref_resolver.get_ref_part_title_trie = lambda: trie

    def targets(self, before, after=') איפליגו בה רב הונא ורב יהודה', anchor=ANCHOR, kind='NAMED'):
        locator = anchor.split(' (')[0]
        rows = self.records(before + anchor + after, anchor,
                            [(kind, locator), ('NUMBERED', 'דף יז:')], source=SOURCE)
        return [r.target_ref for r in rows]

    def test_library_line_with_the_coordinated_address_before_the_discussion(self):
        for opening in ('רש"י ד"ה יש זיקה. ז"ל כלומר חומרת זיקה לשווי אחות זקוקתו כאחות אשתו ',
                        '', 'ועוד '):
            for locator in ("ובמס' גיטין", 'ובגיטין', 'ובמסכת גיטין'):
                for address in ('(דף עד.)', '(עד.)', '(דף עד ע"א)'):
                    before = (opening + locator + ' ' + address + ' פליגי בה איכא למ"ד זקוקתו כאשתו '
                              'להפרת גיטין ולאסור קרובות ואיכא למ"ד אין זיקה ')
                    for kind in ('NAMED', 'RELATIVE'):
                        with self.subTest(opening=opening, locator=locator, address=address, kind=kind):
                            self.assertEqual(self.targets(before, kind=kind), ['Shevuot 17b'])

    def test_coordinated_tractate_inside_the_clause(self):
        before = 'ובגיטין פליגי בה איכא למ"ד זקוקתו כאשתו להפרת גיטין ואיכא למ"ד אין זיקה '
        self.assertEqual(self.targets(before), ['Shevuot 17b'])
        for after in (') איפליגו בה', ') אמרינן כן'):
            self.assertEqual(self.targets(before, after), ['Shevuot 17b'], after)

    def test_perturbation_does_not_change_the_target(self):
        base = "ובמס' גיטין (דף עד.) פליגי בה איכא למ\"ד להפרת גיטין ואיכא למ\"ד אין זיקה "
        for before, after in (('והנה זה דבר פשוט. ' + base, ') איפליגו בה. ועוד דבר אחר'),
                              (base, ') איפליגו בה רב הונא ורב יהודה. וזה ברור')):
            self.assertEqual(self.targets(before, after), ['Shevuot 17b'])

    def test_without_the_fix_shape_nothing_new_is_linked(self):
        discussion = ' פליגי בה איכא למ"ד זקוקתו כאשתו להפרת גיטין ואיכא למ"ד אין זיקה '
        for before in (
            # the repeated name is a locator, prefixed or governed
            "ובמס' גיטין (דף עד.)" + discussion.replace('להפרת גיטין', 'בגיטין שם'),
            "ובמס' גיטין (דף עד.)" + discussion.replace('להפרת גיטין', "עיין גיטין"),
            "ובמס' גיטין (דף עד.)" + discussion.replace('להפרת גיטין', "מס' גיטין"),
            # a different tractate's bare name
            "ובמס' גיטין (דף עד.)" + discussion.replace('גיטין', 'סוכה'),
            # the parenthesis is not governed by a coordinated tractate
            'ברש"י (דף עד.)' + discussion,
            'בגיטין (דף עד.)' + discussion,
            "ובמס' גיטין (ע\"ש)" + discussion,
            "ובמס' גיטין (דף עד.) שם" + discussion,
            # the discussion names a writer
            "ובמס' גיטין (דף עד.)" + discussion + "כתב רש\"י ",
            "ובמס' גיטין (דף עד.)" + discussion + 'כמו שפירשתי ',
            # the bare name is the last word before the locator
            "ובמס' גיטין (דף עד.) פליגי בה איכא למ\"ד להפרת גיטין ",
        ):
            with self.subTest(before=before):
                self.assertEqual(self.targets(before), [])

    def test_uncoordinated_or_unfinished_forms_keep_their_rules(self):
        before = "ובמס' גיטין (דף עד.) פליגי בה איכא למ\"ד להפרת גיטין ואיכא למ\"ד אין זיקה "
        self.assertEqual(self.targets(before, anchor='בפרקין דלעיל (דף יז:'), [])
        self.assertEqual(self.targets(before, after=') באותו ענין'), [])


if __name__ == '__main__':
    unittest.main()
