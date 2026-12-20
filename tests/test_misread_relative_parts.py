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
        ):
            word = anchor.split()[0]
            self.check(text, anchor, [('RELATIVE', word)] + [('NUMBERED', n) for n in numbers],
                       [ref], True)
        self.assertEqual(rel[0], 'RELATIVE')

    def test_bavli_and_mishnah_candidates_both_agree_with_the_number(self):
        # Both read chapter/daf 3: the citation is named; _pick_ref keeps the ambiguity rule.
        self.check('(ע"ז ג, ב)', 'ע"ז ג, ב', [('RELATIVE', 'ע"ז'), ('NUMBERED', 'ג'), ('NUMBERED', 'ב')],
                   ['Avodah Zarah 3b', 'Mishnah Avodah Zarah 3:2'], True)

    def test_unproved_or_ambiguous_shapes_stay_relative(self):
        for text, anchor, parts, refs in (
            # "על זה ב' קושיות": no bracket, no daf word, no amud mark.
            ('וקשה ע"ז ב\' קושיות', 'ע"ז ב\'', [('NUMBERED', "ב'")], ['Avodah Zarah 2']),
            ('ויש לעיין ע"ז ב\'.', 'ע"ז ב\'', [('NUMBERED', "ב'")], ['Avodah Zarah 2']),
            ('ואמרו ז"ל ע"ז כד שכל', 'ע"ז כד', [('NUMBERED', 'כד')], ['Avodah Zarah 24']),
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

    def test_non_directional_lead_is_read_without_it(self):
        self.resolved = {'ברכות ח.': 'Berakhot 8a', 'גיטין יח.': 'Gittin 18a'}
        for text, anchor, parts, expected in (
            ('(ע"פ ברכות ח.) ודו"ק', 'ע"פ ברכות ח.', [('RELATIVE', 'ע"פ'), ('NAMED', 'ברכות'), ('NUMBERED', 'ח.')],
             ('Berakhot 8a', 'ברכות ח.', None)),
            ('[ע"ע גיטין יח.] ודו"ק', 'ע"ע גיטין יח.', [('RELATIVE', 'ע"ע'), ('NAMED', 'גיטין'), ('NUMBERED', 'יח.')],
             ('Gittin 18a', 'גיטין יח.', None)),
        ):
            rr = citation(text, anchor, parts, failed=True)
            self.assertEqual(self.run_line(text, rr), [expected], text)

    def test_non_directional_word_needs_a_title_after_it(self):
        self.resolved = {'ופירש"י מה': 'Berakhot 45a'}
        text = 'ופירש"י ע"פ מה שאמרו'
        rr = citation(text, 'ופירש"י ע"פ מה', [('NAMED', 'ופירש"י'), ('RELATIVE', 'ע"פ'), ('NUMBERED', 'מה')],
                      failed=True)
        self.assertEqual(self.run_line(text, rr), [])

    def test_genuine_relative_word_is_not_reread(self):
        self.resolved = {'דף כד.': 'Avodah Zarah 24a'}
        text = 'כמו שכתבתי לעיל (דף כד.) ודו"ק'
        rr = citation(text, 'לעיל (דף כד.', [('RELATIVE', 'לעיל'), ('NUMBERED', 'דף כד.')], failed=True)
        self.assertIsNone(lb.non_directional_relative_ref(self.linker, rr, None))
        self.assertEqual(self.run_line(text, rr), [])


if __name__ == '__main__':
    unittest.main()
