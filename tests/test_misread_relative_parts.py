"""RELATIVE parts that are not directions (zayit diagnosis c1/c2).

The NER's part tagger types the tractate abbreviation "ע"ז" RELATIVE in "(ע"ז כד.)",
and also "ע"פ"/"עפ"י"/"ע"ע"/"ז"ל"/"להדיא". The relative path then dropped every such
citation (no CURRENT_BOOK context). process_batch runs with controlled NER/Ref fixtures.
"""
import re
import sys
import types
import unittest
from unittest import mock

import test_recovery_evidence as recovery
from test_recovery_evidence import lb, citation, NS

TITLES = {'Avodah Zarah': 76, 'Berakhot': 64, 'Gittin': 90}


class Ref:
    def __init__(self, text):
        match = re.fullmatch(r'(Mishnah )?(.+?) (\d+)([ab])?(?::(\d+))?', text)
        if match is None or match.group(2) not in TITLES:
            raise ValueError(text)
        mishnah, title, first, amud, second = match.groups()
        self.value = text
        if mishnah:
            self.sections = [int(first)] + ([int(second)] if second else [])
            categories = ['Mishnah']
        else:
            if not 2 <= int(first) <= TITLES[title]:
                raise ValueError(text)
            self.sections = [2 * int(first) - (amud == 'a')] if amud else [2 * int(first) - 1]
            if amud is None:
                self.toSections = [2 * int(first)]
            categories = ['Talmud', 'Bavli']
        self.toSections = getattr(self, 'toSections', list(self.sections))
        full = (mishnah or '') + title
        self.index = NS(title=full, base_text_titles=[], dependence=None, categories=categories,
                        get_title=lambda _lang: full)

    def normal(self):
        return self.value

    def is_talmud(self):
        return 'Bavli' in self.index.categories

    def is_range(self):
        return self.sections != self.toSections

    def is_empty(self):
        return False

    def starting_ref(self):
        return self

    def ending_ref(self):
        return self

    def all_segment_refs(self):
        return []

    def text(self, _lang):
        return NS(as_string=lambda: '', text=[])


def az(text, anchor, parts, refs):
    return citation(text, anchor, parts, [Ref(r) for r in refs])


