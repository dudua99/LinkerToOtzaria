"""Otzaria/otzaria#7643: "תוס' לקמן עב: (ד"ה X)" in a book placed on its own tractate.

process_batch runs with controlled NER/Ref fixtures (no Sefaria). The reported
texts are from איזהו מקומן על שבת (MoreBooks), lines 9332 and 9508; the
segment texts mirror Sefaria's Tosafot/Rashi on Shabbat 72b, including its empty
Tosafot 72b:1:2.
"""
import re
import sys
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS


SEGMENTS = {
    'Tosafot on Shabbat 72b': ['נתכוין להגביה את התלוש - פירש בקונטרס', '',
                               'הניחא לאביי דאמר חייב - פי\'', 'רבא אמר פטור - ואם תאמר'],
    'Rashi on Shabbat 72b': ['נתכוין להגביה את התלוש - כגון', 'חלב ודם - דומיא דטחינה',
                             'כגון חלב וחלב - בהעלם אחד', 'אלא באומר מותר - כגון גר',
                             'נתכוין לחתוך - והגביה'],
    'Tosafot on Shabbat 5a': ['לעולם בעומד - פירש'],
    'Rashi on Shabbat 5a': ['לעולם בעומד - פירש'],
    'Tosafot on Shabbat 95a': ['והמכבד - וא"ת'],
    'Tosafot on Shabbat 73a': ['הקוצר לבהמתו - וא"ת'],
    'Rashi on Shabbat 5b': ['בהעלם אחד - שלא נודע לו בינתים'],
    # שפת אמת על עירובין 355: "רש"י לקמן (פ'.) ד"ה חדשה מהו" misprints ס' (60a) as פ' (80a).
    'Rashi on Eruvin 80a': ['ואין טועמין מפירותיה - עד שיעשר', 'נצרפי - כרך גדול'],
    'Rashi on Eruvin 60a': ['חדשה מהו - עיר שנתחדשה'],
}
HEBREW = {'Shabbat': 'שבת', 'Makkot': 'מכות', 'Eruvin': 'עירובין'}
LAST = {'Shabbat': 157, 'Makkot': 24, 'Eruvin': 105}


class Ref:
    def __init__(self, text):
        text = {he: en for en, he in HEBREW.items()}.get(text, text)
        match = re.fullmatch(r'(.+?)(?: (\d+)([ab])(?::(\d+))?(?::(\d+))?)?', text)
        if match is None:
            raise ValueError(text)
        title, daf, amud, first, second = match.groups()
        base = title.split(' on ')[-1]
        if base not in HEBREW or (title != base and not title.startswith(('Rashi on', 'Tosafot on'))):
            raise ValueError(text)
        if daf and not 2 <= int(daf) <= LAST[base]:
            raise ValueError(text)
        commentary = title != base
        self.index = NS(
            title=title, base_text_titles=[base] if commentary else [],
            dependence='Commentary' if commentary else None,
            categories=['Talmud', 'Bavli'] + (['Rishonim on Talmud'] if commentary else []) + ['Seder Moed'],
            get_title=lambda _lang: HEBREW.get(title, title))
        self.container = f'{title} {daf}{amud}' if daf else title
        self.segment = int(first) if first else None
        self.sections = [] if not daf else [2 * int(daf) - (amud == 'a')] + (
            [int(first), int(second or 1)] if first else [])
        self.toSections = self.sections[:]
        self.value = text

    def normal(self):
        return self.value

    def is_talmud(self):
        return bool(self.sections)

    def is_range(self):
        return False

    def segments(self):
        return SEGMENTS.get(self.container, [])

    def is_empty(self):
        if not self.sections:
            return False
        if self.index.base_text_titles:
            texts = self.segments()
            return not any(texts) or (self.segment is not None and (
                self.segment > len(texts) or not texts[self.segment - 1]))
        return False

    def all_segment_refs(self):
        return [Ref(f'{self.container}:{k}:1') for k in range(1, len(self.segments()) + 1)]

    def text(self, _lang):
        if not self.sections:  # a whole commentary: its jagged array of amudim
            nested = [[[t] for t in v] for k, v in SEGMENTS.items() if k.startswith(self.value + ' ')]
            return NS(text=nested, as_string=lambda: '')
        texts = self.segments()
        if self.segment is None:
            return NS(as_string=lambda: ' '.join(texts))
        return NS(as_string=lambda: texts[self.segment - 1])


