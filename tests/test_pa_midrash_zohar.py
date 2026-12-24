"""Printed addresses of the midrashim and of the Zohar, in a bracket or after the Zohar's name."""
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_books as lb

# (chapter, sections) of the works the tests cite; any other name exists.
SECTIONS = {'Bereshit Rabbah': {4: 7, 8: 13, 12: 16, 63: 14, 84: 22, 88: 7, 96: 5}, 'Shemot Rabbah': {1: 36, 3: 17, 7: 4}}
DAPIM = {
    (1, 92): (('Noach', '', 'Zohar, Noach 1:1-9'),),
    (1, 315): (('Vayetzei', '', 'Zohar, Vayetzei 24:244-25:254'),),
    (2, 133): (('Beshalach', '', 'Zohar, Beshalach 33:484-34:486'), ('Yitro', '', 'Zohar, Yitro 1:1-8')),
    (2, 355): (('Terumah', '', 'Zohar, Terumah 1:9'),),
    (3, 243): (('Nasso', '', 'Zohar, Nasso 2:5'), ('Nasso', "Ra'ya Mehemna", "Zohar, Nasso, Ra'ya Mehemna 1:2")),
    (3, 7): (('Vayikra', '', 'Zohar, Vayikra 5:1'),),
}


class _Ref:
    def __init__(self, name):
        match = re.fullmatch(r'(.*) (\d+)(?::(\d+))?(?:-(\d+))?', name)
        if match and match[1] in SECTIONS:
            last = SECTIONS[match[1]].get(int(match[2]))
            if last is None or int(match[4] or match[3] or 1) > last:
                raise ValueError(name)
        self.name = name
        self.index = types.SimpleNamespace(title=name.split(',')[0].rsplit(' ', 1)[0], categories=[], dependence=None)
        self.index_node = None

    def normal(self):
        return self.name


class _Case(unittest.TestCase):
    source = 'פרי צדיק'
    proven = touched = ()
    uneven = {}  # the chapters the editions cut apart have their own test
    scores = {}  # content words of the quotation that stand there, when not 5

    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        for name, value in (
                ('target_has_text', lambda _ref: True), ('_pa_zohar_dapim', lambda: DAPIM),
                ('_pa_yalkut_ranges', lambda: {'Vayera': ('Yalkut Shimoni on Torah', 82, 101),
                                               'Shoftim': ('Yalkut Shimoni on Torah', 907, 923),
                                               'Judges': ('Yalkut Shimoni on Nach', 37, 76),
                                               'Psalms': ('Yalkut Shimoni on Nach', 613, 889)}),
                ('_PA_RABBAH_UNEVEN', self.uneven), ('_pa_mz_touches', lambda _bracket, ref, _others: ref.normal() in self.touched),
                ('_pa_mz_sides', lambda _bracket: [()] if self.proven else []),
                ('_pa_mz_score', lambda _bracket, ref, proof=True: (
                    self.scores.get(ref.normal(), 5) if ref.normal() in self.proven else 0)),
                ('_pa_mz_quoted', lambda _bracket, refs: next(
                    (ref for ref in refs if ref is not None and ref.normal() in self.proven), None))):
            mock.patch.object(lb, name, value).start()

    def cites(self, text, address_pass=None):
        return [(text[s:e], ref.normal()) for s, e, ref in (address_pass or lb.printed_address_citations)(
            text, (), _Ref, source_title=self.source)]

    def check(self, cases, address_pass=None):
        for text, *expected in cases:
            with self.subTest(text=text):
                self.assertEqual([target for _, target in self.cites(text, address_pass)], expected)