class AvodahZarahMisreadTest(unittest.TestCase):
    def check(self, text, anchor, parts, refs, expected):
        with self.subTest(text=text):
            self.assertIs(lb.avodah_zarah_misread_relative(az(text, anchor, parts, refs), text), expected)

    def test_bracketed_or_amud_marked_addresses_are_avodah_zarah(self):
        rel = ('RELATIVE', 'ע"ז')
        for text, anchor, numbers, ref in (
            ('ואמרו ז"ל (ע"ז כד.) שכל המקיים', 'ע"ז כד', ['כד'], 'Avodah Zarah 24a'),
            ('ואמרו ז"ל (ע"ז כד) שכל המקיים', 'ע"ז כד', ['כד'], 'Avodah Zarah 24'),
            ('אמרו חז"ל [ע"ז יח.] רבי חנינא', 'ע"ז יח.', ['יח.'], 'Avodah Zarah 18a'),
            ('(עי\' ע"ז ה\'.) תמור כופה טובה', 'ע"ז ה\'.', ["ה'."], 'Avodah Zarah 5a'),
            ('ועי\' ע"ז דף כ"ה ע"א גבי ק\' חביות', 'ע"ז דף כ"ה ע"א', ['דף כ"ה ע"א'], 'Avodah Zarah 25a'),
            ('(ע"ז יב א)', 'ע"ז יב א', ['יב', 'א'], 'Avodah Zarah 12a'),
            ('(ע"ז יח, ב)', 'ע"ז יח, ב', ['יח', 'ב'], 'Avodah Zarah 18b'),
            ('(ע״ז ח׳ ע״א)', 'ע״ז ח׳ ע״א', ['ח׳ ע״א'], 'Avodah Zarah 8a'),
            ('(ע”ז ל”ה ע”א)', 'ע”ז ל”ה ע”א', ['ל”ה ע”א'], 'Avodah Zarah 35a'),
            ('כדאיתא בע"ז דף כ"ב ע"ב', 'בע"ז דף כ"ב ע"ב', ['דף כ"ב ע"ב'], 'Avodah Zarah 22b'),
            ('(עיין ע"ז דף ד\' ע"ב)', 'ע"ז דף ד\' ע"ב', ['דף ד\' ע"ב'], 'Avodah Zarah 4b'),
            ('ועי\' ע"ז מ"ד ע"ב רק המעשה', 'ע"ז מ"ד ע"ב', ['מ"ד ע"ב'], 'Avodah Zarah 44b'),
            ('וכדאמרו ע"ז י\' ב\' שם', 'ע"ז י\' ב\'', ["י'", "ב'"], 'Avodah Zarah 10b'),
            ('פרישות: ע"ז כ, ב', 'ע"ז כ, ב', ['כ', 'ב'], 'Avodah Zarah 20b'),
        ):
            word = anchor.split()[0]
            self.check(text, anchor, [('RELATIVE', word)] + [('NUMBERED', n) for n in numbers],
                       [ref], True)
        self.assertEqual(rel[0], 'RELATIVE')

    def test_a_mishnah_candidate_needs_a_mishnah_word(self):
        # Without one, "(ע"ז ג, ב)" stays unread (Bavli 3b or Mishnah 3:2); with
        # one, _pick_ref still applies its ambiguity rule.
        parts = [('RELATIVE', 'ע"ז'), ('NUMBERED', 'ג'), ('NUMBERED', 'ב')]
        self.check('(ע"ז ג, ב)', 'ע"ז ג, ב', parts, ['Avodah Zarah 3b', 'Mishnah Avodah Zarah 3:2'], False)
        rambam = [('RELATIVE', 'ע"ז'), ('NUMBERED', 'ה'), ('NUMBERED', 'ג')]
        self.check('והרמב"ם בספרו הגדול פסק כן (ע"ז ה ג)', 'ע"ז ה ג', rambam, ['Mishnah Avodah Zarah 5:3'], False)
        self.check('וכדתנן (ע"ז ה ג) יין נסך', 'ע"ז ה ג', rambam, ['Mishnah Avodah Zarah 5:3'], True)
        self.check('ובמתני\' (ע"ז ה ג) מבואר', 'ע"ז ה ג', rambam, ['Mishnah Avodah Zarah 5:3'], True)

    def test_other_works_before_or_heading_over_the_citation(self):
        for text, anchor, numbers in (
            ('והכסף משנה [ע"ז ג ו] כתב', 'ע"ז ג ו', ['ג', 'ו']),
            ('בשם הקרי"ס (ע"ז ב ז) דצל', 'ע"ז ב ז', ['ב', 'ז']),
            ('בשם הקרית ספר (ע"ז ב ז) דצל', 'ע"ז ב ז', ['ב', 'ז']),
            ('הגרי"ז (ע"ז ב ז) כתב', 'ע"ז ב ז', ['ב', 'ז']),
            ('ועיין ירושלמי (ע"ז ב ז) שם', 'ע"ז ב ז', ['ב', 'ז']),
            ('והרא"ש (ע"ז ב ז) כתב', 'ע"ז ב ז', ['ב', 'ז']),
        ):
            self.check(text, anchor, [('RELATIVE', 'ע"ז')] + [('NUMBERED', n) for n in numbers],
                       ['Avodah Zarah 2' if 'ב ז' in anchor else 'Avodah Zarah 3'], False)
        # אספקלריה cites the Yerushalmi by its Vilna daf under a "תלמוד ירושלמי" heading.
        text = 'מעשה בטבח אחד בצפורין. (ע"ז יב א)'
        rr = az(text, 'ע"ז יב א', [('RELATIVE', 'ע"ז'), ('NUMBERED', 'יב'), ('NUMBERED', 'א')],
                ['Avodah Zarah 12a'])
        self.assertTrue(lb.avodah_zarah_misread_relative(rr, text, 'תלמוד בבלי'))
        for label in ('תלמוד ירושלמי', 'משנה תורה', 'תוספתא', 'רמב"ם'):
            self.assertFalse(lb.avodah_zarah_misread_relative(rr, text, label), label)

    def test_unproved_or_ambiguous_shapes_stay_relative(self):
        for text, anchor, parts, refs in (
            # "על זה ב' קושיות": no bracket, no daf word, no amud mark.
            ('וקשה ע"ז ב\' קושיות', 'ע"ז ב\'', [('NUMBERED', "ב'")], ['Avodah Zarah 2']),
            ('ויש לעיין ע"ז ב\'.', 'ע"ז ב\'', [('NUMBERED', "ב'")], ['Avodah Zarah 2']),
            ('ואמרו ז"ל ע"ז כד שכל', 'ע"ז כד', [('NUMBERED', 'כד')], ['Avodah Zarah 24']),
            # An amud mark outside brackets after a verb that takes "על זה".
            ('ותירץ ע"ז כ"ה ע"א שהוא מדרבנן', 'ע"ז כ"ה ע"א', [('NUMBERED', 'כ"ה ע"א')], ['Avodah Zarah 25a']),
            # "ד' ע"ב": daf 72 or daf 4b.
            ('(עיין ע"ז ד\' ע"ב)', 'ע"ז ד\' ע"ב', [('NUMBERED', 'ד\' ע"ב')], ['Avodah Zarah 72']),
            # The resolver's daf is not the printed one.
            ('עיין ע"ז י"ט ע"א שם', 'ע"ז י"ט ע"א', [('NUMBERED', 'י"ט ע"א')], ['Avodah Zarah 18a']),
            # Hilkhot Avodah Zarah after a Mishneh Torah commentary or "הל'".
            ('וע"ע רע"א ואו"ש (ע"ז ח).', 'ע"ז ח', [('NUMBERED', 'ח')], ['Avodah Zarah 8']),
            ('(הל\' ע"ז ח.)', 'ע"ז ח', [('NUMBERED', 'ח')], ['Avodah Zarah 8a']),
            # Another tractate, or "שם".
            ('(ע"ז כד.)', 'ע"ז כד', [('NUMBERED', 'כד')], ['Berakhot 24a']),
            ('(ע"ז שם)', 'ע"ז שם', [('IBID', 'שם')], ['Avodah Zarah 24a']),
            ('(ע"ז כד.)', 'ע"ז כד', [('NUMBERED', 'כד')], []),
        ):
            self.check(text, anchor, [('RELATIVE', 'ע"ז')] + parts, refs, False)
        # "וע"ז" is "ועל זה".
        self.check('(וע"ז כה.)', 'וע"ז כה', [('RELATIVE', 'וע"ז'), ('NUMBERED', 'כה')],
                   ['Avodah Zarah 25a'], False)

    def test_failed_resolution_is_not_reread(self):
        rr = citation('(ע"ז כד.)', 'ע"ז כד', [('RELATIVE', 'ע"ז'), ('NUMBERED', 'כד')], failed=True)
        self.assertFalse(lb.avodah_zarah_misread_relative(rr, '(ע"ז כד.)'))


class ProcessBatchTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        self.addCleanup(lb._TARGET_TEXT_CACHE.clear)
        self.addCleanup(mock.patch.stopall)
        self.resolved = {}

        def resolve_raw_ref(_context, raw):
            key = ' '.join(part.text for part in raw.parts)
            found = self.resolved.get(key)
            return None if found is None else NS(ref=Ref(found), is_ambiguous=False, context_type=None)

        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.RawRef = lambda span, lang, parts: NS(span=span, lang=lang, parts=parts)
        module.LEAF_TRIE_ENTRY = object()
        mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module}).start()
        self.linker = NS(_ref_resolver=NS(
            resolve_raw_ref=resolve_raw_ref,
            get_ref_part_title_trie=lambda: NS(get_continuations=lambda *_a, **_k: (None, None))))

    def run_line(self, text, *citations, book=('Sefaria', 'ספר בדיקה'), context='Ref Book 1'):
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=list(citations))]
        bk = lb.BookKey(*book)
        rows, _ = lb.process_batch(self.linker, bk, [(9, text, context)], self.fail, context_ref_factory=Ref)
        return [(r.target_ref, text[r.start:r.end], r.relative_direction) for r in rows]

    def test_reported_avodah_zarah_citation_is_linked(self):
        # רסיסי לילה line 82 (otzaria v44 report): "ואמרו ז"ל (ע"ז כד.)".
        text = 'ואמרו ז"ל (ע"ז כד.) שכל המקיים'
        rr = az(text, 'ע"ז כד.', [('RELATIVE', 'ע"ז'), ('NUMBERED', 'כד.')], ['Avodah Zarah 24a'])
        self.assertEqual(self.run_line(text, rr), [('Avodah Zarah 24a', 'ע"ז כד.', None)])

    def test_inserted_sentences_do_not_change_the_target(self):
        for text in ('הוא עניין אחר לגמרי. ואמרו ז"ל (ע"ז כד.) שכל המקיים',
                     'ואמרו ז"ל (ע"ז כד.) שכל המקיים. וזה דבר נוסף בפני עצמו.'):
            rr = az(text, 'ע"ז כד.', [('RELATIVE', 'ע"ז'), ('NUMBERED', 'כד.')], ['Avodah Zarah 24a'])
            self.assertEqual(self.run_line(text, rr), [('Avodah Zarah 24a', 'ע"ז כד.', None)], text)

    def test_ambiguous_daf_and_free_number_stay_dropped(self):
        text = 'ויש לעיין (עיין ע"ז ד\' ע"ב) וקשה ע"ז ב\' קושיות'
        first = az(text, 'ע"ז ד\' ע"ב', [('RELATIVE', 'ע"ז'), ('NUMBERED', 'ד\' ע"ב')], ['Avodah Zarah 72'])
        second = az(text, 'ע"ז ב\'', [('RELATIVE', 'ע"ז'), ('NUMBERED', "ב'")], ['Avodah Zarah 2'])
        self.assertEqual(self.run_line(text, first, second), [])

    def test_section_heading_of_another_work_drops_talmud_and_mishnah_readings(self):
        text = 'אמר רבי יוחנן ויהיו דברינו תחנונים לפניך. (ברכות לג א) וכתיב (תהלים א, א) אשרי'
        bavli = citation(text, 'ברכות לג א', [('NAMED', 'ברכות'), ('NUMBERED', 'לג'), ('NUMBERED', 'א')],
                         [Ref('Berakhot 33a')])
        verse = citation(text, 'תהלים א, א', [('NAMED', 'תהלים'), ('NUMBERED', 'א'), ('NUMBERED', 'א')],
                         [Ref('Berakhot 2a')])
        verse.ref.index.categories = ['Tanakh']  # any non-Talmud work stays
        verse.ref.index.title = 'Psalms'
        def factory(name):  # the Yerushalmi and the Tosefta have Berakhot
            return NS(name=name) if name in ('Jerusalem Talmud Berakhot', 'Tosefta Berakhot') else Ref(name)
        for label, expected in ((None, 2), ('תלמוד בבלי', 2), ('תלמוד ירושלמי', 1), ('משנה תורה', 1),
                                ('תוספתא', 1)):
            self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[bavli, verse])]
            rows, _ = lb.process_batch(self.linker, lb.BookKey('MoreBooks', 'ספר בדיקה'), [(9, text, 'x 1')],
                                       self.fail, context_ref_factory=factory,
                                       heading_labels={9: label} if label else {})
            self.assertEqual(len(rows), expected, label)
            if expected == 1:
                self.assertEqual(rows[0].target_ref, 'Berakhot 2a')

    def test_heading_work_contradicts(self):
        bavli, mishnah = Ref('Berakhot 33a'), Ref('Mishnah Berakhot 1:4')
        yerushalmi = NS(index=NS(title='Jerusalem Talmud Berakhot', categories=['Talmud', 'Yerushalmi']))
        tosefta = NS(index=NS(title='Tosefta Kilayim', categories=['Tosefta']))
        negaim = NS(index=NS(title='Mishnah Negaim', categories=['Mishnah']))
        works = {'Jerusalem Talmud Berakhot', 'Tosefta Berakhot', 'Tosefta Negaim'}

        def factory(name):
            if name not in works:
                raise ValueError(name)
            return name
        check = lb.heading_work_contradicts
        self.assertTrue(check('תלמוד ירושלמי', bavli, factory))
        self.assertTrue(check('תלמוד ירושלמי', mishnah, factory))
        self.assertFalse(check('תלמוד ירושלמי', yerushalmi, factory))
        # No Yerushalmi on Negaim: "(נגעים יב ה)" there is the Mishnah itself.
        self.assertFalse(check('תלמוד ירושלמי', negaim, factory))
        self.assertTrue(check('תוספתא', negaim, factory))
        # A cross-reference in the bracket may point to the Bavli.
        self.assertFalse(check('תלמוד ירושלמי', bavli, factory, "יבמות א ב, ראה גם ר' יוסי "))
        self.assertTrue(check('תלמוד ירושלמי', bavli, factory, ''))
        self.assertTrue(check('משנה תורה', mishnah, factory))
        self.assertTrue(check('תוספתא', mishnah, factory))
        self.assertFalse(check('תוספתא', tosefta, factory))
        self.assertFalse(check('תלמוד בבלי', bavli, factory))
        self.assertFalse(check(None, bavli, factory))

    def test_plain_section_line_of_a_recurring_work_heading_is_a_heading(self):
        lines = [(0, '<h4>תלמוד בבלי</h4>', 'x'), (1, 'א', 'x'), (2, '<h4>תלמוד ירושלמי</h4>', 'x'), (3, 'ב', 'x'),
                 (4, '<h4>תלמוד בבלי</h4>', 'x'), (5, 'ג', 'x'), (6, 'תלמוד ירושלמי:', 'x'), (7, 'ד', 'x'),
                 (8, '<h4>תלמוד ירושלמי</h4>', 'x'), (9, '<h4>תלמוד בבלי</h4>', 'x'), (10, 'מהר"ל:', 'x'),
                 (11, '<h4>תלמוד ירושלמי</h4>', 'x')]
        labels = lb.recurring_heading_labels(lines)
        self.assertEqual(labels[5], 'תלמוד בבלי')
        self.assertEqual(labels[7], 'תלמוד ירושלמי')
        self.assertNotIn(6, labels)
        self.assertEqual(labels[10], 'תלמוד בבלי')  # only the listed works' names open a section


