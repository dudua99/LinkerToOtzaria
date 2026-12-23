"""What a line prints once its tags and its editor's corrections are read: the rules, each with what it must not touch."""
import itertools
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
        ('וכן כתוב בסימן (קי"א) [רי"ג] שבשאלת', 'וכן כתוב בסימן (רי"ג) שבשאלת'),
        ('בזוהר ויקהל (דף (כ"ז) [ר"ז] ע"ב) ועוד', 'בזוהר ויקהל (דף ר"ז ע"ב) ועוד'),
        ('הבא על יבמתו (ס"ח) [ס"א ב\'] תני', 'הבא על יבמתו (ס"א ב\') תני'),
        ('פר"ח סי\' (נ"ז) [ס"ב]. ועוד', 'פר"ח סי\' (ס"ב). ועוד'),
        ('או"ח סימן (קע"ד) [ס"ב] ועוד', 'או"ח סימן (ס"ב) ועוד'),
        ('או"ח סימן (ק"ב) [ע"ב] ועוד', 'או"ח סימן (ע"ב) ועוד'),
        ('או"ח (קע"ד) [צ"ל ס"ב] ועוד', 'או"ח (צ"ל ס"ב) ועוד'),
        ('בחולין (ל"ח) [ס"ו] ועוד', 'בחולין (ס"ו) ועוד'), ('בזבחי\' (פ"ב) [ס"ב] ועוד', 'בזבחי\' (ס"ב) ועוד'),  # pages
        ('בתהלים (פ\' ט\') [ל"ז ט\'] ועוד', 'בתהלים (ל"ז ט\') ועוד'), ('בתהלים (ל"ז ט\') [פ\' ט\'] ועוד', 'בתהלים (פ\' ט\') ועוד'),
        ('בישעיהו (ד\' ט\') [ס"א י\'] ועוד', 'בישעיהו (ס"א י\') ועוד'),
        ('בתהלים (פ"ו) [מ"ו] ועוד', 'בתהלים (מ"ו) ועוד'), ('בתהלים (פ"ו א\') [מ"ו ד\'] ועוד', 'בתהלים (מ"ו ד\') ועוד'),
        ('בתהלים (פ"ב) [ס"ב] ועוד', 'בתהלים (ס"ב) ועוד'), ('בבראשית רבה (פ"א) [ס"א] ועוד', 'בבראשית רבה (ס"א) ועוד'),
        ('ביומא (כ"ה) [ס"ה] ע"א', 'ביומא (ס"ה) ע"א'), ('בחולין (ל"ח) [מ"א] ועוד', 'בחולין (מ"א) ועוד'),
        ('ש"ך ס"ק (נ"ח) [ס"ח]. ועוד', 'ש"ך ס"ק (ס"ח). ועוד'),
        ('בסימן תרע"ז (כ\') [ס"ד]. ועוד', 'בסימן תרע"ז (ס"ד). ועוד'), ('בסימן תקי"ד (ס"ב) [ס"ג] ועוד', 'בסימן תקי"ד (ס"ג) ועוד'),
        ('ועיין יו"ד (ק"ס) [קנ"ט סק"ו] ועוד', 'ועיין יו"ד (קנ"ט סק"ו) ועוד'),
        ('חו"מ (של"ג) [סימן של"א ס"א] ועוד', 'חו"מ (סימן של"א ס"א) ועוד'), ('פרק (כא) [כ] ועוד', 'פרק (כ) ועוד'),
        ('אמרינן (בפ"ק) [בפרק בתרא] דתענית', 'אמרינן (בפרק בתרא) דתענית'),
        ('בישעיהו (נ"ה ז\') [נ"א ח\'] ועוד', 'בישעיהו (נ"א ח\') ועוד'),
        ('בסימן רכ"ח (ס"ח) [סעיף י"ח] ועוד', 'בסימן רכ"ח (סעיף י"ח) ועוד'),
        ('הקצות החושן סימן(ת"ה) [ת"ו סק"ב] דאיסורי', 'הקצות החושן סימן(ת"ו סק"ב) דאיסורי'),
        ('בבא מציעא (ל ע"ב) [ע"א] ועוד', 'בבא מציעא (ל ע"א) ועוד'),  # only the side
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
        'רבינו (בפ\' מהג"מ) [בפי"ד מהל\' נזק"מ]',  # the names of hilkhot
        '(ע"ז מ"ו ע"ב) [ת"ש] כל', 'בכתובות (דף ע"ג) [ר"ח] אמר', 'מנחות (לא) [שלא] כתשן', 'ימתין (עד) [שמא] יבריא',  # words
        'בסוטה (דף ח) [נ"א ט]', 'בסוטה (ד\' ח) [נ"א ט]', 'בבראשית (ד) [ס"א ה]',  # other books
        'או"ח (סימן קפ"ב) [ס"ה]', 'או"ח (קפ"ב) [ס"ה]', 'או"ח (קפ"ב) [סעיף ה]',  # the se'if is added
        'בשו"ע או"ח (קע"ד) [ס"ב] יין', 'או"ח (ק"פ) [ס"ב]', 'או"ח (ס"א) [ס"ב]', 'בטור (קע"ד) [ס"ב]', 'בתשובת הרדב"ז (קע"ד) [ס"ב]',
        'או"ח (קע"ד ס"א) [ס"ב]', 'או"ח (סימן קע"ד ס"א) [ס"ב]', 'או"ח (קע"ד) [ס"ב סק"ה]', 'או"ח (קעד) [ב]', 'או"ח (קע"ד) [י"ב]',
        'במג"א (ס"ב) [סק"ג]', 'או"ח (ס"ב) [סעיף ג]', 'בראשית (טז) [ו]',
        'במשנה אבות (ג) [מ"ב]', 'במסכת כלאים פרק (ב) [מ"ג]', 'במשנה סוטה (פ"ג מ"ב) [מ"ד]',  # a mishnah
        'דתנן בסוטה (פ"ב) [מ"ג]', 'במשנה סוטה (פ"ג מ"ב) [י"ט ע"ב]', 'במשנה סוטה (ה\' ח\') [דף ט\']',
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

    def test_an_added_seif_is_no_siman(self):
        """At every siman: no number is where the rule changes."""
        for value in range(1, 698):
            letters = 'ת' * (value // 400) + next(
                each for each in (''.join(parts) for parts in itertools.product(('', *'קרש'), ('', *'יכלמנסעפצ'), ('', *'אבגדהוזחט', 'טו', 'טז')))
                if value % 400 == 0 and not each or each and lb._is_canonical_numeral(each) and lb._numeral(each) == value % 400)
            siman = f"{letters}'" if len(letters) == 1 else f'{letters[:-1]}"{letters[-1]}'
            for seif in 'אבגדהוזחט':
                with self.subTest(siman=siman, seif=seif):
                    for line in (f'או"ח ({siman}) [ס"{seif}] ועוד', f'או"ח (סימן {siman}) [ס"{seif}] ועוד', f'עיין תשובת מהרי"ל ({siman}) [ס"{seif}]'):
                        if not (siman.startswith('ס"') and 'תשובת' in line):
                            self.assertEqual(lb.corrected_line(line), line)
                    self.assertEqual(read(f'או"ח סימן ({siman}) [ס"{seif}] ועוד'), f'או"ח סימן (ס"{seif}) ועוד')

    def test_the_address_of_a_link(self):
        for target, line, expected in (
                ('Yoma 25', 'ביומא (כ"ה) [ס"ה] ע"א', 'Yoma 65'), ('Avodah Zarah 22b', '(כ"ב ע"ב) [כא:]', 'Avodah Zarah 21b'),
                ('Ketubot 95b', 'צ"ה (ע"ב) [ע"א]', 'Ketubot 95a'), ('Nedarim 41', '(דמ"א) [מג.]', 'Nedarim 43a'),
                ('Tosafot on Nazir 25', '(כ"ה) [לה, א]', 'Tosafot on Nazir 35a'), ('Makkot 10', '(ד"י) [דף י"ג]', 'Makkot 13'),
                ('Shabbat 87', '(פ"ז) [פ"ד ע"א]', 'Shabbat 84a'), ('Bava Batra 98', '(ד\' צ"ח) [צ"ז ע"ב]', 'Bava Batra 97b'),
                ('Makkot 2a:1-7a:13', '(בפ"ק) [בפ"ב]', None), ('Rosh Hashanah', '(ר"ה ר"ה) [ר"ח ר"ח]', None),
                ('Yoma 26', 'ביומא (כ"ה) [ס"ה]', None)):
            with self.subTest(target=target, line=line):
                self.assertEqual(lb.corrected_address(target, lb._cr_corrections(line)[0], True), expected)
        for target, line, expected in (
                ('Mishneh Torah, Forbidden Foods 10', '(פ"י) [פי"ד]', 'Mishneh Torah, Forbidden Foods 14'),
                ('Jerusalem Talmud Horayot 1:3', '(ה"ג) [ה"ח]', 'Jerusalem Talmud Horayot 1:8'),
                ('Mishnah Megillah 1', '(פ"ק) [פ"ב]', 'Mishnah Megillah 2'),
                ('Mishnah Demai 5', '(פ"ה) [פ"ד מ"א]', 'Mishnah Demai 4:1'),
                ("Sha'arei Teshuvah 582:5", '(סק"ה) [סק"ד]', "Sha'arei Teshuvah 582:4"),
                ('SMAG, Negative Commandments 67', '(ס"ז) [ס"ה דף י"ז ע"ד]', 'SMAG, Negative Commandments 65'),
                ("Shulchan Arukh, Yoreh De'ah 160", '(ק"ס) [קנ"ט סק"ו]', "Shulchan Arukh, Yoreh De'ah 159"),
                ('Shulchan Arukh, Orach Chayim 283', '(סימן רפ"ג) [סימן רצ"ג ס"ג]', 'Shulchan Arukh, Orach Chayim 293:3'),
                ("Shulchan Arukh, Yoreh De'ah 335:7", '(ס"ז) [ס"ו]', "Shulchan Arukh, Yoreh De'ah 335:6"),
                ('SMAG, Negative Commandments 21', '(כ"א) [פ"א]', None),  # 81, or chapter 1
                ('Isaiah 1:9', '(א:ט)[ב:ד]', 'Isaiah 2:4'), ('Genesis 4:2', "(ד' ב') [ד' ט']", 'Genesis 4:9'),
                ('Psalms 86:9', '(פ"ו ט\') [קכ"ז ט\']', 'Psalms 127:9'), ('Isaiah 6:9', '(פ"ו ט\') [פ"ז ט\']', 'Isaiah 7:9')):
            with self.subTest(target=target, line=line):
                self.assertEqual(lb.corrected_address(target, lb._cr_corrections(line)[0]), expected)

    def test_what_is_in_a_tag_is_not_printed(self):
        for value in ('"x > (שבת לא ע&quot;א)"', "'x > (שבת לא.)'", '"א < ב"', '"לד."', ' "[דף ב]"'):
            line = f'אמרו <span class="x" title={value}>דבר</span> (שבת לב.) ועוד'
            with self.subTest(line=line):
                clean = lb.without_words_in_tags(line)
                self.assertEqual(len(clean), len(line))
                self.assertEqual(lb._pa_view(clean)[0], 'אמרו דבר (שבת לב.) ועוד')
                self.assertIn('class="x"', clean)
                self.assertEqual(clean[clean.index('>'):], line[-len(clean[clean.index('>'):]):])

    def test_a_comment_is_not_printed(self):
        for comment in ('<!-- <span>(שבת לא ע"א)</span> -->', '<!-- הערה > (שבת לא ע"א) -->', '<!--(שבת לא.)-->', '<!--א\nב-->',
                        '<!--<span title="-->', '<!-->', '<!--->', '<!-- (שבת לא.) --!>', '<a title="<!-- (לא.)">'):
            with self.subTest(comment=comment):
                line = f'אמרו {comment}דבר (שבת לב.) <!--'
                clean = lb.without_words_in_tags(line)
                self.assertEqual(len(clean), len(line))
                self.assertEqual(lb._pa_view(clean)[0], 'אמרו דבר (שבת לב.) <!--')

    def test_only_tags_are_touched(self):
        for line in ('א = "ב > ג" ועוד', 'רש"י (שבת לא.) <b>דבר</b>', 'א < ב = "ג"', '<i class="footnote">עיין (שבת לא.)</i>',
                     '<i class="footnote>צ ועוד'):  # never closed
            with self.subTest(line=line):
                self.assertEqual(lb.without_words_in_tags(line), line)

    def test_time_is_linear(self):
        for piece in ('<a="', "<a='", '(פ"ג) [', '(פ"ג)<b> ', '(' * 5, '<i a="א"', '<!--', '<!-- -->', '-->', ') &nbsp;', '(דף דף דף'):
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