class MidrashTest(_Case):
    def test_rabbah_forms(self):
        self.check((
            ('אמרו ז"ל (ב"ר פס"ג ב\')', 'Bereshit Rabbah 63:2'),
            ('במדרש (ש"ר ג, ט)', 'Shemot Rabbah 3:9'),
            ('ז"ל (שמו"ר פר\' ג\')', 'Shemot Rabbah 3'),
            ('ז"ל (ויק"ר ט, ג)', 'Vayikra Rabbah 9:3'),
            ('ז"ל (במד"ר פי"ד ג)', 'Bamidbar Rabbah 14'),
            ('ז"ל (שמו"ר פ"א סכ"ט)', 'Shemot Rabbah 1:29'),
            ('ז"ל (בראשית רבה פרשה ח)', 'Bereshit Rabbah 8'),
            ('ז"ל (שמות רבה פרשה א סימן ד)', 'Shemot Rabbah 1:4'),
            ('ז"ל (ש"ר ריש פ"ג)', 'Shemot Rabbah 3'), ('ז"ל (שמות רבה פרשה א\' פסקא ז\')', 'Shemot Rabbah 1:7'),
            ('ז"ל (שהש"ר פ"א פסוק ט\')', 'Shir HaShirim Rabbah 1:9'), ('ז"ל (ש"ר פ"א פסוק ט\')',),
            ('ז"ל (שמות רבה א, כח-כט)', 'Shemot Rabbah 1:28-29'),
            ('ז"ל (מד"ר וארא פרשה ז)', 'Shemot Rabbah 7'), ('ז"ל (מ"ר שמות פ"ז)', 'Shemot Rabbah 7'),
            ('ז"ל (איכ"ר פתיחתא כד)', 'Eikhah Rabbah, Petichta 24'),
            ('ז"ל (שהש"ר פ"ד וקה"ר פ"ז)', 'Shir HaShirim Rabbah 4', 'Kohelet Rabbah 7'),
            ('ז"ל (ב"ר ח, ה; יב, ג)', 'Bereshit Rabbah 8:5', 'Bereshit Rabbah 12:3'),
            ('ז"ל (ש"ר פ"א ופ"ג)', 'Shemot Rabbah 1', 'Shemot Rabbah 3'),
        ))

    def test_rabbah_perturbations(self):
        self.assertEqual(self.cites('טקסט [עיין <b>ב״ר</b>  פס״ג ב׳.] ועוד'), [('ב״ר</b>  פס״ג ב׳', 'Bereshit Rabbah 63:2')])
        self.assertEqual(self.cites("(ב''ר פס''ג ב')"), [("ב''ר פס''ג ב'", 'Bereshit Rabbah 63:2')])
        self.check((
            ('(ב"ר פס"ג ב\' ובדפוס)',),  # an unknown word
            ('(ב"ר פס"ג פי"ט)',),
            ('(ב"ר יב, יז)',),  # no such section
            ('(ב"ר נח)',), ('(ב"ר פ\' נח)',), ('(ויק"ר פ\' צו)',),  # a name, not a number
            ('(ב"ר פ\' וארא פ"ח ה)',),  # a portion of another book
            ('(מ"ר וארא פרשה ג)',), ('(ב"ר וירא פי"ב)',),  # the third within the portion
            ('(איכ"ר שם)',), ('(ש"ר ג שם)',),
            ('(ב"ר ח, ה; יב)', 'Bereshit Rabbah 8:5'),  # chapter 12 or section 12
            ('ב"ר פס"ג ב\'',),
        ))

    def test_a_fused_single_letter_may_be_eighty_more(self):
        self.check((('(ב"ר פ"ד ה)',), ('(ב"ר פ"ד)',), ('(ב"ר פ"ד יב)', 'Bereshit Rabbah 84:12'),
                    ('(ב"ר פ"ח ט)', 'Bereshit Rabbah 8:9'), ('(ב"ר פרשה ד ה)', 'Bereshit Rabbah 4:5')))
        self.proven = ('Bereshit Rabbah 84:5',)
        self.check((('(ב"ר פ"ד ה)', 'Bereshit Rabbah 84:5'),))

    def test_a_portion_tells_the_fused_letter(self):
        self.check((('(ב"ר וישב פ"ד ה)', 'Bereshit Rabbah 84:5'), ('(ב"ר בראשית פ"ד ה)',)))

    def test_the_quotation_moves_a_section_by_the_edition(self):
        self.proven = ('Shemot Rabbah 7:4',)
        self.check((('(שמו"ר ז, ב)', 'Shemot Rabbah 7:4'), ('(שמו"ר ז, ד)', 'Shemot Rabbah 7:4'),
                    ('(שמו"ר ז, ב; ז, ג)', 'Shemot Rabbah 7:2', 'Shemot Rabbah 7:3')))
        self.scores = {'Shemot Rabbah 7:4': 4}  # perhaps the verse that both sections open with
        self.check((('(שמו"ר ז, ב)', 'Shemot Rabbah 7'),))
        self.proven, self.scores = ('Shemot Rabbah 7:4', 'Shemot Rabbah 7:2'), {'Shemot Rabbah 7:4': 6}
        self.check((('(שמו"ר ז, ב)', 'Shemot Rabbah 7:2'), ('(שמו"ר ז, ג)', 'Shemot Rabbah 7')))
        self.scores = {'Shemot Rabbah 7:4': 8}
        self.check((('(שמו"ר ז, ב)', 'Shemot Rabbah 7:4'),))

    def test_the_quotation_moves_a_chapter(self):
        self.proven = ('Vayikra Rabbah 16',)
        self.check((('(ויק"ר פט"ו)', 'Vayikra Rabbah 15'),))
        self.scores = {'Vayikra Rabbah 16': 6}
        self.check((('(ויק"ר פט"ו)', 'Vayikra Rabbah 16'), ('(ויק"ר פי"א)', 'Vayikra Rabbah 11'),
                    ('(ויק"ר פט"ו ופט"ז)', 'Vayikra Rabbah 15', 'Vayikra Rabbah 16')))

    def test_a_chapter_the_editions_cut_apart(self):
        with mock.patch.object(lb, '_PA_RABBAH_UNEVEN', {'Bereshit Rabbah': {63}}):
            self.check((('(ב"ר ס"ג, א)', 'Bereshit Rabbah 63'), ('(ב"ר י"ב, א)', 'Bereshit Rabbah 12:1'),
                        ('(ב"ר ס"ג, א-ב)', 'Bereshit Rabbah 63')))
            self.proven = ('Bereshit Rabbah 63:1',)
            self.check((('(ב"ר ס"ג, א)', 'Bereshit Rabbah 63:1'),))

    def test_the_verse_of_a_scroll_must_be_proven(self):
        self.check((('(קה"ר ד, ט)', 'Kohelet Rabbah 4'), ('(איכ"ר א, ב)', 'Eikhah Rabbah 1')))
        self.proven = ('Kohelet Rabbah 4:9',)
        self.check((('(קה"ר ד, ט)', 'Kohelet Rabbah 4:9'),))

    def test_the_arukh_counts_bereshit_rabbah_apart(self):
        self.source = 'ספר הערוך'
        self.check((('(ב"ר פס"ג)',), ('(ויק"ר פס"ג)', 'Vayikra Rabbah 63')))

    def test_other_midrashim(self):
        self.check((
            ('(פדר"א פמ"ח)', 'Pirkei DeRabbi Eliezer 48'), ('(פדר"א פנ"ח)',),
            ('(שוחר טוב מזמור צ"א)', 'Midrash Tehillim 91'), ('(תהלים צ"א)',),
            ('(אבות דר"נ פרק ד)', 'Avot DeRabbi Natan 4'),
            ('(תדב"א רבה פ"ט)',), ('(תדב"א פ"ט)',),
            ('(פסיקתא רבתי פ"ל)',),
            ('(ספרי במדבר קכב)', 'Sifrei Bamidbar 122'), ('(ספרי דברים כג)',),
            ('(ספרי דברים פיסקא כג)', 'Sifrei Devarim 23'), ('(שוח"ט פ"א)',),
            ('(ת"כ צו פרשה א\' ה"ח)',),
            ('(ת"כ ויקרא פרשה ב)',), ('(ת"כ אמור ט)',),
            ('(ילק"ש וירא רמז פ"ב)', 'Yalkut Shimoni on Torah 82'), ('(ילק"ש וירא רמז קל)',),
            ('(ילק"ש שופטים רמז מ)', 'Yalkut Shimoni on Nach 40'),
            ('(ילקוט תהלים רמז תרי"ג)', 'Yalkut Shimoni on Nach 613'), ('(ילקוט שמעוני רמז קלד)',),
        ))

    def test_a_tanna_debei_eliyahu_chapter_must_be_proven(self):
        self.proven = ('Tanna DeBei Eliyahu Rabbah 9',)
        self.check((('(תדב"א רבה פ"ט)', 'Tanna DeBei Eliyahu Rabbah 9'), ('(תדב"א רבה פ"ח)',), ('(תדב"א רבה פ"ה)',), ('(תדב"א פ"ט)',)))

    def test_a_sifra_address_must_be_proven(self):
        self.proven = ('Sifra, Tzav, Section 1:8', 'Sifra, Emor, Chapter 9')
        self.check((('(ת"כ צו פרשה א\' ה"ח)', 'Sifra, Tzav, Section 1:8'), ('(תו"כ אמור פרק ט)', 'Sifra, Emor, Chapter 9'),
                    ('(ת"כ אמור פרשה ט)',)))

    def test_tanchuma_has_two_editions(self):
        self.check((('(תנחומא וירא ה)',), ('(תנחומא ישן וירא ה)', 'Midrash Tanchuma Buber, Vayera 5')))
        self.proven = ('Midrash Tanchuma, Vayera 5',)
        self.check((('(תנחומא וירא סי\' ה)', 'Midrash Tanchuma, Vayera 5'),))

    def test_a_commentator_before_the_bracket_owns_the_address(self):
        self.check((('כתב המתנות כהונה (ב"ר פס"ג ב\')',), ('ועיין ביפה תואר (ב"ר פס"ג ב\')',),
                    ('פירש מהרז"ו שם (ב"ר פס"ג ב\')',), ('וכתב הנזר הקדש (ב"ר פס"ג ב\')',),
                    ('כמו שאמר רבי יוסף (ב"ר פס"ג ב\')', 'Bereshit Rabbah 63:2')))

    def test_name_before_the_bracket(self):
        self.check((
            ('ובפרקי דרבי אליעזר (פרק לד) אין', 'Pirkei DeRabbi Eliezer 34'),
            ('ובאבות דרבי נתן (פי"ז): וכל', 'Avot DeRabbi Natan 17'), ('במדרש תהלים (פרק ה)', 'Midrash Tehillim 5'),
            ('בבראשית רבה (ח, ה)', 'Bereshit Rabbah 8:5'), ('שבשמו"ר [פ"ג ט\']', 'Shemot Rabbah 3:9'),
            ('הבראשית רבה (פרשה ח), ובב"ר שם (פי"ב ג\')', 'Bereshit Rabbah 8', 'Bereshit Rabbah 12:3'),
            ('בשמות רבה (פ"א; ג, ט)', 'Shemot Rabbah 1', 'Shemot Rabbah 3:9'),
            ('המדרש רבה ויקרא (פי"א)', 'Vayikra Rabbah 11'), ('במד"ר (וארא פ"ז)', 'Shemot Rabbah 7'),
            ('בשמות רבה (ג)', 'Shemot Rabbah 3'), ('בב"ר (בראשית פרשה ח)', 'Bereshit Rabbah 8'),
            ('במ"ר (שמות ג, ט)', 'Shemot Rabbah 3:9'), ('בשמות רבה (שמות ג, ט)',), ('בב"ר (בראשית מ"ט)',),  # the verse
            ('בב"ר (פ"ד ה)',), ('בב"ר (יב, יז)',),  # as "(ב"ר פ"ד ה)", "(ב"ר יב, יז)"
            ('וברבה (פ"א)',), ('רב ספרא (פ"ח)',), ('בספרי (פ"ח)',), ('באבות (פ"ב)',), ('בב"ר וכן פירש רש"י (ח, ה)',),
            ('בש"ר (ב) יוחאי',), ('בש"ר (כ"ח:)',), ('כתב המתנות כהונה בב"ר (ח, ה)',), ('בב"ר (שם)',),
            ('בבראשית רבה (סוטה ה.)',), ('בב"ר (ח, ה ובהערה)',),
        ), lb.midrash_named_citations)
        self.assertEqual(self.cites('\U0001F600 ב<b>ב״ר</b>&nbsp;(ח, ה) ועוד', lb.midrash_named_citations),
                         [('ב״ר</b>&nbsp;(ח, ה)', 'Bereshit Rabbah 8:5')])

    def test_a_final_letter_is_its_number(self):
        self.check((('(ויק"ר פ"ך ה)', 'Vayikra Rabbah 20:5'), ('(ראה ערך הדחה; ויק"ר פ"ך)', 'Vayikra Rabbah 20'),
                    ('(שוחר טוב מזמור ך\')', 'Midrash Tehillim 20'), ('(שוחר טוב מזמור שם)',)))
        self.check((('בפרקי דר"א (פ"ך)', 'Pirkei DeRabbi Eliezer 20'),), lb.midrash_named_citations)

    def test_midrash_rabbah_without_its_book_must_be_proven(self):
        cases = 'במ"ר (פ"ז)', 'במד"ר (ז, ד)', 'במדרש רבה (פ"ז)', 'ובמד"ר שם (פ"ז)'
        self.check([(text,) for text in cases], lb.midrash_named_citations)
        self.proven = ('Shemot Rabbah 7', 'Shemot Rabbah 7:4')
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(self.cites(text, lb.midrash_named_citations)[0][1][:15], 'Shemot Rabbah 7')

    def test_a_midrash_named_before_the_bracket_governs_its_numbers(self):
        for text, numbers, wrong, right in (
                ('ובפרקי דר\' אליעזר (פרק לד) אין', 'פרק לד', 'Exodus 34', 'Pirkei DeRabbi Eliezer 34'),
                ('דבב"ר [ח, ה] אמר', 'ח, ה', 'Isaiah 8:5', 'Bereshit Rabbah 8:5'),
                ('באבות דרבי נתן (פל"א מ"ג) אמר', 'פל"א מ"ג', 'Genesis 31:43', False),
                ('במ"ר (פי"א, ב) אמר', 'פי"א, ב', 'Genesis 11:2', False),
                ('בבראשית רבה (ח, ה) אמר', 'ח, ה', 'Bereshit Rabbah 8:5', None),
                ('בת"כ (וע"ע ב"ב ק"כ א\') אמר', 'ב"ב ק"כ א\'', 'Bava Batra 120a', None),  # a work of its own
                ('ולשון תורת כהנים (בהר כה, לט) אמר', 'בהר כה, לט', 'Leviticus 25:39', None)):
            with self.subTest(text=text), mock.patch.object(lb, '_qe_holds_run', lambda *_: False):
                start = text.index(numbers)
                found = lb.named_book_ref(text, start, start + len(numbers), _Ref(wrong), lb.named_before_readings(text, _Ref))
                self.assertEqual(found and found[2].normal(), right)


