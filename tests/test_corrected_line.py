"""What a line prints once its tags and its editor's corrections are read: the rules, each with what it must not touch."""
import time
import unittest
from unittest import mock

from test_recovery_evidence import lb  # sets the import path


def read(line):
    """The corrected line as a reader sees it."""
    return lb._pa_view(lb.corrected_line(line))[0]


class CorrectedLineTest(unittest.TestCase):
    CORRECTED = (
        ('בשמות רבה (פ"ג) [פ"ז] אמרו', 'בשמות רבה (פ"ז) אמרו'),
        ('במסכת מקואות (בפ״ז) [בפ״ו] תנן', 'במסכת מקואות (בפ"ו) תנן'),
        ('בפ"א דקדושין (דף כ"ח) [דף כ"ט] כאשר', 'בפ"א דקדושין (דף כ"ט) כאשר'),
        ('דף (פ"ז) [פ"ד ע"א] ד"ה וסבר', 'דף (פ"ד ע"א) ד"ה וסבר'),
        ('בגמ\' שבת (ס"ט) [ס"ח ע"ב], דמביא', 'בגמ\' שבת (ס"ח ע"ב), דמביא'),
        ('בפרק גיד הנשה (דצ"ה) [צו.] ד"ה מאי', 'בפרק גיד הנשה (צו.) ד"ה מאי'),
        ('ובנחמיה (ז, פסוק ד) [יב, פסוק י] ועוד', 'ובנחמיה (יב, פסוק י) ועוד'),
        ('בב"מ (צ"ב ע"א) [מ"ב ע"ב] ועוד', 'בב"מ (מ"ב ע"ב) ועוד'),  # page 42, no mishnah 2
        ('בכתובות (ק"א ע"ב) [ע"ב ע"א] ועוד', 'בכתובות (ע"ב ע"א) ועוד'),  # page 72
        ('בבא מציעא (ע"א) [ע"ב ע"א]. ולפי זה', 'בבא מציעא (ע"ב ע"א). ולפי זה'),  # page 71
        ('בתהלים (פ"ו ט\') [קכ"ז ט\'] ועוד', 'בתהלים (קכ"ז ט\') ועוד'),  # psalm 86
        ('בסימן (צ"ט) [ק"א סק"ג] ועוד', 'בסימן (ק"א סק"ג) ועוד'),
        ('כתב ב(פי"א)[פי"ב] מה\' טוען', 'כתב ב(פי"ב) מה\' טוען'),
        ('ד<small>(פ"ג)</small> <small>[צ"ל פ"ז]</small> ועוד', 'ד(צ"ל פ"ז) ועוד'),
        # Inside another bracket the new reading joins the words around it.
        ('דכריתות (דף (פ"ה) [י"ג]:) תנו רבנן', 'דכריתות (דף י"ג:) תנו רבנן'),
        ('(יבמות ס"ה (ע"א) [ע"ב]) כשם', '(יבמות ס"ה ע"ב) כשם'),
        # The book stays.
        ('הנה (שבת לא ע"א) [לב ע"א] ועוד', 'הנה (שבת לב ע"א) ועוד'),
    )
    KEPT = (
        'בבא בתרא (דף מ"ד) [ע"ב] גבי',  # the side is added
        'בקידושין פ"ב (נ"א) [ע"א] לא תלמד',
        'שנאמר (משלי טז) [ו] נרגן', 'שנאמר (ויקרא כז לב) [ו] כל', 'שנאמר (דברים י"ד) [לא] תתגודדו',  # a word is
        'בשמות (י"ג) [לא] תאכל', 'לא להסקה (ב)[כ]עצים', 'הו(א)[ה] ליה',
        'במעדני מלך (דף ס"ו ע"ב) [ברכות פ"ח סימן ג\']', '(ב"מ דף צ.) [שבת דף נג.]',  # another citation
        'ב"ב (קס"ח ע"א) [ופרק ג\'] דנדרים', 'בסוכה (כח.) [וע"ע לקמן כז.]',
        'בשמות רבה (פ"ג) [12] אמרו',  # a note
        'בשיר השירים רבה (פ"ב) [מט, ב] שם',  # another edition's page
        'כתובות (כב.) [ונפק"מ רק אחרי]', 'שבת (לא ע"א) ועוד [לב ע"א]', 'שבת [לא ע"א] (לב ע"א)',
    )

    def test_the_new_reading_stands_alone(self):
        for line, expected in self.CORRECTED:
            with self.subTest(line=line):
                self.assertEqual(' '.join(read(line).split()).replace(' )', ')').replace('( ', '('), expected)
                self.assertEqual(len(lb.corrected_line(line)), len(line))

    def test_what_is_no_correction_is_as_printed(self):
        for line in self.KEPT:
            with self.subTest(line=line):
                self.assertEqual(lb.corrected_line(line), line)

    def test_what_is_in_a_tag_is_not_printed(self):
        for value in ('"x > (שבת לא ע&quot;א)"', "'x > (שבת לא.)'", '"א < ב"', '"לד."', ' "[דף ב]"'):
            line = f'אמרו <span class="x" title={value}>דבר</span> (שבת לב.) ועוד'
            with self.subTest(line=line):
                clean = lb.without_words_in_tags(line)
                self.assertEqual(len(clean), len(line))
                self.assertEqual(lb._pa_view(clean)[0], 'אמרו דבר (שבת לב.) ועוד')
                self.assertIn('class="x"', clean)
                self.assertEqual(clean[clean.index('>'):], line[-len(clean[clean.index('>'):]):])

    def test_only_tags_are_touched(self):
        for line in ('א = "ב > ג" ועוד', 'רש"י (שבת לא.) <b>דבר</b>', 'א < ב = "ג"', '<i class="footnote">עיין (שבת לא.)</i>',
                     '<i class="footnote>צ ועוד'):  # never closed
            with self.subTest(line=line):
                self.assertEqual(lb.without_words_in_tags(line), line)

    def test_time_is_linear(self):
        for piece in ('<a="', "<a='", '(פ"ג) [', '(פ"ג)<b> ', '(' * 5, '<i a="א"', ') &nbsp;', '(דף דף דף'):
            for read in (lb.without_words_in_tags, lb.corrected_line):
                started = time.perf_counter()
                read(piece * 4000)
                self.assertLess(time.perf_counter() - started, 3, (piece, read.__name__))


