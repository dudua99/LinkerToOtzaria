"""The start and end of an amud (רע"ב, סע"א) are its amud (LinkerToOtzaria#51)."""
import unittest

import test_v42_tanakh_dots as dots  # noqa: F401  (installs the Sefaria stand-ins)
import link_books as lb


class PrintedDafSideEdgesTest(unittest.TestCase):
    def test_start_and_end_of_amud(self):
        for parts, expected in (
            (["ו' סע\"א"], (6, "א")), (["ו' רע\"ב"], (6, "ב")), (["ו'", 'סע״א'], (6, "א")),
            (['סע"א'], (None, "א")), (['רע״ב'], (None, "ב")), (['דף י"ב, רע"א'], (12, "א")),
            (["ו' ע\"ב"], (6, "ב")), (['דף ע"ב'], (72, None)),
        ):
            with self.subTest(parts=parts):
                self.assertEqual(lb.printed_daf_side(parts), expected)

    def test_a_chapter_is_still_no_daf(self):
        for parts in (['רפ"ב'], ['ספ"ג'], ['ר"פ']):
            with self.subTest(parts=parts):
                self.assertIsNone(lb.printed_daf_side(parts))


if __name__ == "__main__":
    unittest.main()