class ZoharTest(_Case):
    def test_forms(self):
        self.check((
            ('(זח"א מו:)', 'Zohar, Noach 1:1-9'), ('(זח"א קנ"ח א\')', 'Zohar, Vayetzei 24:244-25:254'),
            ('(זוהר ח"ב קע"ח ע"א)', 'Zohar, Terumah 1:9'), ('[זהר חלק א דף מו ע"ב]', 'Zohar, Noach 1:1-9'),
            ('(זוהר ויצא קנח.)', 'Zohar, Vayetzei 24:244-25:254'),
            ('(זח"א מו:, קנח.)', 'Zohar, Noach 1:1-9', 'Zohar, Vayetzei 24:244-25:254'),
            ('(זח"א מו: ח"ב קעח.)', 'Zohar, Noach 1:1-9', 'Zohar, Terumah 1:9'), ('(זח"א מו:; ח"ב קעח.)', 'Zohar, Noach 1:1-9', 'Zohar, Terumah 1:9'),
        ))
        self.assertEqual(self.cites("טקסט [ע' <i>זח''א</i> מ״ו ע״ב.]"), [("זח''א</i> מ״ו ע״ב", 'Zohar, Noach 1:1-9')])

    def test_abstentions(self):
        self.check((
            ('(זח"א מו)',), ('(זוהר מו:)',), ('(זוהר ויצא מו:)',), ('(זח"א ע"ב)',), ('(זח"ג ד\' ע"א)',),
            ('(זוהר חדש מו:)',), ('(זח"ב סז.)',), ('(זח"א מו: בהקדמה)',), ('(ז"ח מו:)',), ('(מקדש מלך זח"א מו:)',)))

    def test_boundary_and_inner_texts(self):
        self.check((('(זוהר יתרו ח"ב סז.)', 'Zohar, Yitro 1:1-8'),
                    ('(זח"ג קכב. ברע"מ)', "Zohar, Nasso, Ra'ya Mehemna 1:2"),
                    ('ברעיא מהימנא (זח"ג קכב.)', "Zohar, Nasso, Ra'ya Mehemna 1:2"),
                    ('(זח"א מו: בתוספתא)', 'Zohar, Noach 1:1-9')))
        # Ra'ya Mehemna stands on the page too: the Zohar's own text needs a word for it.
        self.check((('(זוה"ק ח"ג דף קכב.)',), ('(זח"ג קכב.) ברע"מ', "Zohar, Nasso, Ra'ya Mehemna 1:2"),
                    ('(זח"ג קכב.) ר"מ אומר',)))
        self.touched = ('Zohar, Nasso 2:5',)
        self.check((('(זוה"ק ח"ג דף קכב.)', 'Zohar, Nasso 2:5'),))
        self.proven = ('Zohar, Beshalach 33:484-34:486',)
        self.check((('(זח"ב סז.)', 'Zohar, Beshalach 33:484-34:486'),))

    def test_name_before_the_bracket(self):
        self.check((
            ('כמ"ש בזוהר (ח"א מו ע"ב) וז"ל', 'Zohar, Noach 1:1-9'),
            ('ואיתא בזוה"ק ח"ב (דף קעח.)', 'Zohar, Terumah 1:9'),
            ('בזוהר הקדוש פרשת ויצא (קנח.)', 'Zohar, Vayetzei 24:244-25:254'),
            ('בזח"א (מו:)', 'Zohar, Noach 1:1-9'),
            ('בתיקוני הזוהר (ח"א מו:)',), ('ובביאורי הזוהר (ח"א מו:)',), ('פירוש על הזוהר (ח"א מו:)',),
            ('בזוהר (מו:)',), ('בזוהר חדש (ח"א מו:)',), ('בזוהר וכן פירש רש"י (ח"א מו:)',),
            ('בזוהר (ח"א מו: ובהערה)',),
        ), lb.zohar_name_citations)

    def test_odd_input_never_raises(self):
        for text in ('בזוהר (' * 800, 'זח"א ' * 3000 + '(', '(זח"א ' + "מו:, " * 500 + ')', '(זוהר ח"א ''"")', '(ב"ר פ")',
                     '(תנחומא)', "(ז')", '\U0001F600(זח"א מו:)', '(<b>זח"א', 'בזוהר&nbsp;(&nbsp;)', ''):
            lb.printed_address_citations(text, (), _Ref)
            lb.zohar_name_citations(text, (), _Ref)

    def test_through_process_batch(self):
        linker = types.SimpleNamespace(bulk_link=lambda *_a, **_k: [types.SimpleNamespace(resolved_refs=[])])
        text = '\U0001F600 ואיתא בזוה"ק (ח"א מו:) ובמדרש (ב"ר פס"ג ב\')'
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'x'), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=_Ref)[0]
        units = text.encode('utf-16-le')
        self.assertEqual(sorted((units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref) for r in records),
                         [('ב"ר פס"ג ב\'', 'Bereshit Rabbah 63:2'), ('ח"א מו:', 'Zohar, Noach 1:1-9')])