class QuoteTargetIndexTest(unittest.TestCase):
    SEGMENTS = [(f'Text 1:{i + 1}', (f'מלה{a}{b}', 'משותפת', f'תיבה{b}{a}', 'לא')) for i, (a, b) in enumerate(
        (a, b) for a in 'אבגדהזחט' for b in 'כלמנסעפצ')]

    def test_an_indexed_target_answers_as_one_looked_through(self):
        words = [lb._qe_target_forms(word) for _, segment in self.SEGMENTS for word in (*segment, 'נעדרת')]
        indexed = lb._QuoteTarget(self.SEGMENTS)
        while indexed._places is None:
            indexed.places(words[0])
        with mock.patch.object(lb, '_QE_INDEX_WORTH', float('inf')):
            searched = lb._QuoteTarget(self.SEGMENTS)
            for forms in words:
                self.assertEqual(list(indexed.places(forms)), searched.places(forms))
            self.assertIsNone(searched._places)

    def test_a_target_asked_often_is_not_looked_through_each_time(self):
        target = lb._QuoteTarget(self.SEGMENTS)
        forms = lb._qe_target_forms('נעדרת')
        for _ in range(lb._QE_INDEX_WORTH * target.size // len(self.SEGMENTS) + 1):
            target.places(forms)
        self.assertEqual(target._keys, ())  # the segments are not looked through again


if __name__ == '__main__':
    unittest.main()
