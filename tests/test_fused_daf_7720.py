"""Otzaria/otzaria#7720: "ביבמות דל"ג" (tractate + "ד" fused to a daf numeral).

Sefaria's NER sometimes tags nothing at all for this address. The rule rebuilds
it from the text only under positive evidence, and never where a writer, another
work, a discourse abbreviation or an existing NER citation owns the words.
"""
import re
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS

LAST_AMUD = {'Yevamot': 244, 'Keritot': 56, 'Makkot': 48, 'Shabbat': 314, 'Sanhedrin': 226,
             'Chullin': 283, 'Bava Kamma': 238, 'Bava Metzia': 237, 'Ketubot': 224,
             'Pesachim': 242, 'Avodah Zarah': 152, 'Tamid': 66, 'Kiddushin': 164,
             'Sotah': 98, 'Berakhot': 127, 'Gittin': 180}
FIRST_AMUD = {'Tamid': 50}
class Chapter:
    def __init__(self, title, first, last):
        self.title, self.first, self.last = title, first, last

    def overlaps(self, ref):
        return (ref.index.title == self.title
                and ref.sections[0] <= self.last and self.first <= ref.toSections[0])


CHULLIN = ((Chapter('Chullin', 3, 52), {'פ"ק'}), (Chapter('Chullin', 53, 84), {'פ"ב'}))
BERAKHOT = ((Chapter('Berakhot', 3, 25), {'פ"ק'}), (Chapter('Berakhot', 26, 33), {'פ"ב'}),
            (Chapter('Berakhot', 34, 51), {'פ"ג'}))
BOOKS = (
    ('Yevamot', ('יבמות', "יב'", "יבמ'"), ()), ('Keritot', ('כריתות', "כר'"), ()),
    ('Makkot', ('מכות',), ()), ('Shabbat', ('שבת', "שב'"), ()), ('Sanhedrin', ('סנהדרין', "סנהדרי'"), ()),
    ('Chullin', ('חולין',), CHULLIN), ('Bava Kamma', ('ב"ק', 'בבא קמא'), ()),
    ('Bava Metzia', ('ב"מ', 'בבא מציעא', 'מציעא'), ()), ('Ketubot', ('כתובות',), ()),
    ('Pesachim', ('פסחים',), ()), ('Avodah Zarah', ('ע"ז', 'עבודה זרה'), ()), ('Tamid', ('תמיד',), ()),
    ('Kiddushin', ('קידושין', 'קדושין'), ()), ('Sotah', ('סוטה',), ()), ('Berakhot', ('ברכות',), BERAKHOT),
    ('Gittin', ('גיטין',), ()),
)


class DafRef:
    """A Bavli daf ("Yevamot 33") or amud ("Yevamot 33b"), within the tractate."""

    def __init__(self, text):
        match = re.fullmatch(r'(.+?) (\d+)([ab])?', text)
        if match is None or match[1] not in LAST_AMUD:
            raise ValueError(text)
        title, daf, amud = match[1], int(match[2]), match[3]
        first, last = 2 * daf - 1, 2 * daf
        if amud:
            first = last = first if amud == 'a' else last
        lo, hi = FIRST_AMUD.get(title, 3), LAST_AMUD[title]
        if last < lo or first > hi:
            raise ValueError(text)
        first, last = max(first, lo), min(last, hi)
        self.index = NS(title=title, categories=['Talmud', 'Bavli', 'Seder Nashim'],
                        dependence=None, base_text_titles=[])
        self.sections, self.toSections = [first], [last]
        self.value = text if first != last or amud else f'{title} {daf}{"a" if first % 2 else "b"}'

    def normal(self):
        return self.value

    def is_talmud(self):
        return True

    def is_empty(self):
        return False

    def is_range(self):
        return False

    def contains(self, other):
        return (self.index.title == other.index.title and self.sections <= other.sections
                and other.toSections <= self.toSections)


class FusedDafTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        lb._fused_daf_books.cache_clear()
        lb._fused_daf_pattern.cache_clear()
        self.addCleanup(lb._fused_daf_books.cache_clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_bavli_chapter_books', return_value=BOOKS).start()

    def links(self, text, ner=(), source=('DictaToOtzaria', 'אחיעזר חלק ג'), ibid=None):
        """Records of one line; ``ner`` is ((anchor, parts, refs), ...) for the NER citations."""
        cits = [citation(text, anchor, parts, [DafRef(r) for r in refs], failed=not refs)
                for anchor, parts, refs in ner]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey(*source), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=DafRef, ibid_context=ibid)[0]
        units = text.encode('utf-16-le')
        return [(units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref) for r in records]

    def sites(self, text):
        return [(text[s:e], f'{title} {daf}{"" if side is None else "ab"[side == "ב"]}')
                for s, e, title, daf, side in lb.fused_daf_sites(
                    text, lb._fused_daf_books(),
                    lambda t, d: lb._fused_daf_ref(t, d, None, DafRef) is not None)]

    def test_the_reported_achiezer_line(self):
        text = ('<b>ע"ד</b> הקושיא ביבמות דל"ג החליפו אטו ברשיעי עסקינן ועוד הא דתני ר\' חייא הרי כאן '
                'ט"ז חטאות, ושמעתי מאלופי ומיודעי הגאון ר\' חיים מוולאזין ע"פ המבואר בכריתות דכ"מ '
                'שאתה מוצא ב\' לאוין וכרת א\' חלק חטאת ביניהן, ועי\' מכות י"ד ובתוס\' שם וכן להלן בד"ג:')
        links = self.links(text, ner=[('מכות י"ד', [('NAMED', 'מכות'), ('NUMBERED', 'י"ד')], ['Makkot 14'])])
        self.assertIn(('ביבמות דל"ג', 'Yevamot 33'), links)
        self.assertIn(('מכות י"ד', 'Makkot 14'), links)
        self.assertFalse([link for link in links if link[1].startswith('Keritot')])
        self.assertEqual(len(links), 2)

    def test_printed_amud_marks_and_whole_daf(self):
        self.assertEqual(self.sites('ועיין ביבמות דל"ג ע"ב שהקשו'), [('ביבמות דל"ג ע"ב', 'Yevamot 33b')])
        self.assertEqual(self.sites('ועיין ביבמות דל״ג ע״א שהקשו'), [('ביבמות דל״ג ע״א', 'Yevamot 33a')])
        self.assertEqual(self.sites('ועיין ביבמות דל"ג: שהקשו'), [('ביבמות דל"ג:', 'Yevamot 33b')])
        self.assertEqual(self.sites('ועיין ביבמות דל"ג סע"א שהקשו'), [('ביבמות דל"ג סע"א', 'Yevamot 33a')])
        # A line-final ":" ends the paragraph; "." may end the sentence: the whole daf.
        self.assertEqual(self.sites('ועיין ביבמות דל"ג:'), [('ביבמות דל"ג', 'Yevamot 33')])
        self.assertEqual(self.sites('ועיין ביבמות דל"ג:<sup class="footnote-marker">1</sup>'
                                    '<i class="footnote">הערה כלשהי</i>'), [('ביבמות דל"ג', 'Yevamot 33')])
        self.assertEqual(self.sites('ועיין ביבמות דל"ג. שהקשו'), [('ביבמות דל"ג', 'Yevamot 33')])

    def test_lead_words_brackets_chapters_and_lists(self):
        for text, expected in (
            ('כדאיתא בחולין דמ"ו גבי', [('בחולין דמ"ו', 'Chullin 46')]),
            ('[כחולין דמ"ו א\' וברכות כ"ז א\']', [('כחולין דמ"ו', 'Chullin 46')]),
            ('דאין לו חזקה בבית [ככתובות דס"א ב\']', [('ככתובות דס"א', 'Ketubot 61')]),
            ('ש"ס ערוך (בב"ב דקנ"ב) בזכה', []),  # Bava Batra is not in this fixture
            ('והתם אמרינן (סוטה דמ"ח ע"ב) כשמת', [('סוטה דמ"ח ע"ב', 'Sotah 48b')]),
            ('והכי איתא בש"ס בפ"ק דחולין די"ג ע"ב והכי', [('דחולין די"ג ע"ב', 'Chullin 13b')]),
            ('כמבואר ביבמות דף ל"ג ובשבת דמ"א ובסנהדרין דפ"ה',
             [('ובשבת דמ"א', 'Shabbat 41'), ('ובסנהדרין דפ"ה', 'Sanhedrin 85')]),
            ('ועי\' בכתובות דנ"ז, ב"מ דצ"ו', [('בכתובות דנ"ז', 'Ketubot 57'), ('ב"מ דצ"ו', 'Bava Metzia 96')]),
            ('ועיין בב"ק דל"ג ובב"מ דס"ו', [('בב"ק דל"ג', 'Bava Kamma 33'), ('ובב"מ דס"ו', 'Bava Metzia 66')]),
            ('כדאיתא בתמיד דכ"ו', [('בתמיד דכ"ו', 'Tamid 26')]),
            ('והקשה מהא דמותיב תלמודא. בב"ק דס"ו אברייתא', [('בב"ק דס"ו', 'Bava Kamma 66')]),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.sites(text), expected)

    def test_abbreviations_that_spell_a_number(self):
        for text in (
            'ע"פ המבואר בכריתות דכ"מ שאתה מוצא',  # דכל מקום: not a canonical numeral
            'כמבואר בכריתות דל"ג',  # Keritot has 28 dapim
            'כמבואר בתמיד די"ב',  # Tamid starts at 25b
            'כמבואר ביבמות דס"ל',  # דסבירא ליה
            'והא אם היה שבת דק"ל בדרבה מיניה',  # the day, דקיימא לן
            'ס"ל בשבת דק"ל כר"ש',  # a weak lead needs an amud for such an abbreviation
            'לקטן שהגדיל בין שני פסחים דס"ד דחייב',
            'שנידון בסנהדרין דכ"ג אכן',  # a Sanhedrin of 23
            'אסור בהנאה בשבת דמ"ד סבר',
            'מזמור שיר ליום השבת די"ט',
            'עיר הנידחת שסנהדרין דכ"ג מקבלים',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.sites(text), [])
        self.assertEqual(self.sites('ס"ל בשבת דק"ל ע"ב כר"ש'), [('בשבת דק"ל ע"ב', 'Shabbat 130b')])
        self.assertEqual(self.sites('וכדאי\' בשבת דק"ל שלא קבלו'), [('בשבת דק"ל', 'Shabbat 130')])

    def test_writers_other_works_and_self_reference_own_the_address(self):
        for text in (
            'כמ"ש התוס\' ביבמות דל"ג',
            'ודע דעל מה שכתבו התוספו\' שם במעילה די"ד',
            'וכן פרש"י להדיא (סנהדרין דכ"ג) גבי',
            '[כרש"י פ"ו דסוטה דל"ג ב\', וזבחים קי"ט]',
            'ועיין בסנהדרין דפ"ו בתוס\' ד"ה דבר',
            'ועיין ביבמות דל"ג ד"ה החליפו',
            'ועיין ביבמות דל"ג ברש"י',
            'ומתחזק ע"י הירושלמי פ"א דקדושין דמ"ט לא תני',
            'וכן מצאתי בא"ז בפ"ק דמציעא די"ט ע"ב שכ\'',
            'הארכתי בזה בחידושי לזבחים דק"ה',
            'עיין לעיל פ"ג מה\' ברכות די"ב',
            'כמש"כ בכתובות דנ"ז',
            'כמ"ש לעיל בכתובות דנ"ז',
            'כ\' במשיב נפש פסחים דט"ו',
            'ועיין בכור שור בעירובין די"א',
            'כ\' התוס\' בשבת דל"א. ובשבת דמ"ה',
            'ועיין בתוס\' ביבמות דל"ג ובשבת דמ"א',
            'ובדברי שאול (ב"מ דקי"ד). ובס\' נחמד ונעים',  # a book located by its daf
            'והנה ראיתי בתורת חיים (סנהדרין דק"ד) שהקשה',
            'וכן נמי פרשב"ם (ב"ב דל"ו) גבי ערלה',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.sites(text), [])
        # A coordinated writer after the address starts a new citation.
        self.assertEqual(self.sites('ועי\' מכות דל"ג ובתוס\' שם'), [])  # Makkot has 24 dapim
        self.assertEqual(self.sites('ועי\' בשבת דל"ג ובתוס\' שם'), [('בשבת דל"ג', 'Shabbat 33')])

    def test_an_ner_citation_keeps_its_words_and_reading(self):
        text = 'ועיין ביבמות דל"ג שהקשו'
        # Resolved by the NER: one record, its own.
        self.assertEqual(self.links(text, ner=[('ביבמות דל"ג', [('NAMED', 'ביבמות'), ('NUMBERED', 'דל"ג')],
                                                ['Yevamot 33'])]), [('ביבמות דל"ג', 'Yevamot 33')])
        # A failed or partial NER entity over the address: nothing is added.
        self.assertEqual(self.links(text, ner=[('ביבמות דל"ג', [('NAMED', 'ביבמות'), ('NUMBERED', 'דל"ג')], [])]), [])
        self.assertEqual(self.links(text, ner=[('ביבמות', [('NAMED', 'ביבמות')], [])]), [])
        self.assertEqual(self.links(text), [('ביבמות דל"ג', 'Yevamot 33')])

    def test_rebuilt_address_stays_out_of_the_ibid_history(self):
        ibid = NS(resolve=lambda _linker, invoke: invoke(), last_emitted_ref=None,
                  previous_citation=None, recovered_citation=None)
        self.assertEqual(self.links('ועיין ביבמות דל"ג שהקשו', ibid=ibid), [('ביבמות דל"ג', 'Yevamot 33')])
        self.assertIsNone(ibid.last_emitted_ref)
        self.assertIsNone(ibid.previous_citation)

    def test_utf16_offsets_and_perturbation(self):
        base = 'ועיין ביבמות דל"ג שהקשו'
        for text in (base, '𝔄 ' + base, 'דבר אחר לגמרי שאינו נוגע לענין. ' + base,
                     base + ' ומשם נלמד לענין אחר לגמרי.', 'ר\' חייא אמר כך. ' + base + ' ועוד.'):
            with self.subTest(text=text):
                self.assertEqual(self.links(text), [('ביבמות דל"ג', 'Yevamot 33')])

    def test_qa_round_place_words_columns_owners_and_chapters(self):
        # D1: a place word is not a quotation; "דע"ז" may be "דעבודה זרה".
        self.assertEqual(self.sites('דר"ע ס"ל במסכת שבת דע"ז איתקש לנדה'), [])
        self.assertEqual(self.sites('כדאיתא בשבת דע"ז'), [('בשבת דע"ז', 'Shabbat 77')])
        self.assertEqual(self.sites('במסכת שבת דע"ז ע"ב'), [('שבת דע"ז ע"ב', 'Shabbat 77b')])
        self.assertEqual(self.sites('במסכת שבת דל"ג'), [('שבת דל"ג', 'Shabbat 33')])
        # D2: "ע"ג"/"ע"ד" are Yerushalmi columns.
        self.assertEqual(self.sites('עכ"ל הרב שדה יהושע בפ"ג דברכות דכ"ט ע"ג'), [])
        self.assertEqual(self.sites('ועיין בשבת דכ"ט ע"ד'), [])
        # D3: writers and other works named before the address.
        for text in ('וכן העיר הרש"ש שם בגיטין דל"ב', 'ועיין רע"א בגליון הש"ס נזיר די"ב',
                     'בשיטה לא נודע למי במ\' קידושין דכ"ז', 'ועיין אורח משור שם בנזיר דכ"ח',
                     'ועיין בנימוק"י בב"מ דצ"ו'):
            with self.subTest(text=text):
                self.assertEqual(self.sites(text), [])
        # Mentioning a Rav who asked is no ownership; nor is a commentator's acronym after "במסכת".
        self.assertEqual(self.sites('ספקו של הרב מהא דגרסינן בגיטין דל"א ע"א אמר'),
                         [('בגיטין דל"א ע"א', 'Gittin 31a')])
        self.assertEqual(self.sites('מלשון הגמ\' ברכות דט"ז אלא'), [('ברכות דט"ז', 'Berakhot 16')])
        self.assertEqual(self.sites('בש"ס פסחים דמ"ד האספו'), [])
        # ... unless a quotation verb introduces the place word (שו"ת משנה הלכות ד 2636).
        self.assertEqual(self.sites('טהור כמבואר בש"ס שבת דל"ד מה דינו'), [('שבת דל"ד', 'Shabbat 34')])
        self.assertEqual(self.sites('ועיין בש"ס פסחים דמ"ד האספו'), [('פסחים דמ"ד', 'Pesachim 44')])
        # "ל"ד" is "לא דמי" only before what it compares (below): here it is the daf.
        self.assertEqual(self.sites('טהור, בש"ס שבת דל"ד מה דינו'), [('שבת דל"ד', 'Shabbat 34')])
        # D4: a writer just before a bracket opened by a chapter.
        for text in ('כמ"ש בירושלמי [פ"ג דסוטה די"ט א\']', 'וכ"כ בר"ן (פ"ב דכתובות דכ"ו)',
                     'והרא"ש (פ"ק דחולין די"ד)', 'בחידושי הרשב"א (רפ"ג דברכות דכ"א ע"א)'):
            with self.subTest(text=text):
                self.assertEqual(self.sites(text), [])

    def test_final_qa_abbreviations_in_prose(self):
        # "דל"ד" = דלא דמי after a weak lead; "ס"ד" = סלקא דעתך repeated in the line.
        self.assertEqual(self.sites('שפיר י"ל דאין גוזרין כלל גם בשבת דל"ד למוקצה דרגיל'), [])
        self.assertEqual(self.sites('גם בשבת דל"ד ע"ב למוקצה'), [('בשבת דל"ד ע"ב', 'Shabbat 34b')])
        self.assertEqual(self.sites('ואין זה דומה לשבת דל"ד כלל'), [])
        # v44 QA 3: daf 34 after a tractate, unless "לא דמי" compares (whole-library diff: 9 of 10 were dafim).
        for text, anchor, ref in (('וע"ז הקשו מסוגיא דפסחים דל"ד וכמש"כ', 'דפסחים דל"ד', 'Pesachim 34'),
                                  ('א"כ בנדר דקיי"ל בכתובות דל"ד דיש מעילה', 'בכתובות דל"ד', 'Ketubot 34'),
                                  ('שכיחי כמ"ש כמציעא דל"ד ובתוס\' שם', 'כמציעא דל"ד', 'Bava Metzia 34'),
                                  ('וא"כ תקשה עליו הגמ\' דיבמות דל"ד דמוכח שם', 'דיבמות דל"ד', 'Yevamot 34')):
            with self.subTest(text=text):
                self.assertEqual(self.sites(text), [(anchor, ref)])
        text = ('היאך ס"ד דחמורות על הקלות במיתה. ומה שנראה לי קשה בהא דאמרו '
                'בזבחים דס"ד דחמורות על הקלות במיתה')
        self.assertEqual(self.sites(text.replace('בזבחים', 'בפסחים')), [])
        self.assertEqual(self.sites('קשה בהא דאמרו בפסחים דס"ד דחמורות על הקלות'),
                         [('בפסחים דס"ד', 'Pesachim 64')])

    def test_a_numbered_chapter_must_contain_the_daf(self):
        self.assertEqual(self.links('והכי איתא בש"ס בפ"ק דחולין די"ג ע"ב והכי'),
                         [('דחולין די"ג ע"ב', 'Chullin 13b')])
        self.assertEqual(self.links('והכי איתא בפ"ב דחולין דל"ג והכי'), [('דחולין דל"ג', 'Chullin 33')])
        self.assertEqual(self.links('ועיין בפ"ב דחולין די"ג והכי'), [])  # chapter 2 starts at 27a
        self.assertEqual(self.links('ועיין בפ"ג דברכות דכ"ט והכי'), [])  # chapter 3 ends at 26a
        self.assertEqual(self.links('ועיין בפ"ה דברכות דכ"ט והכי'), [])  # no such chapter here

    def test_a_long_line_reads_only_a_bounded_lead(self):
        text = 'דבר ' * 20000 + 'ועיין ביבמות דל"ג שהקשו ' + 'ועוד ביבמות דל"ג ' * 200
        sites = self.sites(text)
        self.assertEqual(sites[0], ('ביבמות דל"ג', 'Yevamot 33'))

    def test_lines_without_the_shape_cost_one_prefilter(self):
        with mock.patch.object(lb, '_fused_daf_pattern', side_effect=AssertionError):
            self.assertEqual(lb.fused_daf_citations('ועיין ביבמות דף ל"ג', [], DafRef), [])
            self.assertEqual(lb.fused_daf_citations('כמבואר בכריתות', [], DafRef), [])


if __name__ == '__main__':
    unittest.main()