BOOK = lb.BookKey('MoreBooks', 'איזהו מקומן על שבת')
HEADINGS = [(1, '<h2>דף סח:</h2>', 'איזהו מקומן על שבת 2')]


class RelativeCommentaryTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        self.addCleanup(lb._TARGET_TEXT_CACHE.clear)
        lb._COMMENTARY_OPENINGS.clear()
        self.addCleanup(lb._COMMENTARY_OPENINGS.clear)
        self.addCleanup(mock.patch.stopall)
        self.leaf = object()
        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.LEAF_TRIE_ENTRY = self.leaf
        mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module}).start()
        mock.patch.object(lb, '_bavli_chapter_books', return_value=(
            ('Shabbat', ('שבת',), ()), ('Makkot', ('מכות',), ()), ('Chullin', ('חולין',), ()),
            ('Eruvin', ('עירובין',), ()),
            ('Bava Metzia', ('בבא מציעא', 'ב"מ'), ()))).start()
        mock.patch.object(lb, 'chapter_led_citation', return_value=None).start()
        named = {'הרשב"א': 'Rashba', 'בחולין': 'Chullin'}

        def continuation(phrase, **_):
            if phrase not in named:
                return None, None
            work = NS(index=NS(title=named[phrase], dependence='Commentary' if phrase == 'הרשב"א' else None,
                               base_text_titles=[], categories=['Talmud', 'Bavli', 'Seder Kodashim']))
            return {self.leaf: [NS(ref=lambda: work)]}, None
        self.linker = NS(_ref_resolver=NS(get_ref_part_title_trie=lambda: NS(get_continuations=continuation)))

    def run_line(self, text, anchor, parts, *, book=BOOK, headings=HEADINGS, context=None, failed=True,
                 refs=()):
        rr = citation(text, anchor, parts, [Ref(r) for r in refs], failed=failed)
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[rr])]
        source = (9, text, context or f'{book.canonical_he_title} 10')
        positions = lb.talmud_positions(book, sorted(headings + [source]), Ref)
        rows, _ = lb.process_batch(self.linker, book, [source], self.fail,
                                   context_ref_factory=Ref, talmud_positions=positions)
        return [(r.target_ref, text.encode('utf-16-le')[2 * r.start:2 * r.end].decode('utf-16-le'),
                 r.relative_direction) for r in rows]

    # --- the reported lines ---------------------------------------------------------

    def test_reported_tosafot_links_the_amud_when_sefaria_lacks_the_heading(self):
        text = ('<b>אלא לגבי גלות דוקא וכו\' -</b> ע"ע תוס\' לקמן עב: (ד"ה באומר מותר), '
                'ותוס\' מכות ז: (ד"ה אלא).')
        anchor = 'תוס\' לקמן עב: (ד"ה באומר'
        parts = [('NAMED', 'תוס\''), ('RELATIVE', 'לקמן'), ('NUMBERED', 'עב:'), ('DH', 'ד"ה באומר')]
        self.assertEqual(self.run_line(text, anchor, parts),
                         [('Tosafot on Shabbat 72b', 'תוס\' לקמן עב:', 'below')])

    def test_reported_rashi_is_narrowed_to_its_unique_heading(self):
        text = 'הנה בדברי רש"י לקמן עב: (ד"ה חלב ודם) משמע דהן נחשבים כגופין מוחלקין'
        anchor = 'רש"י לקמן עב: (ד"ה חלב'
        parts = [('NAMED', 'רש"י'), ('RELATIVE', 'לקמן'), ('NUMBERED', 'עב:'), ('DH', 'ד"ה חלב')]
        self.assertEqual(self.run_line(text, anchor, parts),
                         [('Rashi on Shabbat 72b:2:1', 'רש"י לקמן עב: (ד"ה חלב ודם', 'below')])

    def test_another_tosafot_work_is_never_ordinary_tosafot(self):
        text = 'והביא מדברי תוס\' רי"ד לקמן קלח. גבי משמר'
        anchor = 'תוס\' רי"ד לקמן קלח'
        parts = [('NAMED', 'תוס\''), ('NUMBERED', 'רי"ד'), ('RELATIVE', 'לקמן'), ('NUMBERED', 'קלח')]
        self.assertEqual(self.run_line(text, anchor, parts), [])

    # --- address and direction ----------------------------------------------------------

    def test_printed_forms_and_directions(self):
        for text, anchor, target, direction in (
            ('עי\' רש"י לעיל ה. (ד"ה לעולם בעומד) ובדברינו שם', 'רש"י לעיל ה. (ד"ה לעולם',
             'Rashi on Shabbat 5a:1:1', 'above'),
            ('ועי\' בתוס\' לעיל דף ה. ד"ה לעולם', 'בתוס\' לעיל דף ה. ד"ה לעולם',
             'Tosafot on Shabbat 5a:1:1', 'above'),
            ('וכמבואר בתוס\' לקמן (צה.) שהביאו שיטת בה"ג', 'בתוס\' לקמן (צה.',
             'Tosafot on Shabbat 95a', 'below'),
            ('ואין כן דעת התוס\' לעיל דף ה\' ע"א בד"ה לעולם', 'התוס\' לעיל דף ה\' ע"א בד"ה לעולם',
             'Tosafot on Shabbat 5a:1:1', 'above'),
            ('ואין כן דעת התוס\' לעיל דס"ג ע"ב', 'התוס\' לעיל דס"ג ע"ב', None, None),
            ('ועי\' תוס\' לקמן עב: ד"ה הניחא, ותו לא', 'תוס\' לקמן עב: ד"ה הניחא',
             'Tosafot on Shabbat 72b:3:1', 'below'),
        ):
            rel = 'לעיל' if 'לעיל' in anchor else 'לקמן'
            writer = anchor.split()[0]
            number = anchor.split(rel, 1)[1].split('ד"ה')[0].strip(' ()')
            parts = [('NAMED', writer), ('RELATIVE', rel), ('NUMBERED', number)]
            with self.subTest(text=text):
                rows = self.run_line(text, anchor, parts)
                if target is None:  # 63b is below the line's 68b... no: it is above, but has no text
                    self.assertEqual(rows, [])
                    continue
                self.assertEqual([(r[0], r[2]) for r in rows], [(target, direction)])
                self.assertTrue(rows[0][1].startswith(writer))

    def test_wrong_side_same_amud_missing_daf_or_text_is_dropped(self):
        for text, anchor in (
            ('עי\' תוס\' לעיל עב: ד"ה הניחא', 'תוס\' לעיל עב: ד"ה הניחא'),   # 72b is below 68b
            ('עי\' תוס\' לקמן ה. ד"ה לעולם', 'תוס\' לקמן ה. ד"ה לעולם'),     # 5a is above 68b
            ('עי\' תוס\' לקמן סח: ד"ה כגון', 'תוס\' לקמן סח: ד"ה כגון'),     # the line's own amud
            ('עי\' תוס\' לקמן קסח: ד"ה כגון', 'תוס\' לקמן קסח: ד"ה כגון'),   # no such daf
            ('עי\' תוס\' לקמן צ. ד"ה כגון', 'תוס\' לקמן צ. ד"ה כגון'),       # no Tosafot text
            ('עי\' תוס\' לקמן ע"ב. ד"ה כגון', 'תוס\' לקמן ע"ב. ד"ה כגון'),   # amud b, not daf 72
            ('עי\' תוס\' לעיל ד"ה ע"א לעולם', 'תוס\' לעיל ד"ה ע"א לעולם'),   # a DH mark, not daf 5
        ):
            rel = 'לעיל' if 'לעיל' in anchor else 'לקמן'
            number = anchor.split(rel, 1)[1].split('ד"ה')[0].strip()
            parts = [('NAMED', "תוס'"), ('RELATIVE', rel), ('NUMBERED', number)]
            with self.subTest(text=text):
                self.assertEqual(self.run_line(text, anchor, parts), [])

    def test_unmatched_or_ambiguous_heading_keeps_the_amud_and_never_guesses(self):
        for dh in ('דפטור', 'נתכוין'):  # absent; opens two Rashi segments
            text = f'עי\' רש"י לקמן עב: (ד"ה {dh})'
            anchor = f'רש"י לקמן עב: (ד"ה {dh}'
            rows = self.run_line(text, anchor, [('NAMED', 'רש"י'), ('RELATIVE', 'לקמן'),
                                                ('NUMBERED', 'עב:'), ('DH', f'ד"ה {dh}')])
            self.assertEqual(rows, [('Rashi on Shabbat 72b', 'רש"י לקמן עב:', 'below')], dh)

    def test_heading_found_only_on_an_adjacent_amud_contradicts_the_print(self):
        text = 'עי\' תוס\' לקמן עב: (ד"ה הקוצר לבהמתו)'
        anchor = 'תוס\' לקמן עב: (ד"ה הקוצר'
        self.assertEqual(self.run_line(text, anchor, [('NAMED', "תוס'"), ('RELATIVE', 'לקמן'),
                                                      ('NUMBERED', 'עב:'), ('DH', 'ד"ה הקוצר')]), [])

    def test_misprinted_daf_whose_heading_opens_elsewhere_is_dropped(self):
        # QA regression: שפת אמת על עירובין line 355 (heading דף נט.).
        text = ('ועפ"ז יתיישב ג"כ לשון רש"י לקמן (פ\'.) ד"ה חדשה מהו ע"ש דבעיר קטנה '
                'שייך נמי שיור אף בפחות מנ\' דיורין כדכתיבנא:')
        anchor = 'רש"י לקמן (פ\'.'
        book = lb.BookKey('MoreBooks', 'שפת אמת על עירובין')
        rows = self.run_line(text, anchor, [('NAMED', 'רש"י'), ('RELATIVE', 'לקמן'), ('NUMBERED', "פ'.")],
                             book=book, headings=[(1, '<h2>דף נט.</h2>', 'x 2')])
        self.assertEqual(rows, [])

    def test_heading_inside_the_amud_text_keeps_the_printed_amud(self):
        # "בהעלם" opens Rashi 5b, but is also inside Rashi 72b's text: no contradiction.
        text = 'עי\' רש"י לקמן עב: (ד"ה בהעלם)'
        anchor = 'רש"י לקמן עב: (ד"ה בהעלם'
        rows = self.run_line(text, anchor, [('NAMED', 'רש"י'), ('RELATIVE', 'לקמן'),
                                            ('NUMBERED', 'עב:'), ('DH', 'ד"ה בהעלם')])
        self.assertEqual(rows, [('Rashi on Shabbat 72b', 'רש"י לקמן עב:', 'below')])

    def test_recovered_commentary_is_not_an_ibid_antecedent(self):
        # Sefaria resolved the following "שם" from its own, older history. The new record
        # was never in that history, so it must not exempt the ibid from its proof.
        text = 'עי\' תוס\' לקמן עב: ד"ה הניחא, ושם ד"ה לעולם'
        first = citation(text, 'תוס\' לקמן עב: ד"ה הניחא', [('NAMED', "תוס'"), ('RELATIVE', 'לקמן'),
                         ('NUMBERED', 'עב:'), ('DH', 'ד"ה הניחא')], failed=True)
        ibid = citation(text, 'ושם ד"ה לעולם', [('IBID', 'ושם'), ('DH', 'ד"ה לעולם')],
                        [Ref('Tosafot on Shabbat 5a:1:1')])
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[first, ibid])]
        source = (9, text, 'איזהו מקומן על שבת 10')
        positions = lb.talmud_positions(BOOK, sorted(HEADINGS + [source]), Ref)
        rows, _ = lb.process_batch(self.linker, BOOK, [source], self.fail,
                                   context_ref_factory=Ref, talmud_positions=positions)
        self.assertEqual([r.target_ref for r in rows], ['Tosafot on Shabbat 72b:3:1'])

    def test_end_of_heading_marks_narrow_to_that_heading(self):
        for dh in ('סוד"ה הניחא', '(סוף ד"ה הניחא)', 'בסוד"ה הניחא'):
            text = 'עי\' תוס\' לקמן עב: ' + dh
            anchor = 'תוס\' לקמן עב:'
            rows = self.run_line(text, anchor, [('NAMED', "תוס'"), ('RELATIVE', 'לקמן'), ('NUMBERED', 'עב:')])
            self.assertEqual([r[0] for r in rows], ['Tosafot on Shabbat 72b:3:1'], dh)

    def test_dh_mark_of_the_other_commentary_is_a_contradiction(self):
        text = 'עי\' רש"י לקמן עב: תוד"ה הניחא'
        anchor = 'רש"י לקמן עב: תוד"ה הניחא'
        self.assertEqual(self.run_line(text, anchor, [('NAMED', 'רש"י'), ('RELATIVE', 'לקמן'),
                                                      ('NUMBERED', 'עב:'), ('DH', 'תוד"ה הניחא')]), [])

    # --- ownership and scope -----------------------------------------------------------------

    def test_glosses_self_references_quotations_and_foreign_works_abstain(self):
        anchor = 'תוס\' לקמן עב: ד"ה הניחא'
        parts = [('NAMED', "תוס'"), ('RELATIVE', 'לקמן'), ('NUMBERED', 'עב:'), ('DH', 'ד"ה הניחא')]
        for before in ('עי\' מהרש"א ב', 'ועי\' הגהות ', 'וע\' בגליון ', 'עמש"כ בס"ד ב',
                       'עי\' מה שכתבתי ב', 'ועי\' בדברינו על ',
                       'וז"ל הרשב"א שם וכמו שכתבו ', 'וז"ל הרשב"א ע"כ מוכח כמ"ש ',

                       'כמו שהביאו בחולין דכתבו ', 'ועי\' ב"מ ', 'וע\' בספר פלוני ',
                       'כמש"כ מהרש"א ש', 'ועמש"כ ב'):
            glue = before[len(before.rstrip('בלמש')):]  # a prefixed writer: "מהרש"א בתוס'"
            glued = glue + anchor
            with self.subTest(before=before):
                self.assertEqual(self.run_line(before + anchor, glued,
                                               [('NAMED', glue + "תוס'")] + parts[1:]), [])
        # A closed quotation, or a list after a completed foreign citation, does not.
        for before in ('וז"ל הרשב"א שם דבר אחר עכ"ל. ועי\' ', 'עי\' תוס\' מכות ז: (ד"ה אלא), ',
                       'וכתב הרשב"א דכן משמע מדברי ', 'וכדפי\' ', 'וכמש"כ ', 'בחולין קיב: ועי\' ',
                       'ועי\' בדברינו שם. ועוד ', 'ולא חל איסור על המשולחת כלל, וכ"כ ', 'על פי דברי '):
            listed = 'ו' + anchor if before.endswith(', ') else anchor
            with self.subTest(before=before):
                listed_parts = [('NAMED', "ותוס'")] + parts[1:] if listed != anchor else parts
                self.assertEqual([r[0] for r in self.run_line(before + listed, listed, listed_parts)],
                                 ['Tosafot on Shabbat 72b:3:1'])
        # A citation that starts inside a word is not this writer's.
        self.assertEqual(self.run_line('ו' + anchor, anchor, parts), [])

    def test_named_tractate_or_extra_work_parts_are_not_this_rule(self):
        text = 'עי\' תוס\' מכות לקמן ז: ד"ה אלא'
        anchor = 'תוס\' מכות לקמן ז: ד"ה אלא'
        self.assertEqual(self.run_line(text, anchor, [('NAMED', "תוס'"), ('NAMED', 'מכות'),
                                                      ('RELATIVE', 'לקמן'), ('NUMBERED', 'ז:')]), [])

    def test_unplaced_books_and_other_tractates_titles_abstain(self):
        text = 'עי\' תוס\' לקמן עב: ד"ה הניחא'
        anchor = 'תוס\' לקמן עב: ד"ה הניחא'
        parts = [('NAMED', "תוס'"), ('RELATIVE', 'לקמן'), ('NUMBERED', 'עב:'), ('DH', 'ד"ה הניחא')]
        for book, headings in ((lb.BookKey('MoreBooks', 'שלמי כהן שבת'), HEADINGS),
                               (lb.BookKey('KSK', 'איזהו מקומן על שבת'), HEADINGS),
                               (BOOK, []),
                               (BOOK, [(1, '<h2>פרק ז</h2>', 'x 2')])):
            with self.subTest(book=book, headings=headings):
                self.assertEqual(self.run_line(text, anchor, parts, book=book, headings=headings), [])

    def test_resolved_citations_are_left_to_the_resolver(self):
        text = 'עי\' תוס\' לקמן עב: ד"ה הניחא'
        anchor = 'תוס\' לקמן עב: ד"ה הניחא'
        parts = [('NAMED', "תוס'"), ('RELATIVE', 'לקמן'), ('NUMBERED', 'עב:'), ('DH', 'ד"ה הניחא')]
        rows = self.run_line(text, anchor, parts, failed=False, refs=['Tosafot on Shabbat 72b:4:1'])
        self.assertNotIn('Tosafot on Shabbat 72b:3:1', [r[0] for r in rows])

    def test_sefaria_commentary_uses_its_own_context(self):
        text = 'ועי\' תוס\' לקמן עב: ד"ה הניחא'
        anchor = 'תוס\' לקמן עב: ד"ה הניחא'
        parts = [('NAMED', "תוס'"), ('RELATIVE', 'לקמן'), ('NUMBERED', 'עב:'), ('DH', 'ד"ה הניחא')]
        for context, expected in (('Rashi on Shabbat 5a:1:1', ['Tosafot on Shabbat 72b:3:1']),
                                  ('Rashi on Shabbat 95a:1:1', [])):
            rr = citation(text, anchor, parts, failed=True)
            self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[rr])]
            rows, _ = lb.process_batch(self.linker, lb.BookKey('Sefaria', 'רש"י על שבת'),
                                       [(0, text, context)], self.fail, context_ref_factory=Ref)
            self.assertEqual([r.target_ref for r in rows], expected, context)

    def test_html_non_bmp_and_perturbation_keep_target_and_offsets(self):
        anchor = 'רש"י לקמן עב: (ד"ה חלב'
        parts = [('NAMED', 'רש"י'), ('RELATIVE', 'לקמן'), ('NUMBERED', 'עב:'), ('DH', 'ד"ה חלב')]
        for before, after in (('', ''), ('😀 <i>הקדמה</i>. ', ' ודם) וזהו. משפט אחר לגמרי.'),
                              ('משפט שאינו קשור כלל. הנה בדברי ', ') משמע. ועוד משפט.')):
            text = before + anchor + after
            with self.subTest(before=before, after=after):
                rows = self.run_line(text, anchor, parts)
                self.assertEqual([r[0] for r in rows], ['Rashi on Shabbat 72b:2:1'])
                self.assertTrue(rows[0][1].startswith('רש"י לקמן עב:'))


if __name__ == '__main__':
    unittest.main()
