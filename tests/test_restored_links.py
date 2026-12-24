"""Correct links that later rules had dropped: each case is a line of the library."""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]

import link_books as lb  # noqa: E402


class RestoredLinksTest(unittest.TestCase):
    def test_a_direction_or_a_verse_word_before_a_chapter_is_no_writer(self):
        aliases = {'Bava Batra': {'בבא בתרא'}, 'Nazir': {'נזיר'}, '': {'בבא בתרא', 'נזיר'}}
        for text, title, accepted in (
                ('ממערב למזרח מלמעלה לרקיע וזו היא דעת ר"א בפ\' לא יחפור (דף כ"ה)', 'Bava Batra', True),
                ("מהפלאה יתירא דריש אין אחד מהם נזיר לעיל בפ' בית שמאי (דף לד.)", 'Nazir', True),
                ("וכן הקשה מהפלאה בפ' בית שמאי (דף לד.)", 'Nazir', False),
                ("עיין בהפלאה בפ' בית שמאי (דף לד.)", 'Nazir', False)):
            with self.subTest(text=text):
                lead = lb._paren_daf_lead(text, text.rindex("בפ'"), 'ב', title, aliases, by_chapter=True)
                self.assertEqual(lead is not None, accepted)

    def test_above_in_our_chapter_is_the_tractate_of_the_record(self):
        def ref(normal):
            title, _, _ = normal.rpartition(' ')
            return mock.Mock(index=mock.Mock(title=title), normal=lambda: normal)
        with mock.patch.object(lb, '_bavli_tractate_itself', return_value=True), mock.patch.object(
                lb, 'target_has_text', return_value=True), mock.patch.object(
                lb, '_amud_ref', side_effect=lambda title, daf, side, _: ref(f"{title} {daf}{'a' if side == 'א' else 'b'}")):
            for text, expected in (('בגמרא, דלעיל בפרקין (טו, א', 'Avodah Zarah 15a'), ('לקמן בפירקין (טו, א', 'Avodah Zarah 15a'),
                                   ('[דף טו, א', None)):
                with self.subTest(text=text):
                    found = lb.printed_page_ref(ref('Avodah Zarah 28a'), text, 0, len(text), ref, {})
                    self.assertEqual(found and found.normal(), expected) if expected else self.assertIs(found, False)

    def test_the_tosafot_of_a_heading(self):
        self.assertEqual(lb._dh_prefix_owner("דהא מוכח מד' התוספת ("), ('named', 'Tosafot'))
        self.assertNotEqual(lb._dh_prefix_owner("אינו מוזהר על תוספת ("), ('named', 'Tosafot'))


if __name__ == '__main__':
    unittest.main()
