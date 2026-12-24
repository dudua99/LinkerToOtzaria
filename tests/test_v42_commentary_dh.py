"""v42 reports A.6/B.9-B.11/B.20: Rashi/Tosafot DH citations and Yam shel Shelomoh addresses."""
import re
import sys
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, Raw, NS


SEGMENTS = {
    'Tosafot on Niddah 18a': [
        'כאן שנמצא בקרקע פרוזדור. פ"ה דלעיל',
        'שליא בבית כו\'. פ"ה דרוב שליות יש להם ולד',
        'המפלת יד חתוכה. הא דלא מייתי',
    ],
    'Tosafot on Niddah 18b': ['אילימא למעוטי רובא. וא"ת'],
    'Rashi on Niddah 18a': ['הבית טמא - אף אם אין ולד', 'שאין שליא בלא ולד - ושורפין'],
    'Rashi on Niddah 18b': ['והפילה - ואין ידוע'],
    'Niddah 18a': ['שליא דתנן שליא בבית הבית טמא'],
    'Niddah 18b': ['אמר רבי יוחנן'],
    'Tosafot on Ketubot 9a': [
        'האומר פתח פתוח מצאתי כו\' - פירש בקונטרס',
        'לא צריכא באשת כהן - וא"ת ונוקמה',
        '<b>ואי בעית אימא באשת ישראל</b> דקביל בה אביה - וא"ת',
    ],
    'Rashi on Ketubot 9a': ['פתח פתוח - בלא דם'],
    'Ketubot 9a': ['האומר פתח פתוח מצאתי'],
    'Tosafot on Chullin 68a': [
        'מתני\' בהמה המקשה:',
        'שליא שיצתה מקצתה אסור באכילה - אפי\' מה שהיה',
        'כסימן ולד באשה כך סימן ולד כו\' - וא"ת',
    ],
    'Rashi on Chullin 68a': ['שליא - של ולד'],
    'Chullin 68a': ['מתני\' בהמה המקשה'],
    'Yam shel Shelomoh on Ketubot 1:17': ['מאי מברכין ברוך אתה'],
}
BASES = {'Niddah', 'Ketubot', 'Chullin'}
BOOKS = (('Niddah', ('נדה', 'נידה'), ()), ('Ketubot', ('כתובות',), ()), ('Chullin', ('חולין',), ()))


class Ref:
    def __init__(self, text):
        match = re.fullmatch(r'(.+?) (\d+:\d+|\d+[ab]?)(?::(\d+))?(?::(\d+))?', text)
        if match is None:
            raise ValueError(text)
        title, container, first, second = match.groups()
        if not (title in BASES or title.split(' on ')[-1] in BASES and (
                title.startswith(('Rashi on', 'Tosafot on', 'Yam shel Shelomoh on Ketubot')))):
            raise ValueError(text)
        self.container = f'{title} {container}'
        self.index = NS(title=title)
        if ':' in container:
            self.sections = [int(n) for n in container.split(':')]
            self.segment = int(first) if first else None
        elif container.isdigit():  # a whole daf
            self.sections, self.segment = [2 * int(container) - 1], None
            self.toSections, self.value = [2 * int(container)], text
            return
        else:
            self.sections = [2 * int(container[:-1]) - (container[-1] == 'a')]
            self.segment = int(first) if first else None
            if first:
                self.sections += [int(first), int(second or 1)]
        self.toSections = self.sections[:]
        self.value = text

    def normal(self):
        return self.value

    def segments(self):
        title, place = self.container.rsplit(' ', 1)
        if place.isdigit():
            return SEGMENTS.get(f'{title} {place}a', []) + SEGMENTS.get(f'{title} {place}b', [])
        return SEGMENTS.get(self.container, [])

    def all_segment_refs(self):
        if ':' in self.container.split(' ')[-1]:
            return [Ref(f'{self.container}:{k}') for k in range(1, len(self.segments()) + 1)]
        return [Ref(f'{self.container}:{k}:1') for k in range(1, len(self.segments()) + 1)]

    def text(self, _lang):
        texts = self.segments()
        if self.segment is None:
            return NS(as_string=lambda: ' '.join(texts))
        return NS(as_string=lambda: texts[self.segment - 1] if self.segment <= len(texts) else '')

    def is_empty(self):
        return not self.segments() or (self.segment is not None and self.segment > len(self.segments()))

    def is_range(self):
        return False

    def is_talmud(self):
        return False


class CommentaryDhTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        self.addCleanup(lb._TARGET_TEXT_CACHE.clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_bavli_chapter_books', return_value=BOOKS).start()
        mock.patch.object(lb, 'chapter_led_citation', return_value=None).start()

    def dh(self, text, anchor):
        at = text.index(anchor)
        found = lb.commentary_dh_citation(text, at, at + len(anchor), Ref)
        return None if found is None else (found[0].normal(), text[found[1]:found[2]])

    def records(self, text, anchor, parts, refs=(), source='חדושי רע"א'):
        rr = citation(text, anchor, parts, [Ref(r) for r in refs], failed=not refs)
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[rr])],
                    _ref_resolver=NS(get_ref_part_title_trie=lambda: NS(
                        get_continuations=lambda *_a, **_k: (None, None))))
        rows = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', source), [(0, text, source + ' 1')],
                                self.fail, context_ref_factory=Ref)[0]
        return [(r.target_ref, text[r.start:r.end]) for r in rows]

    # --- the reported shapes -------------------------------------------------

    def test_named_tosafot_with_parenthesized_daf_matches_its_unique_dh(self):
        text = 'בסתירת דברי התוס\' מכתובות (דף ט\') לתוס\' נדה (דף י"ח) ד"ה שליא עי"ש. ולפ"ז'
        self.assertEqual(self.dh(text, 'לתוס\' נדה (דף י"ח) ד"ה שליא'),
                         ('Tosafot on Niddah 18a:2:1', 'לתוס\' נדה (דף י"ח) ד"ה שליא'))

    def test_tod_h_acronym_dh_matches_consecutive_word_prefixes(self):
        text = 'דבההיא דפתח פתוח [כתובות דף ט. תוד"ה ואבע"א] דשור שחוט לפנינו'
        anchor = 'כתובות דף ט. תוד"ה ואבע"א'
        self.assertEqual(self.dh(text, anchor), ('Tosafot on Ketubot 9a:3:1', anchor))
        # The NER tagged the DH mark and DH words NAMED; the hook must still recover it.
        self.assertEqual(self.records(text, anchor, [('NAMED', 'כתובות'), ('NUMBERED', 'דף ט.'),
                                                     ('NAMED', 'תוד"ה'), ('NAMED', 'ואבע"א')]),
                         [('Tosafot on Ketubot 9a:3:1', anchor)])

    def test_self_reference_between_writer_and_address_does_not_break_ownership(self):
        text = 'גם קשה קושית תוס\' בשמעתין [חולין ס"ח. ד"ה שליא] דלשמואל'
        anchor = 'תוס\' בשמעתין [חולין ס"ח. ד"ה שליא'
        self.assertEqual(self.records(text, anchor, [('NAMED', 'תוס\''), ('NAMED', 'בשמעתין'),
                                                     ('NAMED', 'חולין'), ('NUMBERED', 'ס"ח.'),
                                                     ('DH', 'ד"ה שליא')]),
                         [('Tosafot on Chullin 68a:2:1', anchor)])

    def test_unnamed_dh_uses_the_only_commentary_with_it_and_agreeing_earlier_writer(self):
        text = ('הגם שבתוס\' במסכת כתובות דף ט\' מוכח דס"ל הכי אמנם בנדה דף י"ח ד"ה שליא '
                'כתבו דהוי ס"ס בכה"ג משום')
        anchor = 'בנדה דף י"ח ד"ה שליא'
        self.assertEqual(self.dh(text, anchor), ('Tosafot on Niddah 18a:2:1', anchor))
        self.assertEqual(self.records(text, anchor, [('NAMED', 'בנדה'), ('NUMBERED', 'דף י"ח'),
                                                     ('DH', 'ד"ה שליא')]),
                         [('Tosafot on Niddah 18a:2:1', anchor)])
        # The earlier clause writer must agree with the only matching commentary.
        rashi = text.replace('שבתוס\'', 'ברש"י')
        self.assertIsNone(self.dh(rashi, anchor))

    def test_the_anchor_extends_over_dh_words_outside_the_ner_span(self):
        text = 'ועיין תוס\' נדה דף י"ח ע"א ד"ה שליא בבית כו\' ושם'
        self.assertEqual(self.dh(text, 'תוס\' נדה דף י"ח ע"א'),
                         ('Tosafot on Niddah 18a:2:1', 'תוס\' נדה דף י"ח ע"א ד"ה שליא בבית'))

    def test_rashi_marks_select_rashi(self):
        for text, anchor in (('ועיין נדה י"ח רד"ה שאין שליא] ', 'נדה י"ח רד"ה שאין שליא'),
                             ('[נדה י"ח. רש"י ד"ה שאין שליא] ', 'נדה י"ח. רש"י ד"ה שאין שליא'),
                             ('כמו שפירש רש"י (נדה י"ח ד"ה הבית טמא) ', 'נדה י"ח ד"ה הבית טמא')):
            self.assertEqual(self.dh(text, anchor)[0][:len('Rashi on Niddah 18a')], 'Rashi on Niddah 18a', text)

    # --- precision guards -----------------------------------------------------

    def test_ambiguous_or_mismatching_dh_is_never_guessed(self):
        for text, anchor in (
                # both Rashi and Tosafot open a heading with it, nobody named
                ('ועיין חולין ס"ח ד"ה שליא] ', 'חולין ס"ח ד"ה שליא'),
                # a closed heading must match in full
                ('ועיין תוס\' נדה י"ח ד"ה שליא שיצתה] ', 'תוס\' נדה י"ח ד"ה שליא שיצתה'),
                # no such heading on this daf
                ('ועיין תוס\' נדה י"ט ד"ה שליא] ', 'תוס\' נדה י"ט ד"ה שליא'),
                ('ועיין תוס\' כתובות ט. ד"ה ואבע"ב] ', 'תוס\' כתובות ט. ד"ה ואבע"ב'),
                # printed amud b has no such heading
                ('ועיין תוס\' נדה י"ח: ד"ה שליא] ', 'תוס\' נדה י"ח: ד"ה שליא'),
                # two writers contradict
                ('ועיין תוס\' נדה י"ח רד"ה שליא] ', 'תוס\' נדה י"ח רד"ה שליא'),
        ):
            self.assertIsNone(self.dh(text, anchor), text)

    def test_another_or_qualified_writer_owns_the_dh(self):
        for before in ('ועיין תוס\' ישנים ', 'וכתב הרשב"א ', 'וכתב הרשב"א עוד ', 'ובחידושי הר"ן עוד ',
                       'כמו שכתבתי ', 'עיין בערוך לנר ', 'בפני יהושע '):
            text = before + 'נדה דף י"ח ד"ה שליא כתבו דהוי'
            self.assertIsNone(self.dh(text, 'נדה דף י"ח ד"ה שליא'), before)

    def test_an_explicit_tosafot_mark_inside_another_writers_gloss_is_not_tosafot(self):
        for before in ('וכן ראיתי במהרש"א ', 'ועמש"כ בס"ד ', 'עמש"כ עליו בס"ד ', 'כמו שכתבתי '):
            text = before + 'בנדה (י"ח א\') בתד"ה שליא בבית]'
            self.assertIsNone(self.dh(text, 'בנדה (י"ח א\') בתד"ה שליא בבית'), before)
        text = 'וכתבו רבותינו בעלי התוס\' [נדה דף י"ח ע"א ד"ה שליא בבית]'
        self.assertEqual(self.dh(text, 'נדה דף י"ח ע"א ד"ה שליא בבית')[0], 'Tosafot on Niddah 18a:2:1')

    def test_a_writers_remark_inside_tosafot_is_not_tosafot(self):
        for before in ('קושית מהרש"א בתוס\' ', 'דהגרש"ש ', 'כתוב אצלי בחי\' '):
            text = before + 'נדה (דף י"ח) תוד"ה שליא בבית]'
            self.assertIsNone(self.dh(text, 'נדה (דף י"ח) תוד"ה שליא בבית'), before)
        for before in ('לשיטת ר"ת בתוס\' ', 'כדברי רבינו (ובתוספות ', 'ועי\' בכ"מ ולח"מ ובתוס\' ',
                       'וכיו"ב בתוספות ', 'וע"ע '):
            text = before + 'נדה (דף י"ח) תוד"ה שליא בבית]'
            self.assertEqual(self.dh(text, 'נדה (דף י"ח) תוד"ה שליא בבית')[0], 'Tosafot on Niddah 18a:2:1',
                             before)
        text = 'כמ"ש הרשב"א והתוס\' נדה (דף י"ח) ד"ה שליא בבית]'
        self.assertEqual(self.dh(text, 'נדה (דף י"ח) ד"ה שליא בבית')[0], 'Tosafot on Niddah 18a:2:1')

    def test_the_anchor_is_only_this_citation_inside_a_longer_model_span(self):
        text = '(מובא בר"ש מכשירין פ"ד ובתוס\' נדה י"ח א ד"ה שליא. כתובות ט. תוד"ה לא צריכא)'
        anchor = 'בר"ש מכשירין פ"ד ובתוס\' נדה י"ח א ד"ה שליא. כתובות ט. תוד"ה לא צריכא'
        self.assertEqual(self.dh(text, anchor), ('Tosafot on Niddah 18a:2:1', 'ובתוס\' נדה י"ח א ד"ה שליא'))
        html = 'עיין <b>תוס\' נדה י"ח</b> ד"ה <b>שליא</b>, ודו"ק'
        found = lb.commentary_dh_citation(html, html.index('נדה'), html.index('</b> ד"ה'), Ref)
        # Never earlier than the model's own start; closing tags after the DH stay outside.
        self.assertEqual(html[found[1]:found[2]], 'נדה י"ח</b> ד"ה <b>שליא')

    def test_an_emitted_address_link_is_kept_and_only_its_separate_dh_part_is_added(self):
        text = 'ועיין בפ"ב דנדה (דף י"ח ע"א) בתוס\' ד"ה שליא בבית ודו"ק'
        anchor = 'בפ"ב דנדה (דף י"ח ע"א) בתוס\' ד"ה שליא'
        address = 'בפ"ב דנדה (דף י"ח ע"א'
        at = text.index(address)
        with mock.patch.object(lb, 'parenthesized_address', return_value=(
                Ref('Niddah 18a'), (at, at + len(address)), (), False)):
            rows = self.records(text, anchor, [('NAMED', 'בפ"ב'), ('NAMED', 'דנדה'),
                                               ('NUMBERED', 'דף י"ח ע"א'), ('DH', 'ד"ה שליא')])
        self.assertEqual(rows, [('Niddah 18a', address),
                                ('Tosafot on Niddah 18a:2:1', 'בתוס\' ד"ה שליא בבית')])
        # Without its own printed writer after it, the emitted link is all there is.
        text = 'ועיין נדה (דף י"ח ע"א) ד"ה שליא בבית]'
        anchor = 'נדה (דף י"ח ע"א) ד"ה שליא'
        address = 'נדה (דף י"ח ע"א'
        at = text.index(address)
        with mock.patch.object(lb, 'parenthesized_address', return_value=(
                Ref('Niddah 18a'), (at, at + len(address) + 2), (), False)):
            rows = self.records(text, anchor, [('NAMED', 'נדה'), ('NUMBERED', 'דף י"ח ע"א'),
                                               ('DH', 'ד"ה שליא')])
        self.assertEqual(rows, [('Niddah 18a', address + ') ')])

    def utf16_rows(self, text, anchor, parts, emitted_ref, address):
        rr = citation(text, anchor, parts, [], failed=True)
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[rr])],
                    _ref_resolver=NS(get_ref_part_title_trie=lambda: NS(
                        get_continuations=lambda *_a, **_k: (None, None))))
        at = text.index(address)
        with mock.patch.object(lb, 'parenthesized_address', return_value=(
                Ref(emitted_ref), (at, at + len(address)), (), False)):
            rows = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'ספר'), [(0, text, 'ספר 1')],
                                    self.fail, context_ref_factory=Ref)[0]
        units = text.encode('utf-16-le')
        return [(r.target_ref, units[2 * r.start:2 * r.end].decode('utf-16-le')) for r in rows]

    def test_a_dh_part_after_an_astral_character_keeps_utf16_offsets(self):
        anchor = 'בפ"ב דנדה (דף י"ח ע"א) בתוס\' ד"ה שליא'
        parts = [('NAMED', 'בפ"ב'), ('NAMED', 'דנדה'), ('NUMBERED', 'דף י"ח ע"א'), ('DH', 'ד"ה שליא')]
        address = 'בפ"ב דנדה (דף י"ח ע"א'
        for prefix in ('', '𝔸𝔸𝔸 '):
            text = prefix + 'ועיין בפ"ב דנדה (דף י"ח ע"א) בתוס\' ד"ה שליא בבית ודו"ק'
            self.assertEqual(self.utf16_rows(text, anchor, parts, 'Niddah 18a', address),
                             [('Niddah 18a', address),
                              ('Tosafot on Niddah 18a:2:1', 'בתוס\' ד"ה שליא בבית')], prefix)

    def test_an_emitted_link_to_the_same_tosafot_amud_is_narrowed_not_duplicated(self):
        anchor = 'בפ"ב דנדה (דף י"ח ע"א) בתוס\' ד"ה שליא'
        parts = [('NAMED', 'בפ"ב'), ('NAMED', 'דנדה'), ('NUMBERED', 'דף י"ח ע"א'), ('DH', 'ד"ה שליא')]
        address = 'בפ"ב דנדה (דף י"ח ע"א'
        for prefix in ('', '𝔸𝔸𝔸 '):
            text = prefix + 'ועיין בפ"ב דנדה (דף י"ח ע"א) בתוס\' ד"ה שליא בבית ודו"ק'
            for emitted in ('Tosafot on Niddah 18a', 'Tosafot on Niddah 18'):
                self.assertEqual(self.utf16_rows(text, anchor, parts, emitted, address),
                                 [('Tosafot on Niddah 18a:2:1', address + ') בתוס\' ד"ה שליא בבית')],
                                 (prefix, emitted))
            # Another amud of that Tosafot does not hold the segment: keep both, unchanged.
            self.assertEqual(self.utf16_rows(text, anchor, parts, 'Tosafot on Niddah 18b', address),
                             [('Tosafot on Niddah 18b', address),
                              ('Tosafot on Niddah 18a:2:1', 'בתוס\' ד"ה שליא בבית')], prefix)

    def test_an_emitted_commentary_amud_is_narrowed_by_its_own_dh(self):
        # "להדיא ברש"י בבא מציעא (ק"ב, א) ד"ה קרי כאן": the failed citation was read
        # without "להדיא" as Rashi's amud; its DH right after the address narrows that link.
        anchor = 'להדיא ברש"י נדה (דף י"ח ע"א'
        parts = [('RELATIVE', 'להדיא'), ('NAMED', 'ברש"י'), ('NAMED', 'נדה'), ('NUMBERED', 'דף י"ח ע"א')]
        address = 'ברש"י נדה (דף י"ח ע"א'
        for prefix in ('', '𝔸𝔸𝔸 '):
            text = prefix + 'וכן הוא להדיא ברש"י נדה (דף י"ח ע"א) ד"ה הבית טמא, וז"ל'
            self.assertEqual(self.utf16_rows(text, anchor, parts, 'Rashi on Niddah 18a', address),
                             [('Rashi on Niddah 18a:1:1', address + ') ד"ה הבית טמא')], prefix)
            # The Gemara's amud is not narrowed into Rashi; another amud of Rashi is not either.
            for emitted in ('Niddah 18a', 'Rashi on Niddah 18b'):
                rows = self.utf16_rows(text, anchor, parts, emitted, address)
                self.assertEqual(rows[0], (emitted, address), (prefix, emitted))
        # Words between the address and the DH: a separate citation's, not narrowed.
        text = 'וכן הוא להדיא ברש"י נדה (דף י"ח ע"א) ועיין עוד ד"ה הבית טמא'
        rows = self.utf16_rows(text, anchor, parts, 'Rashi on Niddah 18a', address)
        self.assertEqual(rows[0], ('Rashi on Niddah 18a', address))

    def test_a_resolved_citation_is_never_changed(self):
        text = 'ועיין תוס\' נדה דף י"ח ע"א ד"ה שליא'
        anchor = text[len('ועיין '):]
        rows = self.records(text, anchor, [('NAMED', 'תוס\''), ('NAMED', 'נדה'), ('NUMBERED', 'דף י"ח ע"א'),
                                           ('DH', 'ד"ה שליא')], refs=['Tosafot on Niddah 18a:2:1'])
        self.assertEqual(rows, [('Tosafot on Niddah 18a:2:1', anchor)])

    def test_and_tosafot_after_a_linked_page(self):
        """"(ע"פ ב"ק קי"ב ב' ותד"ה מקיימין)": the page and the heading are two links."""
        anchor = 'נדה דף י"ח ע"א'
        for tail, linked in (('ותד"ה שליא בבית', True), ('ותוד"ה שליא בבית', True), ('ורש"י', False), ('. ותוספת', False)):
            text = f'דבר (ע"פ {anchor} {tail})'
            with self.subTest(tail=tail):
                rows = self.records(text, anchor, [('NAMED', 'נדה'), ('NUMBERED', 'דף י"ח ע"א')], refs=['Niddah 18a'])
                self.assertEqual(rows, [('Niddah 18a', anchor), *([('Tosafot on Niddah 18a:2:1', tail)] if linked else [])])

    def test_a_caption_is_read_on_the_page_printed_before_it(self):
        def read(anchor, ref):
            ref = Ref(ref)
            ref.index.categories = ['Talmud', 'Bavli']
            text = f'ועיין {anchor} בבית ועוד'
            found = lb.caption_page_citation(ref, text, 6, 6 + len(anchor), Ref)
            return None if found is None else (found[0].normal(), text[found[1]:found[2]])

        for address in ('י"ח.', 'י"ח', '(דף י"ח ע"א)'):
            anchor = f'תוס\' נדה {address} ד"ה שליא'
            for ref in ('Tosafot on Niddah 28a:2:1', 'Niddah 28a'):
                self.assertEqual(read(anchor, ref), ('Tosafot on Niddah 18a:2:1', anchor + ' בבית'), (address, ref))
        # Several of its captions open so, or it is the number of a chapter.
        with mock.patch.dict(SEGMENTS, {'Tosafot on Niddah 18b': ['שליא בזוית. פירוש']}):
            self.assertEqual(read('תוס\' נדה (י"ח ד"ה שליא)', 'Tosafot on Niddah 28a:2:1'),
                             ('Tosafot on Niddah 18', 'תוס\' נדה (י"ח ד"ה שליא)'))
        with mock.patch.dict(SEGMENTS, {'Tosafot on Niddah 82a': ['שליא בזוית', 'שליא בקרקע']}):
            self.assertIsNone(read('תוס\' נדה (פ"ב ד"ה שליא)', 'Tosafot on Niddah 28a:2:1'))
        for anchor, ref in (
                ('תוס\' נדה י"ח. ד"ה שליא', 'Tosafot on Niddah 18a:1:1'),  # already on that page
                ('תוס\' נדה י"ח. ד"ה ואבע"א', 'Tosafot on Niddah 28a:2:1'),  # not a caption of it
                ('תוס\' נדה י"ח. ד"ה שליא', 'Rashi on Niddah 28a:2:1')):  # another commentary was read
            with self.subTest(anchor=anchor, ref=ref):
                self.assertIsNone(read(anchor, ref))

    def test_a_narrowed_record_keeps_what_is_known_of_it(self):
        """The "שם" pass finds the citation behind a record that its caption narrowed."""
        text = 'ועיין בפ"ב דנדה (דף י"ח ע"א) בתוס\' ד"ה שליא בבית ודו"ק'
        anchor = 'בפ"ב דנדה (דף י"ח ע"א) בתוס\' ד"ה שליא'
        marks = []

        def ibid(_content, printed, place, *_args, **_kwargs):
            marks.extend(printed)
            return [], [], place

        with mock.patch.object(lb, 'printed_ibid_citations', side_effect=ibid):
            rows = self.utf16_rows(text, anchor, [
                ('NAMED', 'בפ"ב'), ('NAMED', 'דנדה'), ('NUMBERED', 'דף י"ח ע"א'), ('DH', 'ד"ה שליא')],
                'Tosafot on Niddah 18a', 'בפ"ב דנדה (דף י"ח ע"א')
        self.assertEqual([target for target, _ in rows], ['Tosafot on Niddah 18a:2:1'])
        self.assertEqual([mark.ref.normal() for mark in marks], ['Tosafot on Niddah 18a'])

    def test_unrelated_sentences_around_the_citation_do_not_change_the_decision(self):
        cases = (('לתוס\' נדה (דף י"ח) ד"ה שליא עי"ש', 'לתוס\' נדה (דף י"ח) ד"ה שליא'),
                 ('[כתובות דף ט. תוד"ה ואבע"א]', 'כתובות דף ט. תוד"ה ואבע"א'),
                 ('קושית תוס\' בשמעתין [חולין ס"ח. ד"ה שליא]', 'תוס\' בשמעתין [חולין ס"ח. ד"ה שליא'),
                 ('ועיין חולין ס"ח ד"ה שליא]', 'חולין ס"ח ד"ה שליא'))
        for core, anchor in cases:
            expected = self.dh(core, anchor)
            for wrapped in ('והנה דבר זה ברור. ' + core, core + ' ודו"ק היטב בזה.',
                            'אמר רבי יוחנן הלכה כסתם משנה: ' + core + '. ועוד יש לומר'):
                self.assertEqual(self.dh(wrapped, anchor), expected, wrapped)

    def test_dh_prefix_length_handles_acronyms_and_abbreviations(self):
        words = ['ואי', 'בעית', 'אימא', 'באשת']
        self.assertEqual(lb._dh_prefix_length(['ואבע"א'], words), 1)
        self.assertEqual(lb._dh_prefix_length(['ואבע"א', 'באשת'], words), 2)
        self.assertEqual(lb._dh_prefix_length(['ואמ"א'], words), 0)  # 'מ' cannot start 'בעית'
        self.assertEqual(lb._dh_prefix_length(['אמר', "ר'", 'יוחנן'], ['אמר', 'רבי', 'יוחנן']), 3)
        self.assertEqual(lb._dh_prefix_length(['שליא'], ['השליא']), 0)

    # --- Yam shel Shelomoh ------------------------------------------------------

    def test_yam_shel_shelomoh_perek_siman_replaces_the_mishnah_reading(self):
        text = 'וכן הוכיח הראב"ן [קעז]. וה<b>יש"ש</b> [כתובות א יז] וה<b>של"ה</b> [שופטים] כתבו'
        anchor = 'כתובות א יז'
        at = text.index(anchor)
        found = lb.yam_shel_shelomoh_ref(text, at, at + len(anchor), Ref)
        self.assertEqual((found[0].normal(), text[found[1]:found[2]]),
                         ('Yam shel Shelomoh on Ketubot 1:17', anchor))
        rows = self.records(text, anchor, [('NAMED', 'כתובות'), ('NUMBERED', 'א'), ('NUMBERED', 'יז')],
                            refs=['Ketubot 9a'])
        self.assertEqual(rows, [('Yam shel Shelomoh on Ketubot 1:17', anchor)])
        for variant, span in (('וכ"כ היש"ש בכתובות פ"א סי\' י"ז', 'היש"ש בכתובות פ"א סי\' י"ז'),
                              ('עיין ים של שלמה כתובות פרק א סימן יז', 'כתובות פרק א סימן יז')):
            at = variant.index(span)
            found = lb.yam_shel_shelomoh_ref(variant, at, at + len(span), Ref)
            self.assertEqual(found[0].normal(), 'Yam shel Shelomoh on Ketubot 1:17', variant)

    def test_yam_shel_shelomoh_requires_the_writer_and_an_existing_siman(self):
        for text, anchor in (('והשל"ה [כתובות א יז]', 'כתובות א יז'),
                             ('היש"ש כתב בזה [כתובות א יז]', 'כתובות א יז'),
                             ('היש"ש. כתובות א יז', 'כתובות א יז'),
                             ('הים של שלמה נדה ריש פרק', 'נדה ריש פרק'),
                             ('ביש"ש נדה ל"ו והא', 'נדה ל"ו והא')):
            at = text.index(anchor)
            self.assertIsNone(lb.yam_shel_shelomoh_ref(text, at, at + len(anchor), Ref), text)
        # His own address without a Sefaria target: no link at all, never the Mishnah.
        for text, anchor in (('היש"ש [כתובות א יח]', 'כתובות א יח'), ('היש"ש [נדה א יז]', 'נדה א יז')):
            at = text.index(anchor)
            self.assertIs(lb.yam_shel_shelomoh_ref(text, at, at + len(anchor), Ref), False, text)
            self.assertEqual(self.records(text, anchor, [('NAMED', anchor.split()[0]), ('NUMBERED', 'א'),
                                                         ('NUMBERED', anchor.split()[-1])],
                                          refs=['Niddah 18a']), [], text)
        text = 'והשל"ה [נדה א יז]'
        self.assertEqual(self.records(text, 'נדה א יז', [('NAMED', 'נדה'), ('NUMBERED', 'א'), ('NUMBERED', 'יז')],
                                      refs=['Niddah 18a']), [('Niddah 18a', 'נדה א יז')])


if __name__ == '__main__':
    unittest.main()
