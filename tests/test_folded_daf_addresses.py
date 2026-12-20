"""Bavli addresses the resolver misreads from its own numbers (zbugs, v44).

"(ב"ק ד' מ"א)" resolves to Mishnah Bava Kamma 4:1 although "ד'" after a tractate
is "דף"; "זבחים (י"א א', י"ג ב')" resolves to Zevachim 17b, an amud the list never
prints.
"""
import re
import sys
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, Raw, NS

# title: (hebrew titles, first daf, last daf); Mishnah chapters are not modelled.
BAVLI = {
    'Bava Kamma': (('ב"ק', 'בבא קמא'), 2, 119),
    'Bava Batra': (('ב"ב', 'בבא בתרא'), 2, 176),
    'Ketubot': (('כתובות',), 2, 112),
    'Rosh Hashanah': (('ר"ה', 'ראש השנה'), 2, 35),
    'Zevachim': (('זבחים',), 2, 120),
    'Nazir': (('נזיר',), 2, 66),
    'Shabbat': (('שבת',), 2, 157),
    'Yoma': (('יומא',), 2, 88),
    'Taanit': (('תענית',), 2, 31),
    'Tamid': (('תמיד',), 25, 33),
    'Menachot': (('מנחות',), 2, 110),
    'Sanhedrin': (('סנהדרין',), 2, 113),
    'Horayot': (('הוריות',), 2, 14),
    'Niddah': (('נדה', 'נידה'), 2, 73),
    'Bekhorot': (('בכורות',), 2, 61),
    'Pesachim': (('פסחים',), 2, 121),
    'Eruvin': (('עירובין',), 2, 105),
    'Avodah Zarah': (('ע"ז', 'עבודה זרה'), 2, 76),
}
MISHNAH = {'Mishnah ' + title for title in BAVLI} | {'Mishnah Negaim', "Mishnah Ta'anit"}


class Ref:
    def __init__(self, text):
        span = re.fullmatch(r'(.+) (\d+)([ab]):\d+-(\d+)([ab]):\d+', text)
        match = re.fullmatch(r'(.+?)(?: (\d+)([ab])?(?::(\d+))?)?', text if span is None else
                             f'{span[1]} {span[2]}{span[3]}')
        title, daf, amud, segment = match.groups()
        if title == "Ta'anit":
            title, text = 'Taanit', text.replace("Ta'anit", 'Taanit')  # the Bavli's own title
        self.value = text
        if title in BAVLI:
            titles, first, last = BAVLI[title]
            if daf is not None and not 2 <= int(daf) <= last:
                raise ValueError(text)
            self.index = NS(title=title, categories=['Talmud', 'Bavli', 'Seder Nezikin'],
                            dependence=None, base_text_titles=[],
                            all_titles=lambda lang, titles=titles: list(titles),
                            get_title=lambda lang, titles=titles: titles[-1])
            self.sections = [] if daf is None else [2 * int(daf) - (amud != 'b')]
            self.toSections = self.sections[:] if daf is None or amud else [2 * int(daf)]
            self.first = first
            if span is not None:  # a segment range across two amudim
                self.toSections = [2 * int(span[4]) - (span[5] != 'b')]
        elif title in MISHNAH:
            self.index = NS(title=title, categories=['Mishnah', 'Seder Nezikin'], dependence=None,
                            base_text_titles=[], all_titles=lambda lang: [], get_title=lambda lang: title)
            self.sections = [int(daf)] + ([int(segment)] if segment else []) if daf else []
            self.toSections = self.sections[:]
            self.first = 1
        else:
            raise ValueError(text)

    def normal(self):
        return self.value

    def is_empty(self):
        return bool(self.sections) and self.index.title in BAVLI and (self.sections[0] + 1) // 2 < self.first

    def is_range(self):
        return False

    def is_talmud(self):
        return self.index.title in BAVLI and bool(self.sections)

    def first_available_section_ref(self):
        return Ref(f'{self.index.title} {self.first}{"b" if self.index.title == "Tamid" else "a"}')


class FoldedDafAddressTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        lb._first_bavli_daf.cache_clear()
        self.addCleanup(mock.patch.stopall)
        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.RawRef = Raw
        module.LEAF_TRIE_ENTRY = 'leaf'
        mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module}).start()
        mock.patch.object(lb, '_bavli_chapter_books', return_value=()).start()
        self.linker = NS(_ref_resolver=NS(get_ref_part_title_trie=lambda: NS(
            get_continuations=lambda *_a, **_k: (None, None))))

    def records(self, text, anchor, parts, refs, source='דבר אליהו', context=None, contextual=False):
        rr = citation(text, anchor, parts, [Ref(r) for r in refs])
        if contextual:
            rr.context_type = NS(name='CURRENT_BOOK')  # the resolver's reading came from context
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[rr])]
        rows = lb.process_batch(self.linker, lb.BookKey('DictaToOtzaria', source), [(3, text, context)],
                                self.fail, context_ref_factory=Ref)[0]
        return [(r.target_ref, text[r.start:r.end]) for r in rows]

    # -- Bug 1: "<tractate> ד' <numeral>" read as a Mishnah ------------------------------
    def test_daf_after_a_tractate_is_not_a_mishnah_chapter(self):
        for text, anchor, parts, wrong, target in (
            ('ומש"ה (ב"ק ד\' מ"א) לא מיחייב', 'ב"ק ד\' מ"א',
             [('NAMED', 'ב"ק'), ('NUMBERED', "ד'"), ('NUMBERED', 'מ"א')], 'Mishnah Bava Kamma 4:1', 'Bava Kamma 41'),
            ('וכן אמרינן בב"ק ד\' פ"ח דעבד', 'בב"ק ד\' פ"ח',
             [('NAMED', 'בב"ק'), ('NUMBERED', "ד'"), ('NUMBERED', 'פ"ח')], 'Mishnah Bava Kamma 8:4', 'Bava Kamma 88'),
            ('מכר לו חיטין (ב"ב ד\' פ"ג:) יפות', 'ב"ב ד\' פ"ג:',
             [('NAMED', 'ב"ב'), ('NUMBERED', "ד'"), ('NUMBERED', 'פ"ג:')], 'Mishnah Bava Batra 3:4', 'Bava Batra 83b'),
            ('ברי ושמא (כתובות ד\' י"ב) ולקמן', 'כתובות ד\' י"ב',
             [('NAMED', 'כתובות'), ('NUMBERED', "ד'"), ('NUMBERED', 'י"ב')], 'Mishnah Ketubot 4:12', 'Ketubot 12'),
            ('וכן נמי אמרו במס\' תעני\' ד\' ח\' בימי', 'במס\' תעני\' ד\' ח\'',
             [('NAMED', "במס' תעני'"), ('NUMBERED', "ד'"), ('NUMBERED', "ח'")], "Mishnah Ta'anit 4:8", 'Taanit 8'),
            ('צדיק גמור בר"ה ד\' ד\' ויש לו', 'בר"ה ד\' ד\'',
             [('NAMED', 'בר"ה'), ('NUMBERED', "ד'"), ('NUMBERED', "ד'")], 'Mishnah Rosh Hashanah 4:4',
             'Rosh Hashanah 4'),
        ):
            with self.subTest(anchor=anchor):
                self.assertEqual(self.records(text, anchor, parts, [wrong]), [(target, anchor)])

    def test_a_daf_past_the_tractate_drops_the_mishnah_misreading(self):
        text = 'כמבואר בר"ה ד\' פ"ד ובח"מ'
        self.assertEqual(self.records(text, 'בר"ה ד\' פ"ד', [('NAMED', 'בר"ה'), ('NUMBERED', "ד'"),
                                                             ('NUMBERED', 'פ"ד')], ['Mishnah Rosh Hashanah 4:4']), [])

    def test_genuine_mishnah_citations_are_unchanged(self):
        for text, anchor, parts, ref in (
            ('עיין משנה ב"ק ד\' מ"א שם', 'משנה ב"ק ד\' מ"א',
             [('NAMED', 'משנה ב"ק'), ('NUMBERED', "ד'"), ('NUMBERED', 'מ"א')], 'Mishnah Bava Kamma 4:1'),
            ('וכדתנן (ב"ק ד\' מ"א) שור', 'ב"ק ד\' מ"א',
             [('NAMED', 'ב"ק'), ('NUMBERED', "ד'"), ('NUMBERED', 'מ"א')], 'Mishnah Bava Kamma 4:1'),
            ('עיין (ב"ק ד\' מ\' א\') שם', 'ב"ק ד\' מ\' א\'',
             [('NAMED', 'ב"ק'), ('NUMBERED', "ד'"), ('NUMBERED', "מ'"), ('NUMBERED', "א'")],
             'Mishnah Bava Kamma 4:1'),
            ('עיין בב"ק פ"ד מ"א שם', 'בב"ק פ"ד מ"א',
             [('NAMED', 'בב"ק'), ('NUMBERED', 'פ"ד'), ('NUMBERED', 'מ"א')], 'Mishnah Bava Kamma 4:1'),
            ('כמו שאמרו (נגעים ד\' ז\') בהרת', 'נגעים ד\' ז\'',
             [('NAMED', 'נגעים'), ('NUMBERED', "ד'"), ('NUMBERED', "ז'")], 'Mishnah Negaim 4:7'),
            # Tamid's Bavli begins at 25b: its first chapters are the Mishnah's.
            ('כמו ששנינו (תמיד ד\' ג\') ', 'תמיד ד\' ג\'',
             [('NAMED', 'תמיד'), ('NUMBERED', "ד'"), ('NUMBERED', "ג'")], 'Mishnah Tamid 4:3'),
        ):
            with self.subTest(anchor=anchor):
                self.assertEqual(self.records(text, anchor, parts, [ref]), [(ref, anchor)])

    # -- Bug 2: a list of amudim folded into one -----------------------------------------
    def test_a_folded_list_links_each_printed_amud(self):
        text = 'וסמך רבי (זבחים (י"א א\', י"ג ב\') ר\' יהודה'.replace('(זבחים (', 'זבחים (')
        anchor = 'זבחים (י"א א\', י"ג ב\''
        parts = [('NAMED', 'זבחים'), ('NUMBERED', 'י"א א\''), ('NUMBERED', 'י"ג'), ('NUMBERED', "ב'")]
        self.assertEqual(self.records(text, anchor, parts, ['Zevachim 17b']),
                         [('Zevachim 11a', 'זבחים (י"א א\''), ('Zevachim 13b', 'י"ג ב\'')])
        # An unrelated sentence before or after changes nothing.
        for before, after in (('אמר רבי חייא כך היה. ', ''), ('', ' וזה ברור לכל.')):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.records(before + text + after, anchor, parts, ['Zevachim 17b']),
                                 [('Zevachim 11a', 'זבחים (י"א א\''), ('Zevachim 13b', 'י"ג ב\'')])

    def test_other_list_spellings(self):
        for text, anchor, parts, wrong, expected in (
            ('ואחז"ל כתובות (ס"ט א\'. פ"א ב\') וע"ש', 'כתובות (ס"ט א\'. פ"א ב\'',
             [('NAMED', 'כתובות'), ('NUMBERED', 'ס"ט א\''), ('NUMBERED', 'פ"א ב\'')], 'Ketubot 109b',
             [('Ketubot 69a', 'כתובות (ס"ט א\''), ('Ketubot 81b', 'פ"א ב\'')]),
            ('כדאיתא בשבת (סד, ב. צ, ב) ועוד', 'בשבת (סד, ב. צ, ב',
             [('NAMED', 'בשבת'), ('NUMBERED', 'סד, ב'), ('NUMBERED', 'צ, ב')], 'Shabbat 109b',
             [('Shabbat 64b', 'בשבת (סד, ב'), ('Shabbat 90b', 'צ, ב')]),
            ('כדאיתא במסכת תענית (ה:ב):', 'במסכת תענית (ה:ב',
             [('NAMED', 'במסכת תענית'), ('NUMBERED', 'ה:ב')], 'Taanit 6a',
             [('Taanit 5b', 'במסכת תענית (ה:ב')]),
        ):
            with self.subTest(anchor=anchor):
                self.assertEqual(self.records(text, anchor, parts, [wrong]), expected)

    def test_a_word_read_as_a_number_before_the_tractate(self):
        # "כ"ז" (כל זה) folded with the printed amud into 89a: the citation is rebuilt
        # from the tractate's name, and a following "שם" has its antecedent again.
        text = 'וזה פשוט כ"ז בב"ב דף ע"ו א\' ועוד צידדו'
        anchor = 'כ"ז בב"ב דף ע"ו א\''
        parts = [('NUMBERED', 'כ"ז'), ('NAMED', 'בב"ב'), ('NUMBERED', 'דף ע"ו'), ('NUMBERED', "א'")]
        self.assertEqual(self.records(text, anchor, parts, ['Bava Batra 89a']),
                         [('Bava Batra 76a', 'בב"ב דף ע"ו א\'')])
        # Two words before the name ("סי' כ"ז") are not one stray word: dropped as before.
        text = 'עיין סי\' כ"ז בב"ב דף ע"ו א\' ועוד'
        anchor = 'סי\' כ"ז בב"ב דף ע"ו א\''
        parts = [('NUMBERED', 'סי\' כ"ז'), ('NAMED', 'בב"ב'), ('NUMBERED', 'דף ע"ו'), ('NUMBERED', "א'")]
        self.assertEqual(self.records(text, anchor, parts, ['Bava Batra 89a']), [])

    def test_a_chapter_named_before_the_bracket(self):
        # "בפרק חלק (סנהדרין קב ב)" read as 90b: rebuilt from the bracket when the chapter
        # holds the printed amud, so that "שם (קג ב)" after it keeps its antecedent.
        class Chapter:
            def __init__(self, first, last):
                self.first, self.last = first, last

            def contains(self, ref):
                return self.first <= ref.sections[0] and ref.toSections[0] <= self.last
        chelek = (Chapter(2 * 90 - 1, 2 * 113), frozenset({'פרק חלק', 'חלק'}))
        text = 'מה שאמרו בפרק חלק (סנהדרין קב ב) מנשה שנשה יה'
        anchor = 'בפרק חלק (סנהדרין קב ב'
        parts = [('NAMED', 'בפרק חלק'), ('NAMED', 'סנהדרין'), ('NUMBERED', 'קב'), ('NUMBERED', 'ב')]
        with mock.patch.object(lb, '_book_chapters', return_value=(chelek,)):
            for contextual in (False, True):  # the resolver reached 90b through the line's context
                self.assertEqual(self.records(text, anchor, parts, ['Sanhedrin 90b'], contextual=contextual),
                                 [('Sanhedrin 102b', 'סנהדרין קב ב')], contextual)
            # Without a chapter's name a context's reading is not rebuilt.
            plain, plain_anchor = 'מה שאמרו (סנהדרין קב ב) מנשה', 'סנהדרין קב ב'
            self.assertEqual(self.records(plain, plain_anchor, parts[1:], ['Sanhedrin 90b'], contextual=True), [])
            # An amud outside the named chapter: the printed address contradicts it.
            text2, anchor2 = text.replace('קב ב', 'כב ב'), anchor.replace('קב ב', 'כב ב')
            parts2 = parts[:2] + [('NUMBERED', 'כב'), ('NUMBERED', 'ב')]
            self.assertEqual(self.records(text2, anchor2, parts2, ['Sanhedrin 90b']), [])
            # Another word between the chapter and the bracket: dropped as before.
            text3 = 'מה שאמרו בפרק חלק עיין (סנהדרין קב ב) מנשה'
            anchor3 = 'בפרק חלק עיין (סנהדרין קב ב'
            self.assertEqual(self.records(text3, anchor3, parts, ['Sanhedrin 90b']), [])

    def test_an_unsplittable_fold_is_dropped(self):
        for text, anchor, parts, wrong in (
            ('נזיר (י\', לז ב) פסחים', 'נזיר (י\', לז ב', [('NAMED', 'נזיר'), ('NUMBERED', "י'"),
                                                        ('NUMBERED', 'לז ב')], 'Nazir 28b'),
            # A cut list: the span ends before its last member.
            ('סוכה (כ"ט ב\', ל\' א\' ומ"ה) מגילה'.replace('סוכה', 'שבת'), 'שבת (כ"ט ב\', ל\' א\'',
             [('NAMED', 'שבת'), ('NUMBERED', 'כ"ט ב\''), ('NUMBERED', 'ל\' א\'')], 'Shabbat 44b'),
            # A writer owns the list: never the Gemara's amudim.
            ('תוס\' זבחים (י"א א\', י"ג ב\') כתבו', 'תוס\' זבחים (י"א א\', י"ג ב\'',
             [('NAMED', "תוס'"), ('NAMED', 'זבחים'), ('NUMBERED', 'י"א א\''), ('NUMBERED', 'י"ג ב\'')],
             'Zevachim 17b'),
            # A bracket opened inside the list is a note on it (the Rif's page), not a member.
            ('ובבעל המאור בבבא קמא לו ב [דף יח א מדפי הרי"ף] ועוד', 'בבבא קמא לו ב [דף יח א',
             [('NAMED', 'בבבא קמא'), ('NUMBERED', 'לו ב'), ('NUMBERED', 'דף יח א')], 'Bava Kamma 35b'),
            ('ובבבא קמא לו ב (יח א) ועוד', 'בבבא קמא לו ב (יח א',
             [('NAMED', 'בבבא קמא'), ('NUMBERED', 'לו ב'), ('NUMBERED', 'יח א')], 'Bava Kamma 35b'),
            # "ד' ב'" may be daf 4b or "דף ב'".
            ('ר"ה (ד\' ב\', י"ד א\') ברכות', 'ר"ה (ד\' ב\', י"ד א\'',
             [('NAMED', 'ר"ה'), ('NUMBERED', "ד' ב'"), ('NUMBERED', 'י"ד א\'')], 'Rosh Hashanah 8b'),
        ):
            with self.subTest(anchor=anchor):
                self.assertEqual(self.records(text, anchor, parts, [wrong]), [])

    def test_a_printed_target_stays(self):
        for text, anchor, parts, ref in (
            ('בשבת (קכ"ו א\' ב\') ועוד', 'בשבת (קכ"ו א\' ב\'',
             [('NAMED', 'בשבת'), ('NUMBERED', 'קכ"ו'), ('NUMBERED', "א'"), ('NUMBERED', "ב'")], 'Shabbat 126b'),
            ('כמ"ש ביומא ד\' ע"ב ב\' לא זכה', 'ביומא ד\' ע"ב ב\'',
             [('NAMED', 'ביומא'), ('NUMBERED', 'ד\' ע"ב'), ('NUMBERED', "ב'")], 'Yoma 72b'),
            ('ב"מ (דף ח. ט:) אי', 'ב"מ (דף ח. ט:'.replace('ב"מ', 'ב"ק'),
             [('NAMED', 'ב"ק'), ('NUMBERED', 'דף ח.'), ('NUMBERED', 'ט:')], 'Bava Kamma 8a'),
            ('דביבמות (פ\' בא לו) מייתי'.replace('דביבמות', 'דביומא'), 'דביומא (פ\' בא לו',
             [('NAMED', 'דביומא'), ('NUMBERED', "פ' בא לו")], 'Yoma 68b'),
        ):
            text = text.replace('ב"מ (', 'ב"ק (')
            with self.subTest(anchor=anchor):
                self.assertEqual(self.records(text, anchor, parts, [ref]), [(ref, anchor)])

    def test_more_retargets_and_splits(self):
        for text, anchor, parts, wrong, expected in (
            # An abbreviated title: "מנחו'" is Menachot.
            ('<b>וכו\'.</b> במנחו\' ד\' ל"ט ב\', אמ\' שמואל', 'במנחו\' ד\' ל"ט ב\'',
             [('NAMED', "במנחו'"), ('NUMBERED', "ד'"), ('NUMBERED', 'ל"ט ב\'')], 'Menachot 23b',
             [('Menachot 39b', 'במנחו\' ד\' ל"ט ב\'')]),
            # A Gemara word as its own NAMED part before the tractate.
            ('ונח\' בזה בגמ\' (סנהדרין ב: ג.) אי מדאורייתא', 'בגמ\' (סנהדרין ב: ג.',
             [('NAMED', "בגמ'"), ('NAMED', 'סנהדרין'), ('NUMBERED', 'ב:'), ('NUMBERED', 'ג.')], 'Sanhedrin 3b',
             [('Sanhedrin 2b', "בגמ' (סנהדרין ב:"), ('Sanhedrin 3a', 'ג.')]),
            # After a complete amud, "ד' ב'" is daf 4b.
            ('על פיהן (הוריות ג\' ב\' ד\' ב\') ע"ש', 'הוריות ג\' ב\' ד\' ב\'',
             [('NAMED', 'הוריות'), ('NUMBERED', "ג' ב'"), ('NUMBERED', "ד' ב'")], 'Horayot 5b',
             [('Horayot 3b', "הוריות ג' ב'"), ('Horayot 4b', "ד' ב'")]),
        ):
            with self.subTest(anchor=anchor):
                self.assertEqual(self.records(text, anchor, parts, [wrong]), expected)
        # Another work's name before the tractate is not split (and the fold is dropped).
        self.assertEqual(self.records('ונח\' בזה ובהלכותיו (סנהדרין ב. יב.) אי', 'ובהלכותיו (סנהדרין ב. יב.',
                                      [('NAMED', 'ובהלכותיו'), ('NAMED', 'סנהדרין'), ('NUMBERED', 'ב.'),
                                       ('NUMBERED', 'יב.')], ['Sanhedrin 12b']), [])

    def test_more_printed_targets_stay(self):
        for text, anchor, parts, ref in (
            ('כמבואר נדה כ"ח ע"א, ע"ב ע"ש', 'נדה כ"ח ע"א, ע"ב',
             [('NAMED', 'נדה'), ('NUMBERED', 'כ"ח ע"א'), ('NUMBERED', 'ע"ב')], 'Niddah 28b'),
            ('היטב הסוגיא, ובפסחים (ע"ב א\' ב\'). וברמב"ם', 'ובפסחים (ע"ב א\' ב\'',
             [('NAMED', 'ובפסחים'), ('NUMBERED', 'ע"ב'), ('NUMBERED', "א'"), ('NUMBERED', "ב'")], 'Pesachim 72b'),
            # A mishnah across two amudim: the range covers the printed amud.
            ('כדקתני בהדיא במתני\' דבכורות (נ"ב, א\') ובמתני\'', 'במתני\' דבכורות (נ"ב, א\'',
             [('NAMED', "במתני' דבכורות"), ('NUMBERED', 'נ"ב, א\'')], 'Bekhorot 51b:12-52a:1'),
            # "די"ח" is "דף י"ח"; another word keeps the address out of this reading.
            ('כדאיתא בש"ס סנהדרין די"ח ע"א כ"ג', 'סנהדרין די"ח ע"א כ"ג',
             [('NAMED', 'סנהדרין'), ('NUMBERED', 'די"ח ע"א'), ('NUMBERED', 'כ"ג')], 'Sanhedrin 18a'),
            ('שלא בדין (סנהדרין מז א וב).', 'סנהדרין מז א וב',
             [('NAMED', 'סנהדרין'), ('NUMBERED', 'מז א וב')], 'Sanhedrin 47b'),
            ('כמבואר בנדה כ"ח ע"א וע"ב ע"ש', 'בנדה כ"ח ע"א וע"ב',
             [('NAMED', 'בנדה'), ('NUMBERED', 'כ"ח ע"א וע"ב')], 'Niddah 28b'),
            # The tractate's name repeated in the address is no daf ("ע"ז" is not 77).
            ('וכדאיתא בגמרא (ע"ז ב\' ע"ב) מאי', 'בגמרא (ע"ז ב\' ע"ב',
             [('NAMED', 'בגמרא'), ('NUMBERED', 'ע"ז ב\' ע"ב')], 'Avodah Zarah 2b'),
            ('וכבר הוקשה בגמרא ע"ז פ\' א\' הסתירה', 'בגמרא ע"ז פ\' א\'',
             [('NAMED', 'בגמרא'), ('NUMBERED', 'ע"ז פ\' א\'')], 'Avodah Zarah 2a:1-22a:10'),
            ('כמבואר בעירובין (ח\' א\' ועיין י"ד) ע"ש', 'בעירובין (ח\' א\' ועיין י"ד',
             [('NAMED', 'בעירובין'), ('NUMBERED', "ח' א'"), ('NUMBERED', 'ועיין י"ד')], 'Eruvin 11a'),
        ):
            with self.subTest(anchor=anchor):
                self.assertEqual(self.records(text, anchor, parts, [ref]), [(ref, anchor)])

    def test_printed_daf_members(self):
        def read(text):
            members, numerals, clean, chapter = lb.printed_daf_members(text)
            return [(sorted(m['dafs']), m['side']) for m in members], numerals, clean, chapter
        self.assertEqual(read('(י"א א\', י"ג ב\''), ([([11], 'א'), ([13], 'ב')], 4, True, False))
        self.assertEqual(read('(ה:ב)'), ([([5], 'ב')], 2, True, False))
        self.assertEqual(read("ד' ע\"ב ב'")[0][0], ([4, 72], None))
        self.assertEqual(read('דף ע"א ע"ב עד דף ע"ג')[0], [([71], 'ב'), ([73], None)])
        self.assertTrue(read('(פ"ד דף מ"ט ב')[3])
        self.assertFalse(read('(פ"ה ב\', צ\' א\'')[3])
        self.assertEqual(read("ד' פ\"ה")[0], [([85], None)])
        self.assertEqual(read('(ע"ד:) ב')[0], [([74], 'ב'), ([2], None)])  # a bracket ends the member
        self.assertEqual(read('קמא [ב.')[0], [([141], None), ([2], 'א')])
        self.assertEqual(read('כ"ח ע"א, ע"ב')[0][0], ([28], 'א'))


if __name__ == '__main__':
    unittest.main()