class NonDirectionalWordTest(unittest.TestCase):
    """dotted_tanakh_addresses reads a citation without a word the NER wrongly typed RELATIVE."""
    TITLES = {'ברכות': 'Berakhot', 'בחולין': 'Chullin', 'הרמב"ם': 'Repentance', 'גיטין': 'Gittin',
              'במועד קטן': 'Moed Katan', 'בפרק הנזקין': 'Gittin', 'ישעיה': 'Isaiah', 'במסכת ד"א זוטא': 'Derekh Eretz Zuta'}

    def setUp(self):
        self.context_type = None

        def resolve_raw_ref(_context, raw):
            """Like Sefaria: every NAMED part must be a title, and a RELATIVE one fails the citation."""
            titles = {self.TITLES.get(part.text) for part in raw.raw_ref_parts if part.type.name == 'NAMED'}
            numbers = [part for part in raw.raw_ref_parts if part.type.name == 'NUMBERED']
            if len(titles) != 1 or None in titles or any(part.type.name == 'RELATIVE' for part in raw.raw_ref_parts):
                return None
            title, named = titles.pop(), [part.text for part in numbers if part.text == 'פרק השלום']
            return NS(raw_entity=raw, resolution_failed=False, is_ambiguous=False,
                      context_type=NS(name=self.context_type),
                      ref=NS(index=NS(title=title), sections=[] if title == 'Derekh Eretz Zuta' else [1] * len(numbers),
                             normal=lambda: f'{title}, Section on Peace' if named else title))

        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.RawRef = recovery.Raw
        module.RefPartType = NS(NAMED='NAMED')
        patcher = mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.linker = NS(_ref_resolver=NS(resolve_raw_ref=resolve_raw_ref, bulk_resolve=lambda *_a, **_k: []))

    def read(self, text, *parts):
        """(title, the words left in its span) of the citation of ``parts``, the first to the last."""
        anchor = text[text.index(parts[0][1]):text.rindex(parts[-1][1]) + len(parts[-1][1])]
        raw = citation(text, anchor, parts).raw_entity
        with lb.dotted_tanakh_addresses(self.linker):
            found = self.linker._ref_resolver.resolve_raw_ref(None, raw)
        self.assertEqual([part.type.name for part in raw.raw_ref_parts], [kind for kind, _ in parts])  # never changed
        if found is None:
            return None
        span = found.raw_entity.span
        for part in found.raw_entity.raw_ref_parts:
            self.assertEqual(span.text[slice(*part.span.range)], part.text)
        return found.ref.index.title, span.text

    def test_a_word_that_points_nowhere_is_left_out(self):
        for text, parts, expected in (
            ('(ע"פ ברכות ח.) ודו"ק', [('RELATIVE', 'ע"פ'), ('NAMED', 'ברכות'), ('NUMBERED', 'ח.')], ('Berakhot', 'ברכות ח.')),
            ('[ע"ע גיטין יח.] ודו"ק', [('RELATIVE', 'ע"ע'), ('NAMED', 'גיטין'), ('NUMBERED', 'יח.')], ('Gittin', 'גיטין יח.')),
            ('כתב הרמב"ם ז"ל בפ"ג כי', [('NAMED', 'הרמב"ם'), ('RELATIVE', 'ז"ל'), ('NUMBERED', 'בפ"ג')],
             ('Repentance', 'הרמב"ם ז"ל בפ"ג')),
            ('מוכח להדיא בחולין יב. וכו\'', [('RELATIVE', 'להדיא'), ('NAMED', 'בחולין'), ('NUMBERED', 'יב.')],
             ('Chullin', 'בחולין יב.')),
            ('וכן בחולין יב. ג"כ מוכח', [('NAMED', 'בחולין'), ('NUMBERED', 'יב.'), ('RELATIVE', 'ג"כ')], ('Chullin', 'בחולין יב.')),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, *parts), expected)

    def test_a_chapter_with_a_name_is_an_address(self):
        for chapter, expected in (('פרק השלום', ('Derekh Eretz Zuta', 'במסכת ד"א זוטא (פרק השלום')), ('פי"ב', None)):  # the whole book
            with self.subTest(chapter=chapter):
                self.assertEqual(self.read(f'להדיא במסכת ד"א זוטא ({chapter}) דמותר', ('RELATIVE', 'להדיא'), ('NAMED', 'במסכת ד"א זוטא'),
                                           ('NUMBERED', chapter)), expected)

    def test_a_name_is_read_as_a_name(self):
        self.assertEqual(self.read('בפרק הנזקין (גיטין נב.)', ('RELATIVE', 'בפרק הנזקין'), ('NAMED', 'גיטין'), ('NUMBERED', 'נב.')),
                         ('Gittin', 'בפרק הנזקין (גיטין נב.'))
        self.assertEqual(self.read('איתא במועד קטן (ד:)', ('RELATIVE', 'במועד קטן'), ('NUMBERED', 'ד:')),
                         ('Moed Katan', 'במועד קטן (ד:'))
        self.assertIsNone(self.read('בפרק הנזקין (ברכות נב.)', ('RELATIVE', 'בפרק הנזקין'), ('NAMED', 'ברכות'), ('NUMBERED', 'נב.')))
        # An unknown word may name another work: "ש"כ יו"ד" is the Shakh, "מ"ל" is the Mishneh LaMelekh, not the Rambam he explains.
        self.assertIsNone(self.read('ועי\' מ"ל הרמב"ם פ"ב', ('RELATIVE', 'מ"ל'), ('NAMED', 'הרמב"ם'), ('NUMBERED', 'פ"ב')))

    def test_a_word_of_place_stays(self):
        for word in ('לעיל', 'בסימן הקודם', 'בפרקין', 'התם', 'כנ"ל', 'בפרק זה', 'ע"ז'):
            with self.subTest(word=word):
                self.assertIsNone(self.read(f'כתבתי {word} ברכות ח.', ('RELATIVE', word), ('NAMED', 'ברכות'), ('NUMBERED', 'ח.')))

    def test_only_a_title_with_its_number_is_an_address(self):
        self.assertIsNone(self.read('הרמב"ם ז"ל כתב', ('NAMED', 'הרמב"ם'), ('RELATIVE', 'ז"ל')))
        self.assertIsNone(self.read('להדיא דף יב.', ('RELATIVE', 'להדיא'), ('NUMBERED', 'דף יב.')))
        # "according to what they said", not page 45 of Rashi.
        self.assertIsNone(self.read('הרמב"ם ע"פ מה שאמרו', ('NAMED', 'הרמב"ם'), ('RELATIVE', 'ע"פ'), ('NUMBERED', 'מה')))
        for number in ('לא', "כ'", 'דף'):  # "not", "wrote", a page without its number
            with self.subTest(number=number):
                self.assertIsNone(self.read(f'גיטין ג"כ {number} הביא', ('NAMED', 'גיטין'), ('RELATIVE', 'ג"כ'), ('NUMBERED', number)))
        self.assertEqual(self.read("מדתנן גיטין (כ')", ('RELATIVE', 'מדתנן'), ('NAMED', 'גיטין'), ('NUMBERED', "כ'")), ('Gittin', "גיטין (כ'"))
        self.assertEqual(self.read("(ע\"פ ישעיה י\"ט כ')", ('RELATIVE', 'ע"פ'), ('NAMED', 'ישעיה'), ('NUMBERED', 'י"ט'), ('NUMBERED', "כ'")),
                         ('Isaiah', "ישעיה י\"ט כ'"))
        self.context_type = 'CURRENT_BOOK'
        self.assertIsNone(self.read('(ע"פ ברכות ח.)', ('RELATIVE', 'ע"פ'), ('NAMED', 'ברכות'), ('NUMBERED', 'ח.')))


if __name__ == '__main__':
    unittest.main()
