"""A word that looks like a number after a writer's name is not an address (otzaria#8039).

Every line is quoted from the library; the wrong links named were published for it.
"""
import unittest

import test_v42_tanakh_dots as dots  # noqa: F401  (installs the Sefaria stand-ins)
import link_books as lb


class WordNotNumeralTest(unittest.TestCase):
    def check(self, content, anchor):
        start = content.index(anchor)
        return lb.word_not_numeral(content, start, start + len(anchor))

    def test_the_writer_wrote_or_some_say(self):
        for content, anchor in (
            ('כתב הרשב"א י"א שהיא אסורה מתחלת הוסת', 'הרשב"א י"א'),            # Rashba on Niddah 11
            ('כתב הרשב״א י״א שאין מפליט', 'הרשב״א י״א'),
            ('ורש"י ריש גיטין כ\' דרקם ותגר', "ורש\"י ריש גיטין כ'"),           # Rashi on Gittin 20
            ('ובתוס\' שם כ\' דלא דמי', "בתוס' שם כ'"),                          # Tosafot on Yevamot 20
            ('והריטב"א כ\' דב\' עירות', "והריטב\"א כ'"),                        # Ritva on Eruvin 20
            ('<b>והר"ן כ\'</b> דמ"מ מצוה', "והר\"ן כ'"),
        ):
            with self.subTest(content=content):
                self.assertTrue(self.check(content, anchor))

    def test_a_number_that_may_be_a_daf_stays(self):
        for content, anchor in (
            ('תוס\' שבועות י"א דמש"ה אין', 'תוס\' שבועות י"א'),                 # a tractate: daf 11
            ('לפמ"ש תוס\' חולין כ\' שא"צ', "תוס' חולין כ'"),                    # a tractate: daf 20
            ('התוס\' בב"מ דף כ\' שהקשו', "התוס' בב\"מ דף כ'"),
            ('בתוס\' שם כ\' ד"ה אמר', "בתוס' שם כ'"),                          # a lemma follows
            ('(רש"י כ\') שאמר', "רש\"י כ'"),                                    # a bracket closes
            ('שנאמר (שמות כ\') שלא', "שמות כ'"),
            ('ברכות כ\' דנשים', "ברכות כ'"),
            ('הרמב"ם ריש גיטין י"א שהוא', 'הרמב"ם ריש גיטין י"א'),
            ('כתב הרשב"א י"א, ועוד', 'הרשב"א י"א'),
        ):
            with self.subTest(content=content):
                self.assertFalse(self.check(content, anchor))


if __name__ == "__main__":
    unittest.main()