class PageDivisionTest(_Case):
    """The library's division of the Zohar into pages, and links of the resolver that misread it."""
    PAGES = {
        (3, 445): (('Pinchas', '', 'Zohar, Pinchas 32:178-35:188'),),
        (3, 447): (('Pinchas', '', 'Zohar, Pinchas 39:209'),),
        (3, 448): (('Pinchas', '', 'Zohar, Pinchas 39:210-214'),),
        (3, 449): (('Pinchas', '', 'Zohar, Pinchas 39:215'),),
        **DAPIM}

    def setUp(self):
        super().setUp()
        mock.patch.object(lb, '_pa_zohar_dapim', lambda: self.PAGES).start()

    def page(self, text, anchor, target):
        at = text.index(anchor)
        ref = lb.zohar_page_ref(_Ref(target), text, at, at + len(anchor), _Ref)
        return ref and ref.normal()

    def test_words_that_another_passage_has_too(self):
        """Where the count of pages is doubtful, the page's own passage stands if it has the words."""
        quote, own, near = 'איתא "ובזרוע עזו אלו תפלין" בזוהר ח"ג רכ"ד ע"א', 'Zohar, Pinchas 39:209', 'Zohar, Pinchas 39:210-214'
        for holds, target, expected in (((own, near), own, own), ((), own, None), ((own, near), near, None)):
            with self.subTest(holds=holds, target=target), mock.patch.object(
                    lb, '_pa_mz_sides', lambda _bracket: [()]), mock.patch.object(
                    lb, 'quote_evidence', lambda tokens, ref, **_: types.SimpleNamespace(proves=ref.normal() in holds)), mock.patch.object(
                    lb, '_qe_holds_run', lambda tokens, ref: ref.normal() in holds):
                self.assertEqual(self.page(quote, 'בזוהר ח"ג רכ"ד ע"א', target), expected)

    def test_a_link_opens_the_printed_page(self):
        wrong = 'Zohar, Pinchas 39:215'
        for text, anchor in (('וכ"כ בזוהר ח"ג רכ"ג ע"א ודו"ק', 'זוהר ח"ג רכ"ג ע"א'), ('(<b>זוהר</b> ח״ג רכג.)', 'זוהר</b> ח״ג רכג.'),
                             ('(זח"ג רכ"ג א\')', '(זח"ג רכ"ג א\')')):
            with self.subTest(text=text):
                self.assertEqual(self.page(text, anchor, wrong), 'Zohar, Pinchas 32:178-35:188')
        right = 'Zohar, Pinchas 32:178-35:188'
        self.assertEqual(self.page('זוהר ח"ג רכ"ג ע"א', 'זוהר ח"ג רכ"ג ע"א', right), right)

    def test_only_a_whole_address_is_judged(self):
        for text in ('זוהר פנחס', 'שם ע"א', 'זוהר ח"ג רכ"ג ע"א ד"ה', '', ')', 'זוהר ח"ג תתק ע"א'):
            with self.subTest(text=text):
                self.assertEqual(self.page(f'דבר {text} דבר', text, 'Zohar, Noach 1:1-9'), 'Zohar, Noach 1:1-9')

    def test_a_doubtful_page_needs_the_quotation(self):
        text = 'איתא בזוהר (ח"ג רכד.) פלוני'
        self.assertEqual(self.cites(text, lb.zohar_name_citations), [])
        self.assertIsNone(self.page('זח"ג רכד. פלוני', 'זח"ג רכד.', 'Zohar, Pinchas 39:209'))
        self.proven = ('Zohar, Pinchas 39:215',)
        with mock.patch.object(lb, '_pa_mz_quoted', lambda _bracket, refs: next(
                (ref for ref in refs if ref is not None and ref.normal() in self.proven), None)):
            self.assertEqual([t for _, t in self.cites(text, lb.zohar_name_citations)], ['Zohar, Pinchas 39:215'])

    def test_a_note_is_found_by_its_own_mark(self):
        marks = {'Mishnah Berurah 308:34': 33, 'Mishnah Berurah 308:35': 34, 'Mishnah Berurah 308:33': 32,
                 'Mishnah Berurah 307:34': 34}
        with mock.patch.object(lb, '_note_mark', lambda normal: marks.get(normal)):
            for anchor in ('מ"ב סי\' ש"ח סקל"ד', 'שח ס"ק ל״ד', 'סי\' ש"ח ס"ק לד', '(שח, לד)'):
                with self.subTest(anchor=anchor):
                    self.assertEqual(lb.marked_note_ref('Mishnah Berurah 308:34', anchor), 'Mishnah Berurah 308:35')
            marks.update({'Mishnah Berurah 645:20': 19, 'Mishnah Berurah 645:21': 20, 'Mishnah Berurah 645:340': 339,
                          'Mishnah Berurah 645:341': 340})
            for anchor in ('מ"ב תרמ"ה סק"ך', 'תרמ"ה ס"ק כ\''):  # a final letter counts as its own
                with self.subTest(anchor=anchor):
                    self.assertEqual(lb.marked_note_ref('Mishnah Berurah 645:20', anchor), 'Mishnah Berurah 645:21')
            self.assertEqual(lb.marked_note_ref('Mishnah Berurah 645:340', 'מ"ב שם'), 'Mishnah Berurah 645:340')
            for target, anchor in (('Mishnah Berurah 307:34', 'סקל"ד'), ('Mishnah Berurah 308:34', 'שם ד"ה משום'),
                                   ('Mishnah Berurah 308:60', 'סק"ס'), ('Mishnah Berurah 308', 'סי\' ש"ח'),
                                   ('Shabbat 34a', 'לד.')):
                self.assertEqual(lb.marked_note_ref(target, anchor), target)
            # The Mishnah Berurah named in the address itself is no note of the other's.
            self.assertEqual(lb.marked_note_ref('Mishnah Berurah 308:34', 'ובסימן ש"ח במ"ב סקל"ד', 'ובשער הציון שם '),
                             'Mishnah Berurah 308:35')
            for before in ('ממש"כ בשעה"צ (', 'ועיין בשער הציון שם ', 'שעה״צ סי\' ש"ז '):
                self.assertIsNone(lb.marked_note_ref('Mishnah Berurah 307:34', 'ס"ק ל"ד', before))
            for before in ('בשעה"צ ס"ק עח ובסי\' רנג ', 'שעה"צ שם. עי\' ', 'במ"ב ('):
                self.assertEqual(lb.marked_note_ref('Mishnah Berurah 307:34', 'מ"ב ס"ק ל"ד', before), 'Mishnah Berurah 307:34')


if __name__ == "__main__":
    unittest.main()
