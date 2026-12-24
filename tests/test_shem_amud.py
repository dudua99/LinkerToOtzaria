""""(שם:)" is amud b of the page before."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import link_books as lb  # noqa: E402
import test_paren_daf_zparen as zp  # noqa: E402


class ShemAmudTest(unittest.TestCase):
    def read(self, line, target):
        start = line.index('שם')
        with mock.patch.object(lb, 'target_has_text', return_value=True), \
                mock.patch.object(lb, '_bavli_tractate_itself',
                                  side_effect=lambda i: [i.title] if i and i.title == 'Yevamot' else []):
            ref = lb.shem_amud_ref(zp.DafRef(target), line, start, start + 2,
                                   lambda name: zp.DafRef(name))
        return ref and ref.normal()

    def test_a_colon_is_amud_b(self):
        self.assertEqual(self.read('ותניא בפירקין (שם:) כו', 'Yevamot 83a'), 'Yevamot 83b')
        self.assertEqual(self.read('ובגמרא [שם:] כו', 'Yevamot 45a'), 'Yevamot 45b')

    def test_no_colon_keeps_the_reading(self):
        for line in ('עיין שם: ועוד', 'עיין (שם) כו', 'עיין (שם ט:) כו', 'בגמרא (שם.) משום'):
            self.assertEqual(self.read(line, 'Yevamot 83a'), 'Yevamot 83a', line)


if __name__ == '__main__':
    unittest.main()
