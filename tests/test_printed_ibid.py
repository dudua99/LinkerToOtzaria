"""A "שם" goes on from the last address printed before it, whoever read that address.

"(ברכות ה ע"א) ... (שם ו ע"ב)" where the NER glued a word to the bracket, "(ישעיה יז, ה) ...
(שם פסוק ז)", and the "שם" the resolver took from an older citation because it never saw the
address between them. A wrong antecedent is worse than none, so whatever may be a citation and
was not placed ends the chain, as do a heading and a rejected link.
"""
import json
import os
import re
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]

import test_printed_address_bavli as pages  # noqa: E402
import test_printed_mishnah_address as units  # noqa: E402
import test_printed_tanakh_address as verses  # noqa: E402
from test_recovery_evidence import NS, citation, lb  # noqa: E402

BOOK = lb.BookKey('DictaToOtzaria', 'אחיעזר חלק ג')


class PageRef(pages.PageRef):
    def contains(self, other):
        return (self.index.title == other.index.title and self.sections[0] <= other.sections[0]
                and other.toSections[0] <= self.toSections[0])


class VerseRef(verses.Ref):
    def contains(self, other):
        return self.index.title == other.index.title and set(other.keys()) <= set(self.keys())


def ref_factory(normal):
    return (VerseRef if normal.rpartition(' ')[0] in verses.BOOKS else PageRef)(normal)


class Fixture(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        self.addCleanup(lb._TARGET_TEXT_CACHE.clear)
        for cached in (lb._fused_daf_books, lb._paren_daf_pattern, lb._paren_chapter_table, lb._pa_bavli_names,
                       lb._pa_tractate_names):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_bavli_chapter_books', return_value=pages.BOOKS).start()
        mock.patch.object(lb, '_book_chapters', side_effect=lambda title: pages.CHAPTERS.get(title, ())).start()
        self.quoted = {}  # target -> 2: the words beside the bracket prove it
        mock.patch.object(lb, '_pa_bavli_quoted',
                          side_effect=lambda bracket, ref: self.quoted.get(ref.normal(), 0)).start()
        mock.patch.object(lb, '_tanakh_ref_words', verses._words).start()
        mock.patch.object(lb, '_hebrew_ref_words', verses._words).start()
        mock.patch.object(lb, '_tanakh_skeleton_index', verses._index).start()
        mock.patch.object(lb, '_pa_tanakh_portions', lambda: verses.PORTIONS).start()
        mock.patch.object(lb.IbidContext, 'resolve', lambda self, linker, invoke: invoke()).start()

    def rows(self, lines):
        return [(i, text, None) for i, text in enumerate(lines)]

    def linker(self, lines, ner=()):
        """``ner``: (line, anchor, parts, refs); no refs: the resolver failed on it."""
        by_text = {text: [] for text in lines}
        for line, anchor, parts, refs in ner:
            by_text[lines[line]].append(citation(lines[line], anchor, parts, [ref_factory(r) for r in refs],
                                                 failed=not refs))
        return NS(bulk_link=lambda texts, **_: [NS(resolved_refs=by_text[text]) for text in texts])

    def book(self, lines, ner=(), batch_lines=100):
        with mock.patch.object(lb, 'BATCH_LINES', batch_lines):
            records, _ = lb.process_book(self.linker(lines, ner), BOOK, self.rows(lines), print, lambda: None,
                                         context_ref_factory=ref_factory)
        return [(r.line_index, lines[r.line_index][r.start:r.end], r.target_ref) for r in records]

    def targets(self, *lines, ner=()):
        return [target for _, _, target in self.book(lines, ner)]

    def check(self, cases):
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.targets(*text.split('|')), expected.split('; ') if expected else [])


class PageChainTest(Fixture):
    def test_a_verse_is_not_recalled_past_headings_without_its_words(self):
        """LinkerToOtzaria#47: "(שם)" of a manuscript, 120 headings after "ובאיוב כ"ט, ט"ז"; the resolver goes on for ever."""
        def lines(gap, said):
            return ['כדכתיב (ישעיה יז, ה) והיה כאסף', *['<h3>הלכה</h3>', 'סתם'] * gap, f'{said} (שם).']
        def ner(text):
            return [(0, 'ישעיה יז, ה', [('NAMED', 'ישעיה'), ('NUMBERED', 'יז, ה')], ['Isaiah 17:5']),
                    (len(text) - 1, 'שם', [('IBID', 'שם')], ['Isaiah 17:5'])]
        for gap, said, kept in ((0, 'ולא ידון בו כלל', True), (1, 'ולא ידון בו כלל', True), (2, 'ולא ידון בו כלל', False),
                                (30, 'ולא ידון בו כלל', False), (2, 'שנאמר והיה כאסף קציר', True), (30, 'שנאמר והיה כאסף קציר', True)):
            for size in (1, 3, 100):
                with self.subTest(gap=gap, said=said, size=size):
                    text = lines(gap, said)
                    self.assertEqual([target for *_, target in self.book(text, ner(text), size)], ['Isaiah 17:5'] * (1 + kept))
        # The distance is from the last link that stands: "ויאבק - ... (בראשית לב כה)", and under every commentator after it "(שם)".
        def chain(*gaps):
            text, ner = ['כדכתיב (ישעיה יז, ה) והיה כאסף'], [(0, 'ישעיה יז, ה', [('NAMED', 'ישעיה'), ('NUMBERED', 'יז, ה')], ['Isaiah 17:5'])]
            for at, gap in enumerate(gaps):
                text += [*['<h4>רש"י</h4>'] * gap, f'מפרש {"אבגדהו"[at]} ולא ידון בו (שם).']
                ner.append((len(text) - 1, 'שם', [('IBID', 'שם')], ['Isaiah 17:5']))
            return text, ner
        for gaps, kept in (((1, 1, 1, 1), 5), ((1, 0, 1), 4), ((1, 2, 1, 1), 2), ((2, 1, 1), 1)):  # none goes on from a dropped one
            for size in (1, 2, 100):
                with self.subTest(gaps=gaps, size=size):
                    text, ner = chain(*gaps)
                    self.assertEqual(len(self.book(text, ner, size)), kept)

    def test_a_chapter_and_verse_go_past_a_page_named_on_the_way(self):
        """"כבבכורות כ"ו ב' ... (שם שם לב)" after "(במדבר יח, יט)": no page is a chapter and a verse."""
        def second(line, anchor, target, first='כדכתיב (ויקרא כו, כג) ואם באלה'):
            parts = [('IBID', 'שם'), *(('NUMBERED', word) for word in anchor.split()[1:])]
            ner = [(0, 'ויקרא כו, כג', [('NAMED', 'ויקרא'), ('NUMBERED', 'כו, כג')], ['Leviticus 26:23']), (1, anchor, parts, [target])]
            return [found for at, printed, found in self.book([first, line], ner) if at and printed == anchor]
        page = 'כבמסכת סוטה דף ז ע"א דבר, ואין נותנים להם '
        for anchor, target, kept in (('שם שם כז', 'Leviticus 26:27', True), ('שם כז כח', 'Leviticus 27:28', True),
                                     ('שם כז כח', 'Leviticus 26:28', False)):  # not what is printed
            with self.subTest(anchor=anchor, target=target):
                self.assertEqual(second(f'{page}({anchor}) דבר', anchor, target), [target] * kept)
        # Another book of Scripture, which the resolver never saw, was cited after its own.
        self.assertEqual(second(f'ונאמר (ישעיה יז, ו) {page}(שם כז כח) דבר', 'שם כז כח', 'Leviticus 27:28'), [])

    def test_a_lone_ibid_after_both_sides_of_a_page(self):
        lines = ['הנה (שבת לא א\' ב\') דבר', 'ועוד דבר (שם) דבר']
        ner = [(0, "שבת לא א' ב'", [('NAMED', 'שבת'), ('NUMBERED', "לא א' ב'")], ['Shabbat 31b']), (1, 'שם', [('IBID', 'שם')], ['Shabbat 31b'])]
        with mock.patch.object(lb, '_tractate_names', lambda: {'שבת': 'Shabbat'}), mock.patch.object(lb, '_paren_daf_quoted', return_value=False):
            self.assertEqual(self.targets(*lines, ner=ner), ['Shabbat 31', 'Shabbat 31'])

    def test_the_side_printed_beats_the_side_resolved(self):
        """LinkerToOtzaria#46, through process_book; a "שם" goes on from the corrected page."""
        lines = ['הנה (שבת לא ע"א) ועוד (שם)']
        ner = [(0, 'שבת לא ע"א', [('NAMED', 'שבת'), ('NUMBERED', 'לא ע"א')], ['Shabbat 31b'])]
        for quoted, expected in ((False, ['Shabbat 31a', 'Shabbat 31a']), (True, ['Shabbat 31b', 'Shabbat 31b'])):
            with self.subTest(quoted=quoted), mock.patch.object(lb, '_tractate_names', lambda: {'שבת': 'Shabbat'}), \
                    mock.patch.object(lb, '_paren_daf_quoted',
                                      side_effect=lambda c, s, e, ref, stop: quoted and ref.normal() == 'Shabbat 31b'):
                self.assertEqual(self.targets(*lines, ner=ner), expected)

    def test_forms_after_a_page(self):
        first = 'אמרו (שבת לא ע"א) דבר, ועוד '
        self.check((
            (first + '(שם לג ע"ב)', 'Shabbat 31a; Shabbat 33b'), (first + '[שם לג:]', 'Shabbat 31a; Shabbat 33b'),
            (first + "(שם  ל״ג ב')", 'Shabbat 31a; Shabbat 33b'), (first + '(<b>שם</b> לג, ב)', 'Shabbat 31a; Shabbat 33b'),
            (first + "(שם ל''ג ע''ב.)", 'Shabbat 31a; Shabbat 33b'), (first + '(שם דף לג)', 'Shabbat 31a; Shabbat 33'),
            (first + '(שם ע"ב)', 'Shabbat 31a; Shabbat 31b'), (first + '(שם שם ב)', 'Shabbat 31a; Shabbat 31b'),
            (first + '(שם)', 'Shabbat 31a; Shabbat 31a'), (first + '(ועיין שם לג: ושם לד.)', 'Shabbat 31a; Shabbat 33b; Shabbat 34a'),
            (first + '(שם כא.)', 'Shabbat 31a; Shabbat 21a'),  # "שם" may turn back
            ('כדכתיב (ישעיה יז, ה) והיה כאסף|' + first + '(שם לג:)', 'Isaiah 17:5; Shabbat 31a'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף|' + first + '(שם לג:) דבר', 'Isaiah 17:5; Shabbat 31a; Shabbat 33b'),
        ))

    def test_after_a_whole_chapter_only_a_page_is_read(self):
        def after(text, normal='Shabbat 31a-60b'):
            place = lb._PrintedPlace(0, PageRef(normal), False, 0, None)
            return [r.normal() for _, _, r in lb.printed_ibid_citations(text, [], place, PageRef, line_index=1)[1]]
        self.assertEqual([after(f'ועוד {ibid} דבר') for ibid in ('(שם)', '(שם ע"ב)', '(שם לג:)')], [[], [], ['Shabbat 33b']])
        self.assertEqual(after('ועוד (שם ע"ב) דבר', 'Shabbat 31a-32a'), ['Shabbat 32b'])

    def test_what_a_page_chain_does_not_read(self):
        first = 'אמרו (שבת לא ע"א) דבר, ועוד '
        for tail in ('(שם ב)', '(שם פ"ב)', '(שם קצ.)', '(שם לג: דבר)', '(שם ד"ה דבר)', '(שם סי\' ג)', '(שם לג'):
            with self.subTest(tail=tail):
                self.assertEqual(self.targets(first + tail), ['Shabbat 31a'])

    def test_it_goes_on_line_after_line(self):
        lines = ['אמרו (שבת לא ע"א).', 'סתם שורה', 'ועוד (שם לג ע"ב).', 'ועוד (שם)', 'ועוד (סוטה ז.)', 'ועוד (שם ח.)']
        self.assertEqual(self.targets(*lines), ['Shabbat 31a', 'Shabbat 33b', 'Sotah 7a', 'Sotah 8a'])
        self.quoted['Shabbat 33b'] = 2  # on another line "(שם)" alone needs the quotation
        self.assertEqual(self.targets(*lines), ['Shabbat 31a', 'Shabbat 33b', 'Shabbat 33b', 'Sotah 7a', 'Sotah 8a'])

    def test_a_bare_ibid_is_linked_only_close_after_its_address(self):
        first, far = 'אמרו (שבת לא ע"א) ', 'דבר ועוד דבר ' * 20
        self.assertEqual(self.targets(first + 'ועוד (שם) דבר'), ['Shabbat 31a'] * 2)
        for tail in (far + '(שם) דבר', 'ועוד (שם) דבר ועוד [שם] דבר', 'ולעיל (שם) ביארנו', '[ראה שם] דבר', 'עיין (שם) דבר',
                     'ולעיל (שם) כבר כתבנו דבר'):
            with self.subTest(tail=tail):
                count = 2 if tail.count('שם') == 2 else 1
                self.assertEqual(self.targets(first + tail), ['Shabbat 31a'] * count)
        self.quoted['Shabbat 31a'] = 2
        for tail in (far + '(שם) דבר', '[ראה שם] דבר'):
            self.assertEqual(self.targets(first + tail), ['Shabbat 31a'] * 2)

    def test_a_bare_ibid_opening_a_line_is_the_place_it_glosses(self):
        self.assertEqual(self.targets('אמרו (שבת לא ע"א)', '[שם]: דבר'), ['Shabbat 31a'])
        self.assertEqual(self.targets('אמרו (שבת לא ע"א)', '(שם לג:) דבר'), ['Shabbat 31a', 'Shabbat 33b'])

    def test_only_what_is_printed_before_counts(self):
        self.assertEqual(self.targets('אמרו (שם לג ע"ב) ועוד (שבת לא ע"א)'), ['Shabbat 31a'])

    def test_what_ends_the_chain(self):
        first = 'אמרו (שבת לא ע"א) '
        for between in ('(כ"ב ע"ב)', '(ירושלמי ברכות)', '(הלכות תשובה פ"ג)', '(שם סי\' ג)', '(ברמב"ם)', '(בשלח שם)',
                        '(וישב)'):
            with self.subTest(between=between):
                self.assertEqual(self.targets(f'{first} דבר {between} ועוד (שם לג ע"ב)'), ['Shabbat 31a'])
                self.assertEqual(self.targets(first, f'דבר {between}', 'ועוד (שם לג ע"ב)'), ['Shabbat 31a'])
        for between in ('(כלומר דבר)', '(ג)', '[את]', '(נ"א אחר)', '(וכו\')'):
            with self.subTest(between=between):
                self.assertEqual(self.targets(f'{first} דבר {between} ועוד (שם לג ע"ב)'), ['Shabbat 31a', 'Shabbat 33b'])
        for quoted, more in (({}, []), ({'Shabbat 33b': 2, 'Shabbat 31a': 2}, ['Shabbat 33b'])):  # the quoted words bring it back
            self.quoted = quoted
            self.assertEqual(self.targets(f'{first} דבר (כ"ב ע"ב) ועוד (שם לג ע"ב) דבר'), ['Shabbat 31a', *more])
            # "(שם)" alone is the unplaced page itself.
            self.assertEqual(self.targets(f'{first} דבר (כ"ב ע"ב) ועוד (שם) דבר'), ['Shabbat 31a'])
            # ... but not across a heading.
            self.assertEqual(self.targets(first, '<h3>פרק ב</h3>', 'ועוד (שם לג ע"ב)'), ['Shabbat 31a'])

    def test_a_citation_the_resolver_failed_on_ends_it(self):
        lines = ['אמרו (שבת לא ע"א) וכן ברמב"ם הלכות דעות, ועוד (שם לג ע"ב)']
        failed = [(0, 'ברמב"ם הלכות דעות', [('NAMED', 'רמב"ם'), ('NAMED', 'הלכות דעות')], [])]
        self.assertEqual(self.targets(*lines, ner=failed), ['Shabbat 31a'])

    def test_another_work_on_the_way_needs_the_quotation(self):
        text = 'אמרו (שבת לא ע"א) דבר, וכתב הרמב"ם דבר אחר, ולכן נראה לומר (שם לג ע"ב) דבר'
        self.assertEqual(self.targets(text), ['Shabbat 31a'])
        self.quoted = {'Shabbat 33b': 2}
        self.assertEqual(self.targets(text), ['Shabbat 31a', 'Shabbat 33b'])

    def test_a_writer_before_the_bracket_owns_it(self):
        self.assertEqual(self.targets('אמרו (שבת לא ע"א) ועיין ברש"י (שם לג ע"ב)'), ['Shabbat 31a'])

    def test_scripture_is_no_page(self):
        self.assertEqual(self.targets('אמרו (שבת לא ע"א) דבר, דכתיב (שם) והיה'), ['Shabbat 31a'])

    def test_a_footnote_has_its_own_chain(self):
        text = 'אמרו (שבת לא ע"א) דבר<i class="footnote">ועיין (סוטה ז.) ועוד (שם ח.)</i> ועוד (שם לג ע"ב)'
        self.assertEqual(self.targets(text), ['Shabbat 31a', 'Sotah 7a', 'Sotah 8a', 'Shabbat 33b'])


class VerseChainTest(Fixture):
    def test_forms_after_a_verse(self):
        self.check((
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב (שם פסוק ו) ונשאר בו', 'Isaiah 17:5; Isaiah 17:6'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב (שם שם, ז) ביום ההוא', 'Isaiah 17:5; Isaiah 17:7'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב [שם י ו] בגוי חנף', 'Isaiah 17:5; Isaiah 10:6'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב (שם) קמה וזרעו שבלים', 'Isaiah 17:5; Isaiah 17:5'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב (שם) ונשאר בו עוללת', 'Isaiah 17:5; Isaiah 17:6'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב (שם) בגוי חנף אשלחנו', 'Isaiah 17:5'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב (שם) דבר אחר', 'Isaiah 17:5'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף (ג) ונשאר בו עוללת (שם) דבר אחר', 'Isaiah 17:5; Isaiah 17:6'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף (ג) ונשאר בו עוללת (שם) ביום ההוא ישעה האדם', 'Isaiah 17:5'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב (שם כה) דבר אחר', 'Isaiah 17:5; Isaiah 25'),  # no verse 25
            ('כדכתיב (ויקרא כו, כג) והלכתם, וכתיב (שם כז) ואם בזאת לא תשמעו לי', 'Leviticus 26:23; Leviticus 26:27'),
            ('כדכתיב (ויקרא כו, כג) והלכתם, וכתיב (שם כז) אך כל חרם אשר', 'Leviticus 26:23; Leviticus 27'),
            ('כדכתיב (ויקרא כו, כג) והלכתם, וכתיב (שם כז) דבר אחר', 'Leviticus 26:23'),
            ('כדכתיב (ישעיה יז, ה) והיה כאסף, ואמרו חז"ל (שם) דבר', 'Isaiah 17:5'),
            # A run of verses in the chapter cited, or of chapters: only by the words quoted.
            ('כדכתיב (ויקרא כו, כג) והלכתם, וכתיב (שם כה-כז) והבאתי עליכם חרב', 'Leviticus 26:23; Leviticus 26:25-27'),
            ('כדכתיב (ויקרא כו, כג) והלכתם, וכתיב (שם כה-כז) דבר אחר', 'Leviticus 26:23'),
        ))

    def test_a_number_after_a_chapter_alone_is_a_chapter_unless_its_verse_is_quoted(self):
        self.check((
            ('כדכתיב (ישעיה יז) והיה כאסף, וכתיב (שם ו) ונשאר בו עוללת', 'Isaiah 17; Isaiah 17:6'),
            ('כדכתיב (ישעיה יז) והיה כאסף, וכתיב (שם י) בגוי חנף אשלחנו', 'Isaiah 17; Isaiah 10'),
            ('כדכתיב (ישעיה יז) והיה כאסף, וכתיב (שם י) דבר אחר', 'Isaiah 17; Isaiah 10'),
            ('כדכתיב (ישעיה יז) והיה כאסף, וכתיב (שם פרק ו) ונשאר בו עוללת', 'Isaiah 17'),  # not the verse
        ))

    def test_the_words_after_the_ibid_choose_between_a_chapter_and_a_verse(self):
        """"(דברים לא, כא) וענתה השירה ... (שם כא) וענו ואמרו": the words before may be of the address before."""
        verse, chapter = 'Isaiah 17:6', 'Isaiah 10'
        for number, proved, after, expected in (
                ('י', {'Isaiah 17:10', chapter}, {chapter}, chapter), ('ו', {verse, 'Isaiah 6'}, {verse}, verse),
                ('ו', {verse, 'Isaiah 6'}, set(), None), ('ו', {verse, 'Isaiah 6'}, {verse, 'Isaiah 6'}, None), ('ו', {verse}, set(), verse)):
            text = f'כדכתיב (ישעיה יז, ה) והיה כאסף, דבר (שם {number}) דבר'
            with self.subTest(proved=proved, after=after), mock.patch.object(
                    lb, '_pi_proved', lambda _, ref, *__, **___: ref.normal() in proved), mock.patch.object(
                    lb, '_pi_said_after', lambda _, ref: ref.normal() in after), mock.patch.object(
                    VerseRef, 'is_empty', lambda ref: False):
                self.assertEqual(self.targets(text), ['Isaiah 17:5', *([expected] if expected else [])])

    def test_a_lone_ibid_past_words_that_look_like_a_page(self):
        """"(משלי י"ג) תוחלת ממושכה מחלה לב. ... שנאמר (שם) ועץ חיים תאוה באה": no page of Challah between them."""
        first = 'כדכתיב (ישעיה יז) והיה כאסף, דף לב. '
        with mock.patch.object(lb, '_pi_passed_over', lambda *_a, **_k: True):
            self.assertEqual(self.targets(first + 'שנאמר (שם) ונשאר בו עוללת כנקף זית'), ['Isaiah 17', 'Isaiah 17'])
            self.assertEqual(self.targets(first + 'שנאמר (שם) דבר אחר לגמרי'), ['Isaiah 17'])
        near = 'כדכתיב (ישעיה יז, ה) דבר, ועוד והיה כאסף קציר קמה (שם) דבר'
        for passed, expected in ((False, ['Isaiah 17:5'] * 2), (True, ['Isaiah 17:5'])):
            with self.subTest(passed=passed), mock.patch.object(lb, '_pi_passed_over', lambda *_a, **_k: passed):
                self.assertEqual(self.targets(near), expected)

    def test_the_verse_that_opens_the_extract(self):
        """"אך כל חרם - ... (שם שם כח)": three words that Tanakh has once, in a verse of that number."""
        for text, expected in (('אך כל חרם: דבר גדול (שם שם כח).', ['Leviticus 27:28']), ('אך כל: דבר גדול (שם שם כח).', []),
                               ('אך כל חרם: דבר גדול (שם שם כז).', []), ('אך כל חרם: דבר גדול (שם כו כח).', [])):
            at = text.index('שם')
            number = {'ז': 27, 'ח': 28}[text[text.index(')') - 1]]
            mark = lb._PrintedMark(at, text.index(')'), ref_factory(f'Leviticus 26:{number}'), False, True, True)
            with self.subTest(text=text):
                changed = lb.printed_ibid_citations(text, [mark], lb._PrintedPlace(0, ref_factory('Leviticus 26:23'), False, 0, None),
                                                    ref_factory, line_index=1)[0]
                self.assertEqual([ref.normal() for _, ref in changed if ref], expected)
        with mock.patch.object(lb, '_pi_extract_verse', lambda *_: ref_factory('Isaiah 25:4')):  # a "שם" the model did not see
            self.assertEqual(self.targets('כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב (שם שם ז) ביום'), ['Isaiah 17:5', 'Isaiah 25:4'])

    def test_after_a_book_that_the_printed_name_corrected(self):
        """"בישעיה (יז, ה)" that the resolver read in Judges: its own next "שם" is in Judges too."""
        lines = ['כמבואר בישעיה (יז, ה) דבר', 'סתם שורה', 'ועוד (שם ז) דבר']
        mock.patch.object(lb, '_qe_holds_run', return_value=False).start()
        first = (0, '(יז, ה)', [('NUMBERED', 'יז'), ('NUMBERED', 'ה')], ['Judges 17:8'])
        for ner in ([first], [first, (2, '(שם ז)', [('IBID', 'שם'), ('NUMBERED', 'ז')], ['Judges 17:7'])]):
            for size in (100, 1):
                with self.subTest(ner=len(ner), size=size):
                    self.assertEqual([target for _, _, target in self.book(lines, ner, size)], ['Isaiah 17:5', 'Isaiah 17:7'])


    def test_after_a_page_that_the_resolver_read_in_a_book_of_tanakh(self):
        lines = ['אמרו בכתובות (דף ה עמוד א) דבר', 'ועוד (שם ז) דבר']
        mock.patch.object(lb, '_qe_holds_run', return_value=False).start()
        mock.patch.object(lb, '_is_input_error', side_effect=lambda error: isinstance(error, ValueError)).start()
        first = (0, 'דף ה עמוד א', [('NUMBERED', 'ה')], ['Judges 17:8'])
        for ner in ([first], [first, (1, '(שם ז)', [('IBID', 'שם'), ('NUMBERED', 'ז')], ['Judges 17:7'])]):
            for size in (100, 1):
                with self.subTest(ner=len(ner), size=size):
                    self.assertEqual([target for _, _, target in self.book(lines, ner, size)], ['Ketubot 5a', 'Ketubot 7'])


class UnitChainTest(unittest.TestCase):
    """After the Mishnah, the Yerushalmi and the Tosefta."""

    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_qe_target', side_effect=units.target).start()
        mock.patch.object(lb, 'clause_names_a_work', return_value=False).start()

    def after(self, place, text):
        place = lb._PrintedPlace(0, units.Ref(place), False, 0, None)
        return [ref.normal() for _, _, ref in lb.printed_ibid_citations(text, [], place, units.Ref, line_index=1)[1]]

    def test_forms(self):
        for place, text, expected in (
                ('Mishnah Kelim 1:9', 'ועוד (שם פ"ב מ"ג) דבר', ['Mishnah Kelim 2:3']),
                ('Mishnah Kelim 1:9', "ועוד [שם פ״ב מ''ג.] דבר", ['Mishnah Kelim 2:3']),
                ('Mishnah Kelim 1:9', 'ועוד (שם מ"ד) דבר', ['Mishnah Kelim 1:4']),
                ('Mishnah Kelim 1:9', 'ועוד (שם פרק ג) דבר', ['Mishnah Kelim 3']),
                ('Pirkei Avot 1:3', 'ועוד (שם ד, ב) דבר', ['Pirkei Avot 4:2']),
                ('Pirkei Avot 1:3', 'ועוד (שם) דבר', []),  # alone, and on another line
                ('Pirkei Avot 1:3', 'ועוד (שם ד) דבר', []),  # a chapter or a mishnah
                ('Pirkei Avot 4:3', 'ועוד (שם יז) יפה שעה אחת בתשובה ומעשים טובים בעולם הזה', ['Pirkei Avot 4:17']),
                ('Jerusalem Talmud Sotah 8:2', 'ועוד (שם פ"ט ה"ג) דבר', ['Jerusalem Talmud Sotah 9:3']),
                ('Mishnah Kelim 1:9', 'ועוד (שם פ"ב ה"ג) דבר', []),  # a halakhah is another work's
                ('Mishnah Kelim 1:9', 'ועוד בר"ש (שם פ"ב מ"ג) דבר', [])):
            with self.subTest(place=place, text=text):
                self.assertEqual(self.after(place, text), expected)


class EveryPlaceTest(Fixture):
    PLACES = (None, ('ibid',), ('bavli', 'Shabbat', None, None), ('bavli', 'Shabbat', 31, None), ('bavli', 'Shabbat', 31, 'א'),
              ('tanakh', 'Genesis', 1, None, ',', ''), ('tanakh', 'Genesis', 1, 2, ',', ''),
              ('mishnah', 'mishnah', 'Shabbat', 1, None, ''), ('mishnah', 'tosefta', 'Shabbat', 1, 2, 'ה'),
              ('mishnah', '', 'Shabbat', 1, 2, 'מ'))
    ADDRESSES = ('שם', 'ו ע"ב', 'ה', 'ה, ב', 'שם ה', "ע\"ב", 'ב.', 'פ"ב', 'פ"ב מ"ג', 'פ"ב ה"ג', 'מ"ג', 'פסוק ג', 'סי\' ה',
                 'סעיף ב', 'סק"ג', 'ו.', 'ופ"ג', 'ח"ב קעח.', 'א-ב', 'א ב ג', '', '"', "'", 'שבת')

    def test_a_family_reads_after_any_place(self):
        """"(שם ו ע"ב)" after a whole chapter of the Gemara, which is a place without a page."""
        for place in self.PLACES:
            for address in self.ADDRESSES:
                text = f'דבר ({address}) דבר'
                bracket = lb._PrintedBracket(text, 4, 5 + len(address), text, 4, 5 + len(address), PageRef, None, '', None)
                for family in lb._PA_FAMILIES:
                    with self.subTest(place=place, address=address, family=family.__name__):
                        for end, key, _ in family(bracket, 5, place):
                            self.assertTrue(5 < end <= bracket.close and key[0])


class OlderCitationTest(Fixture):
    """The resolver's own "שם" after an address it never saw."""
    NAMED = (0, 'שבת לא ע"א', [('NAMED', 'שבת'), ('NUMBERED', 'לא'), ('NUMBERED', 'ע"א')], ['Shabbat 31a'])

    def links(self, middle, anchor, parts, stale):
        lines = ['אמרו (שבת לא ע"א) דבר', f'{middle} ועוד ({anchor}) דבר']
        found = self.book(lines, [self.NAMED, (1, anchor, parts, [stale])])[1:]
        return sorted(found, key=lambda link: lines[1].index(link[1]))

    def test_it_is_read_from_the_printed_address(self):
        ibid = [('IBID', 'שם'), ('NUMBERED', 'ח.')]
        self.assertEqual(self.links('ואמרו (סוטה ז.)', 'שם ח.', ibid, 'Shabbat 8a'),
                         [(1, 'סוטה ז.', 'Sotah 7a'), (1, 'שם ח.', 'Sotah 8a')])
        self.assertEqual(self.links('ואמרו (סוטה ז.)', 'שם קיט.', [('IBID', 'שם'), ('NUMBERED', 'קיט.')], 'Shabbat 119a'),
                         [(1, 'סוטה ז.', 'Sotah 7a')])  # no such page: dropped
        self.quoted = {'Shabbat 8a': 2}
        self.assertEqual(self.links('ואמרו (סוטה ז.)', 'שם ח.', ibid, 'Shabbat 8a')[1:], [(1, 'שם ח.', 'Shabbat 8a')])

    def test_a_writer_there_writes_on_the_page_cited_last(self):
        def ritva(page):
            ref = ref_factory(page)
            ref.index = NS(title=f'Ritva on {ref.index.title}', categories=['Talmud', 'Bavli', 'Rishonim on Talmud'],
                           dependence='Commentary', base_text_titles=[ref.index.title])
            ref.value = f'Ritva on {page}'
            return ref
        for line, last, seen, target, kept in (
                # The resolver has no Ritva on the page cited last, and went back to an older tractate.
                ('אמרו בשבת (לא ע"א) וכן ביבמות (לג ע"א) והריטב"א שם כתב', 'Yevamot 33a', True, 'Shabbat 31a', False),
                ('אמרו בשבת (לא ע"א) וכן ביבמות (לג ע"א) והריטב"א שם כתב', 'Yevamot 33a', False, 'Shabbat 31a', False),
                ('אמרו בשבת (לא ע"א) וכן ביבמות (לג ע"א) והריטב"א שם כתב', 'Yevamot 33a', False, 'Yevamot 33a', True),
                ('ביבמות (לג ע"א) ובשבת (לא ע"א) וביבמות הריטב"א שם כתב', 'Shabbat 31a', True, 'Yevamot 33a', True),
                ('ביבמות (לג ע"א) ובשבת (לא ע"א) והריטב"א שם ד"ה אמר', 'Shabbat 31a', True, 'Yevamot 33a', True)):
            first, second = (match.span() for match in re.finditer(r'\S+ \(.+?\)', line))
            note = re.search(r'הריטב"א שם(?: ד"ה אמר)?', line).span()
            older = 'Yevamot 33a' if last == 'Shabbat 31a' else 'Shabbat 31a'
            marks = [lb._PrintedMark(*first, ref_factory(older), False, True, False),
                     lb._PrintedMark(*second, ref_factory(last), False, seen, False),
                     lb._PrintedMark(*note, ritva(target), False, True, False)]
            with self.subTest(line=line, target=target, seen=seen), mock.patch.object(
                    lb, '_tractate_names', lambda: {'יבמות': 'Yevamot', 'שבת': 'Shabbat'}):
                changed = lb.printed_ibid_citations(
                    line, marks, None, lambda name: ref_factory(name if re.search(r'\d', name) else f'{name} 5'))[0]
                self.assertEqual(changed, [] if kept else [(marks[2], None)])

    def test_a_writer_cited_on_that_page_before_stays(self):
        def rashba(page):
            ref = ref_factory(page)
            ref.index = NS(title=f'Rashba on {ref.index.title}', categories=['Talmud', 'Bavli', 'Rishonim on Talmud'],
                           dependence='Commentary', base_text_titles=[ref.index.title])
            ref.value = f'Rashba on {page}'
            return ref
        for first, kept in (('הרשב"א (שבת לא ע"א)', True), ('בגמרא (שבת לא ע"א)', False)):
            line = f'{first} וכן ביבמות (לג ע"א) והרשב"א שם כתב'
            one, two = (match.span() for match in re.finditer(r'\S+ \(.+?\)', line))
            note = re.search('והרשב"א שם', line).span()
            marks = [lb._PrintedMark(*one, rashba('Shabbat 31a') if kept else ref_factory('Shabbat 31a'), False, True, False),
                     lb._PrintedMark(*two, ref_factory('Yevamot 33a'), False, True, False),
                     lb._PrintedMark(*note, rashba('Shabbat 31a'), False, True, False)]
            with self.subTest(first=first), mock.patch.object(lb, '_tractate_names', lambda: {'יבמות': 'Yevamot', 'שבת': 'Shabbat'}):
                changed = lb.printed_ibid_citations(
                    line, marks, None, lambda name: ref_factory(name if re.search(r'\d', name) else f'{name} 5'))[0]
                self.assertEqual(changed, [] if kept else [(marks[2], None)])

    def test_a_writer_after_another_on_that_page_stays(self):
        """"הרשב"א במגילה ב: הקשה ... הא איתא בסנהדרין כא: ... וראה בריטב"א שם": both write on Megillah 2."""
        def on(writer, page):
            ref = ref_factory(page)
            ref.index = NS(title=f'{writer} on {ref.index.title}', categories=['Talmud', 'Bavli', 'Rishonim on Talmud'],
                           dependence='Commentary', base_text_titles=[ref.index.title])
            ref.value = f'{writer} on {page}'
            return ref
        line = 'הרשב"א (שבת לא ע"א) הקשה הא איתא ביבמות (לג ע"א) וראה בריטב"א שם דבר'
        one, two = (match.span() for match in re.finditer(r'\S+ \(.+?\)', line))
        note = re.search('בריטב"א שם', line).span()
        for before, last, kept in (
                (on('Rashba', 'Shabbat 31a'), 'Shabbat 31', True), (on('Rashba', 'Shabbat 31a'), 'Shabbat 31a', True),
                (on('Rashba', 'Shabbat 31a'), 'Shabbat 40a', False), (on('Rashba', 'Shabbat 31a'), 'Sotah 31a', False),
                (ref_factory('Shabbat 31a'), 'Shabbat 31a', False)):  # the Gemara itself is no writer's page
            marks = [lb._PrintedMark(*one, before, False, True, False), lb._PrintedMark(*two, ref_factory('Yevamot 33a'), False, True, False),
                     lb._PrintedMark(*note, on('Ritva', last), False, True, False)]
            with self.subTest(before=before.normal(), last=last), mock.patch.object(
                    lb, '_tractate_names', lambda: {'יבמות': 'Yevamot', 'שבת': 'Shabbat'}):
                changed = lb.printed_ibid_citations(
                    line, marks, None, lambda name: ref_factory(name if re.search(r'\d', name) else f'{name} 5'))[0]
                self.assertEqual(changed, [] if kept else [(marks[2], None)])

    def test_after_both_sides_of_a_page(self):
        """"(שם לא א וב) ... (שם)": what stands on either side."""
        for between, place in (('וב', 'Shabbat 31'), ('', 'Shabbat 31a')):
            line = f'אמרו (שבת לא א {between}) דבר'
            end = line.index('לא א') + 4
            mark = lb._PrintedMark(line.index('שבת'), end, ref_factory('Shabbat 31a'), False, True, False)
            with self.subTest(between=between):
                _, _, walked = lb.printed_ibid_citations(line, [mark], None, ref_factory)
                self.assertEqual(walked.ref.normal(), place)

    def test_the_leaf_cited_or_the_next(self):
        for one, two, expected in (('Shabbat 31b', 'Shabbat 32a', True), ('Shabbat 31b', 'Shabbat 31a', True),
                                   ('Shabbat 31b', 'Shabbat 33a', False), ('Shabbat 31b', 'Shabbat 30b', False),
                                   ('Shabbat 31b', 'Sotah 32a', False), ('Isaiah 17:5', 'Shabbat 32a', False)):
            with self.subTest(one=one, two=two):
                self.assertIs(lb._pi_next_page(ref_factory(one), ref_factory(two)), expected)

    def test_a_note_after_a_note(self):
        """The resolver's "שם" in a note goes on from the note before it, though the text stands elsewhere."""
        def note(text):
            return f'<i class="footnote">{text}</i>'

        def changed(between, last='Sotah 8a'):
            line = f'אמרו (שבת לא ע"א) דבר{note("סוטה ז ע״א")}{between}{note("שם, ח ע״א")} דבר'
            marks = [lb._PrintedMark(*re.search(anchor, line).span(), ref_factory(target), False, True, ibid)
                     for anchor, target, ibid in ((r'שבת לא ע"א', 'Shabbat 31a', False), ('סוטה ז ע״א', 'Sotah 7a', False),
                                                  ('שם, ח ע״א', last, True))]
            found = lb.printed_ibid_citations(line, marks, None, ref_factory)[0]
            return [ref and ref.normal() for mark, ref in found if mark is marks[-1]]
        self.assertEqual(changed(' מום בו, וכתוב'), [])
        self.assertNotEqual(changed(' מום בו, וכתוב', 'Ketubot 8a'), [])  # goes back to neither

    def test_a_page_after_the_same_tractate_in_another_work_stays(self):
        place = lb._PrintedPlace(0, NS(index=NS(title='Jerusalem Talmud Shabbat', categories=['Talmud', 'Yerushalmi']),
                                       sections=[2], toSections=[2], normal=lambda: 'Jerusalem Talmud Shabbat 2'),
                                 True, 0, None)
        text = 'ועוד [שם בדף ח.] דבר'
        for stale, changed in (('Shabbat 8a', []), ('Sotah 8a', [None])):
            mark = lb._PrintedMark(6, 15, ref_factory(stale), False, True, True)
            found = lb.printed_ibid_citations(text, [mark], place, ref_factory, line_index=1)[0]
            self.assertEqual([ref for _, ref in found], changed)

    def test_the_word_before_the_bracket_is_read_again_too(self):
        lines = ['אמרו (שבת לא ע"א) דבר', 'ואמרו (סוטה ז.) ועוד שם (ח.) דבר ועוד (שם ט.) דבר']
        found = self.book(lines, [self.NAMED, (1, 'שם (ח.', [('IBID', 'שם'), ('NUMBERED', 'ח.')], ['Shabbat 8a'])])
        self.assertNotIn('Shabbat 8a', [target for _, _, target in found])
        self.assertNotIn('Shabbat 9a', [target for _, _, target in found])

    def test_an_anchor_over_two_brackets_changes_once(self):
        lines = ['אמרו (שבת לא ע"א) דבר', 'ואמרו (סוטה ז.) ועוד שם (ח.) (ט.) דבר']
        found = self.book(lines, [self.NAMED, (1, 'שם (ח.) (ט.', [('IBID', 'שם'), ('NUMBERED', 'ח.')], ['Shabbat 8a'])])
        self.assertNotIn('Shabbat 8a', [target for _, _, target in found])

    def test_a_side_read_as_page_72_is_read_again(self):
        line = 'אמרו (שבת לא ע"א) דבר, ועוד (שם ע"ב) דבר ועוד (שם לג.) דבר'
        side = (0, 'שם ע"ב', [('IBID', 'שם'), ('NUMBERED', 'ע"ב')], ['Shabbat 72'])
        for ner in ([self.NAMED], [self.NAMED, side]):
            self.assertEqual(sorted(target for _, _, target in self.book([line], ner)),
                             ['Shabbat 31a', 'Shabbat 31b', 'Shabbat 33a'])

    def many(self, text, *ibids):
        """The targets of the second line, whose "שם" links the resolver took from Shabbat."""
        lines = ['אמרו (שבת לא ע"א) דבר', text]
        ner = [self.NAMED] + [(1, anchor, [('IBID', 'שם'), ('NUMBERED', anchor.split()[-1])], [target]) for anchor, target in ibids]
        found = [(at, target) for line, at, target in self.book(lines, ner) if line]
        return [target for _, target in sorted(found, key=lambda link: text.index(link[0]))]

    def test_every_link_of_a_bracket_is_read_again(self):
        for text, expected in (
                ('ואמרו (סוטה ז.) ועוד (שם ח., שם ט.) דבר ועוד (שם י.) דבר', ['Sotah 7a', 'Sotah 8a', 'Sotah 9a', 'Sotah 10a']),
                ('ואמרו (סוטה ז.) ועוד (עיין שם ח., ושם ט.) דבר ועוד (שם י.) דבר', ['Sotah 7a', 'Sotah 8a', 'Sotah 9a', 'Sotah 10a']),
                ('ואמרו (סוטה ז.) ועוד (שם ח.) (שם ט.) דבר ועוד (שם י.) דבר', ['Sotah 7a', 'Sotah 8a', 'Sotah 9a', 'Sotah 10a'])):
            anchors = [(f'שם {page}', f'Shabbat {number}a') for page, number in (('ח.', 8), ('ט.', 9))]
            for ibids in (anchors, anchors[:1], [*anchors, ('שם י.', 'Shabbat 10a')]):
                with self.subTest(text=text, ibids=len(ibids)):
                    found = self.many(text, *ibids)
                    self.assertFalse([target for target in found if target.startswith('Shabbat')], found)
                    if len(ibids) > 1:
                        self.assertEqual(found, expected)

    def test_a_link_under_doubt_is_judged_as_a_new_one(self):
        """What keeps a "שם" without a link also ends the link the resolver made from an older citation."""
        for between in ('(כ"ב ע"ב)', '(הלכות תשובה פ"ג)', 'וכתב הרמב"ם דבר אחר,', 'ובמסכת ברכות ז'):
            text = f'ואמרו (סוטה ז.) ואחר כך {between} ולכן נראה לומר (שם ח.) דבר'
            self.quoted = {}
            with self.subTest(between=between):
                self.assertEqual(self.many(text), ['Sotah 7a'])
                self.assertEqual(self.many(text, ('שם ח.', 'Shabbat 8a')), ['Sotah 7a'])
                self.quoted = {'Sotah 8a': 2}
                self.assertEqual(self.many(text, ('שם ח.', 'Shabbat 8a')), ['Sotah 7a', 'Sotah 8a'])
                self.quoted = {'Shabbat 8a': 2}
                self.assertEqual(self.many(text, ('שם ח.', 'Shabbat 8a')), ['Sotah 7a', 'Shabbat 8a'])

    def test_an_address_in_running_words_moves_the_place(self):
        """"ובמסכת ברכות ז ע"א" is linked without brackets (otzaria#8136), and "(שם ח.)" goes on from it."""
        text = 'ואמרו (סוטה ז.) ואחר כך ובמסכת ברכות ז ע"א ולכן נראה לומר (שם ח.) דבר'
        for ibids in ((), (('שם ח.', 'Shabbat 8a'),)):
            self.assertEqual(self.many(text, *ibids), ['Sotah 7a', 'Berakhot 7a', 'Berakhot 8a'])
        self.assertEqual(self.targets('אמרו (סוטה ז.) דבר', 'ובמסכת ברכות ז ע"א אמרו', 'ועוד (שם ח.) דבר'),
                         ['Sotah 7a', 'Berakhot 7a', 'Berakhot 8a'])

    def test_a_link_that_agrees_with_the_place_stays_under_doubt(self):
        for text in ('ואחר כך (כ"ב ע"ב) ועוד (שם ח.) דבר', 'וכתב הרמב"ם דבר ועוד (שם ח.) דבר'):
            with self.subTest(text=text):
                self.assertEqual(self.many(text, ('שם ח.', 'Shabbat 8a')), ['Shabbat 8a'])

    def test_the_doubt_reaches_a_link_on_a_later_line(self):
        ibid = [(3, 'שם ח.', [('IBID', 'שם'), ('NUMBERED', 'ח.')], ['Shabbat 8a'])]
        lines = ['אמרו (שבת לא ע"א) דבר', 'ואמרו (סוטה ז.) דבר', 'ובמסכת ברכות ז אמרו', 'ועוד (שם ח.) דבר']
        self.assertEqual([target for _, _, target in self.book(lines, [self.NAMED, *ibid])], ['Shabbat 31a', 'Sotah 7a'])
        lines[2] = 'סתם שורה'
        self.assertEqual([target for _, _, target in self.book(lines, [self.NAMED, *ibid])], ['Shabbat 31a', 'Sotah 7a', 'Sotah 8a'])

    def test_an_ibid_goes_on_from_a_running_text_citation(self):
        """#49: "ובמסכת ברכות דף ז ע"א" is linked, so the "שם" after it is Berakhot's."""
        text = 'ואמרו (סוטה ז.) ובמסכת ברכות דף ז ע"א ולכן נראה לומר (שם ח.) דבר'
        for ibids in ((), (('שם ח.', 'Shabbat 8a'),)):
            self.assertEqual(self.many(text, *ibids), ['Sotah 7a', 'Berakhot 7a', 'Berakhot 8a'])

    def test_a_running_text_citation_of_another_work_is_not_the_bavli(self):
        self.assertEqual(self.targets('ועיין בברכות דף ז ע"א שכתב'), ['Berakhot 7a'])
        for work in ('בירושלמי', "ובירוש'", 'ברא"ש', 'במהרש"א', 'ברי"ף', "בתוס'", 'ברש"י', 'בתוספתא', 'בזוהר'):
            with self.subTest(work=work):
                self.assertEqual(self.targets(f'ועיין {work} ברכות דף ז ע"א שכתב'), [])

    def test_after_an_address_the_resolver_saw_nothing_moves(self):
        ibid = [('IBID', 'שם'), ('NUMBERED', 'ח.')]
        self.assertEqual(self.links('ואמרו דבר', 'שם ח.', ibid, 'Shabbat 8a'), [(1, 'שם ח.', 'Shabbat 8a')])

    def after_a_verse_it_saw(self, ibid, stale):
        """The resolver read Isaiah 17:5 and then ``stale`` at the "שם"."""
        text = f'כדכתיב (ישעיה יז, ה) והיה כאסף, וכתיב ({ibid[0]}) {ibid[1]}'
        verse = (0, 'ישעיה יז, ה', [('NAMED', 'ישעיה'), ('NUMBERED', 'יז'), ('NUMBERED', 'ה')], ['Isaiah 17:5'])
        parts = [('IBID', 'שם')] + [('NUMBERED', word) for word in ibid[0].split()[1:]]
        return [target for _, _, target in self.book([text], [verse, (0, ibid[0], parts, [stale])])]

    def test_after_an_address_it_saw_only_a_quotation_moves_it(self):
        for ibid, stale, expected in (
                (('שם', 'ונשאר בו עוללת'), 'Isaiah 17:5', 'Isaiah 17:6'),
                (('שם', 'קמה וזרעו שבלים'), 'Isaiah 17:5', 'Isaiah 17:5'),
                (('שם', 'דבר אחר'), 'Isaiah 17:5', 'Isaiah 17:5'),
                # "(שם י)" is read as verse 10 of the chapter; the words quoted are chapter 10's.
                (('שם י', 'בגוי חנף אשלחנו'), 'Isaiah 17:7', 'Isaiah 10'),
                (('שם י', 'דבר אחר'), 'Isaiah 17:7', 'Isaiah 17:7')):
            with self.subTest(ibid=ibid):
                self.assertEqual(self.after_a_verse_it_saw(ibid, stale), ['Isaiah 17:5', expected])

    def test_a_number_the_resolver_took_from_an_older_book_is_read_as_printed(self):
        """The model may miss an address, tag it for a resolver that fails on it, or find it: "(שם X)" is one place."""
        text = 'אמרו (סוטה ז.) דבר, ונאמר (שבת לא ע"א) דבר, ועוד (שם לג ע"ב) דבר'
        sota = (0, 'סוטה ז.', [('NAMED', 'סוטה'), ('NUMBERED', 'ז.')], ['Sotah 7a'])
        named = [('NAMED', 'שבת'), ('NUMBERED', 'לא'), ('NUMBERED', 'ע"א')]
        parts = [('IBID', 'שם'), ('NUMBERED', 'לג'), ('NUMBERED', 'ע"ב')]
        for number, ner in enumerate((
                [], [sota], [sota, (0, 'שבת לא ע"א', named, [])], [sota, (0, 'שם לג ע"ב', parts, ['Sotah 33b'])],
                [sota, (0, 'שבת לא ע"א', named, []), (0, 'שם לג ע"ב', parts, ['Sotah 33b'])],
                [(0, 'שבת לא ע"א', named, []), (0, 'שם לג ע"ב', parts, ['Berakhot 33b'])],
                [sota, (0, 'שבת לא ע"א', named, ['Shabbat 31a']), (0, 'שם לג ע"ב', parts, ['Shabbat 33b'])])):
            with self.subTest(number):
                self.assertEqual(sorted(self.targets(text, ner=ner)), ['Shabbat 31a', 'Shabbat 33b', 'Sotah 7a'])

    def test_a_reading_this_engine_corrected_is_not_the_antecedent(self):
        """The resolver's history holds its own reading, not the link made of it."""
        named = [('NAMED', 'שבת'), ('NUMBERED', "ד'"), ('NUMBERED', 'ע"ב')]
        for line in ('אמרו [שבת ד\' ע"ב] דבר ואמרו בגמ\' [שם] דבר ועוד (שם ה.) דבר',
                     'אמרו [שבת ד\' ע"ב] דבר ואמרו בגמ\'| [שם] דבר ועוד (שם ה.) דבר'):
            lines = line.split('|')
            at = len(lines) - 1
            ner = [(0, 'שבת ד\' ע"ב', named, ['Shabbat 72']), (at, 'שם', [('IBID', 'שם')], ['Shabbat 72']),
                   (at, 'שם ה.', [('IBID', 'שם'), ('NUMBERED', 'ה.')], ['Shabbat 5a'])]
            for read, expected in (('Shabbat 4b', ['Shabbat 4b', 'Shabbat 4b', 'Shabbat 5a']), (False, [])):
                with self.subTest(lines=lines, read=read), mock.patch.object(
                        lb, 'other_work_ref', side_effect=lambda rr, ref, content, start, end, *_a, **_k: (
                            read and ref_factory(read)) if content[start:end].startswith('שבת') else None):
                    for size in (1, 100):
                        self.assertEqual([target for _, _, target in self.book(lines, ner, batch_lines=size)], expected)

    def test_an_address_that_gives_no_place_hides_the_older_one(self):
        """After a siman the text alone gave, the resolver's "שם" in the tractate before it is too old."""
        place = lb._PrintedPlace(0, ref_factory('Shabbat 31a'), False, 0, None)
        text = 'וכתב (או"ח סי\' ב) דבר ועוד (שם ח.) דבר'
        code = NS(index=NS(title='Shulchan Arukh, Orach Chayim', categories=['Halakhah'], base_text_titles=[]),
                  sections=[2], toSections=[2], normal=lambda: 'Shulchan Arukh, Orach Chayim 2')
        at = text.index('שם ח.')
        for seen, changed in ((False, [None]), (True, [])):
            marks = [lb._PrintedMark(6, 17, code, False, seen, False),
                     lb._PrintedMark(at, at + 5, ref_factory('Shabbat 8a'), False, True, True)]
            found = lb.printed_ibid_citations(text, marks, place, ref_factory, line_index=1)[0]
            self.assertEqual([ref for _, ref in found], changed)


    def test_a_note_goes_on_from_the_halakhot_of_the_note_before_it(self):
        """"<note>(טו) רמב"ם פכ"ד מה' שבת הי"ג</note> ... <note>(טז) שם פכ"א הי"ב</note>"."""
        def halakhah(work, chapter, unit):
            return NS(index=NS(title=f'Mishneh Torah, {work}', categories=['Halakhah'], base_text_titles=[]), sections=[chapter, unit],
                      toSections=[chapter, unit], normal=lambda: f'Mishneh Torah, {work} {chapter}:{unit}')
        first, ibid = 'רמב"ם פכ"ד מה\' שבת הי"ג', 'שם פכ"א הי"ב'
        for between, work, kept in (('', 'Sabbath', True), ('', 'Eruvin', False), ('<i class="footnote">כדאיתא (סוטה ז ע"א)</i>', 'Sabbath', False)):
            text = f'אמרו דבר<i class="footnote">{first}</i> ועוד{between}<i class="footnote">{ibid}</i> ועוד'
            marks = []
            for printed, ref, again in ((first, halakhah('Sabbath', 24, 13), False), ('סוטה ז ע"א', ref_factory('Sotah 7a'), False),
                                        (ibid, halakhah(work, 21, 12), True)):
                if printed in text:
                    marks.append(lb._PrintedMark(text.index(printed), text.index(printed) + len(printed), ref, False, True, again))
            with self.subTest(between=between, work=work):
                before = lb._PrintedPlace(0, ref_factory('Shabbat 31a'), True, 0, None)  # one the resolver has not seen
                changed = lb.printed_ibid_citations(text, marks, before, ref_factory, line_index=0)[0]
                self.assertEqual([(text[mark.start:mark.end], ref) for mark, ref in changed], [] if kept else [(ibid, None)])

        """Links the resolver made from an older place."""
        place = lb._PrintedPlace(0, ref_factory('Shabbat 31a'), False, 0, None)
        unread = place._replace(beyond=('Sotah', 'Mishnah Sotah'))  # "(סוטה פ"ב)" was not linked
        for ibid, at, stale, changed in (
                ("(שם משנה ה')", place, 'Shabbat 3a', True), ("(שם פ\"ב משנה ה')", unread, 'Sotah 3a', True),
                ('(שם דף כה)', place, 'Isaiah 17', True), ('(שם יז ע"א)', place, 'Isaiah 17', True),
                ('(שם)', unread, 'Sotah 8a', True), ('(שם ח.)', unread, 'Sotah 8a', False),
                ('(שם מו:יא)', place, 'Shabbat 46a', True), ('(שם כו: ובפירש"י)', place, 'Shabbat 26b', False),
                # 71 and 72 look like a side.
                ('(שם פסוק ע"א)', place, 'Psalms 119:71', False), ('(שם מזמור ע"ב)', place, 'Psalms 72', False),
                ('(שם ע"ח, ע"א)', place, 'Psalms 78:71', False)):
            with self.subTest(ibid=ibid, stale=stale):
                text = f'ועוד {ibid} דבר'
                mark = lb._PrintedMark(6, 5 + text[5:].index(')'), ref_factory(stale), False, True, True)
                found = lb.printed_ibid_citations(text, [mark], at, ref_factory, line_index=1)[0]
                self.assertEqual(bool(found), changed)


    def walked(self, text, *marks):
        """What becomes of the resolver's links ``(printed, target, "שם")`` after Shabbat 31a: their new targets."""
        made, at = [], 0
        for printed, target, ibid in marks:
            at = text.index(printed, at)
            made.append(lb._PrintedMark(at, at + len(printed), ref_factory(target), False, True, ibid))
            at += 1
        place = lb._PrintedPlace(0, ref_factory('Shabbat 31a'), False, 0, None)
        changed, added, _ = lb.printed_ibid_citations(text, made, place, ref_factory, line_index=0)
        self.assertEqual(len({id(mark) for mark, _ in changed}), len(changed))
        return [(text[mark.start:mark.end], ref and ref.normal()) for mark, ref in changed], [ref.normal() for *_, ref in added]

    def test_a_lone_ibid_does_not_go_back_over_an_unplaced_address(self):
        for between, kept in (
                ('(שם פרק תשעים)', False), ('(כ"ב ע"ב)', False), ('עיין סוטה דף ט ע"א', False), ('עיין סוטה ט, ע"א', False),
                ('עיין שבת דף ט ע"א', False), ('עיין שבת דף ל"א ע"ב', True), ('(בתמיה)', True), ('ועוד אמרו', True),
                ('(פירש רש"י והדרך, כמו וחדדך)', True), ('(פירש רש"י פרק ב)', False), ('(רש"י והדרך)', False),
                ('ומסכת סוטה', True), ('עיין סוטה ט.', False), ('עיין שבת ל"א.', True), ('ואסור בשבת לא.', True)):
            with self.subTest(between=between), mock.patch.object(lb, '_tractate_names', lambda: {'סוטה': 'Sotah', 'שבת': 'Shabbat'}):
                self.assertEqual(self.walked(f'ועוד {between} דבר ועוד (שם) דבר', ('(שם)', 'Shabbat 31a', True))[0],
                                 [] if kept else [('(שם)', None)])

    def test_an_ibid_after_a_chapter_alone_stays_beside_the_leaf_cited(self):
        """"[יומא פ"ה:] ... (סוטה פ"ב) ... [שם פ"ו רע"א]": after an address without a place, the leaf cited in the line or the next."""
        for page, target, kept in (('ל"ב ע"א', 'Shabbat 32a', True), ('ל"א ע"ב', 'Shabbat 31b', True), ('מ\' ע"א', 'Shabbat 40a', False)):
            with self.subTest(page=page):
                ibid = f'שם {page}'
                self.assertEqual(self.walked(f'ועוד (סוטה פ"ב) דבר ועוד [{ibid}] דבר', (ibid, target, True))[0],
                                 [] if kept else [(ibid, None)])

    def test_the_text_goes_on_from_its_note_only_on_a_page_cited(self):
        note = '<i class="footnote">כדאיתא (שבת לא ע"א) דבר</i>'
        for page, target, kept in (('לא ע"ב', 'Shabbat 31b', True), ('לג ע"א', 'Shabbat 33a', False)):
            with self.subTest(page=page):
                text = f'אמרו (סוטה ז ע"א) דבר{note} ועוד (שם {page}) דבר'
                changed = self.walked(text, ('סוטה ז ע"א', 'Sotah 7a', False), ('שבת לא ע"א', 'Shabbat 31a', False),
                                      (f'שם {page}', target, True))[0]
                self.assertEqual(changed, [] if kept else [(f'שם {page}', 'Sotah 33a')])

    def test_the_words_of_the_place_before_the_note(self):
        """"(ישעיה לח, ט) ... <note>ראה סנהדרין (קח, ב)</note> ... שנאמר (שם מא, ב) מי העיר ממזרח" is Isaiah 41:2."""
        text = 'דבר<i class="footnote">ראה (סוטה ז ע"א) דבר</i> שנאמר (שם לב ע"א) דבר'
        for proven, expected in (((), []), (('Shabbat 32a',), [('שם לב ע"א', 'Shabbat 32a')]),
                                 (('Shabbat 32a', 'Sotah 32a'), []), (('Sotah 32a',), [])):
            with self.subTest(proven=proven), mock.patch.object(lb, '_pi_proved', lambda _, ref, *__: ref.normal() in proven):
                self.assertEqual(self.walked(text, ('סוטה ז ע"א', 'Sotah 7a', False), ('שם לב ע"א', 'Sotah 32a', True))[0], expected)

    def test_the_gemara_after_a_writer_on_its_page(self):
        """"תוספות בסוטה (דף ז ע"א) ... כמבואר בגמרא סוטה שם" names the Gemara's page, not what Tosafot say on it."""
        def tosafot(page):
            ref = ref_factory(page)
            ref.index = NS(title=f'Tosafot on {ref.index.title}', categories=['Talmud', 'Bavli', 'Rishonim on Talmud'],
                           dependence='Commentary', base_text_titles=[ref.index.title])
            ref.value = f'Tosafot on {page}'
            return ref
        context, line = lb.IbidContext(), 'ועוד כמבואר בגמרא סוטה שם דבר'
        context.misread_place = ref_factory('Sotah 7a'), tosafot('Sotah 7a')
        ner = [(0, 'בגמרא סוטה שם', [('NAMED', 'סוטה'), ('IBID', 'שם')], ['Sotah 7a'])]
        with mock.patch.object(lb, '_is_bavli_tractate_title', lambda *_: True):
            records, _ = lb.process_batch(self.linker([line], ner), BOOK, self.rows([line]), print,
                                          context_ref_factory=ref_factory, ibid_context=context)
        self.assertEqual([record.target_ref for record in records], ['Sotah 7a'])

    def test_the_words_beside_an_ibid_before_the_last_one_cited(self):
        lines = ['אמרו (סוטה ז ע"א) וכן (שבת לא ע"א) דבר ועוד אמרו (שם) בזה']
        ner = [(0, 'סוטה ז ע"א', [('NAMED', 'סוטה'), ('NUMBERED', 'ז'), ('NUMBERED', 'ע"א')], ['Sotah 7a']), self.NAMED,
               (0, 'שם', [('IBID', 'שם')], ['Sotah 7a', 'Ketubot 9a'])]
        for proven, expected in ((None, 'Shabbat 31a'), ('Sotah 7a', 'Sotah 7a')):
            with self.subTest(proven=proven), mock.patch.object(
                    lb, 'quoted_daf_candidate', lambda *_: proven and ref_factory(proven)), mock.patch.object(
                    lb, 'last_cited_ibid_ref', lambda *_: ref_factory('Shabbat 31a')), mock.patch.object(
                    lb, 'printed_ibid_citations', lambda *_, **_k: ([], [], None)), mock.patch.object(
                    lb, 'quoted_at_target', lambda ref, *_: ref.normal() == proven):
                self.assertIn((0, 'שם', expected), self.book(lines, ner))

    def test_the_quotation_is_asked_before_the_books_own_tractate(self):
        """"(ברכות י"ג:) ... ומשמע מדקאמר (כ"ט:) לולב שיש בו ג"ט כדי לנענע בו", in a book on Menachot: the words are Sukkah's."""
        ner = [(0, 'כט ע"ב', [('NUMBERED', 'כט'), ('NUMBERED', 'ע"ב')], ['Sotah 29b'])]
        for quoted, expected in ((None, 'Shabbat 29b'), ('Ketubot 29b', 'Ketubot 29b')):
            with self.subTest(quoted=quoted), mock.patch.object(lb, 'other_work_ref', lambda *_, **_k: ref_factory('Shabbat 29b')), \
                    mock.patch.object(lb, 'quoted_at_target', lambda *_: False), \
                    mock.patch.object(lb, 'quote_sibling_ref', lambda *_: quoted and ref_factory(quoted)):
                self.assertEqual(self.targets('ומשמע מדקאמר (כט ע"ב) לולב שיש בו', ner=ner), [expected])

    def test_what_follows_the_ibid_in_its_bracket_does_not_save_it(self):
        for ibid in ('(שם; סוטה ח.)', '(שם ברש"י)', '(שם)'):
            for between, kept in (('(כ"ב ע"ב)', False), ('ועוד', True)):
                with self.subTest(ibid=ibid, between=between):
                    marks = [('שם', 'Shabbat 31a', True)] + [('סוטה ח.', 'Sotah 8a', False)] * ('סוטה' in ibid)
                    self.assertEqual(self.walked(f'ועוד {between} דבר ועוד {ibid} דבר', *marks)[0], [] if kept else [('שם', None)])

    def test_a_page_in_running_words_on_the_line_before(self):
        ibid = [(2, 'שם', [('IBID', 'שם')], ['Shabbat 31a'])]
        with mock.patch.object(lb, '_tractate_names', lambda: {'סוטה': 'Sotah', 'שבת': 'Shabbat'}):
            for line, kept in (('עיין סוטה דף ט ע"א ועוד', False), ('(דבר) ועיין סוטה ט. ועוד', False), ('עיין שבת דף ל"א ע"א', True),
                               ('סתם שורה', True)):
                with self.subTest(line=line):
                    found = self.targets('אמרו (שבת לא ע"א) דבר', line, 'ועוד דבר (שם) דבר', ner=[self.NAMED, *ibid])
                    # "<tractate> דף <page>" is now a link of its own (#49); the "שם" behaves as before
                    own = [] if 'דף' not in line else ['Shabbat 31a'] if 'שבת' in line else ['Sotah 9a']
                    self.assertEqual(sorted(found), sorted(['Shabbat 31a'] * (1 + kept) + own))

    def test_an_ibid_before_a_linked_item_after_a_comma(self):
        for text, expected in (('ועוד (שם ט., סוטה ח.) דבר', ['Shabbat 9a']), ('ועוד (שם ט.; סוטה ח.) דבר', ['Shabbat 9a']),
                               ('ועוד (שם, סוטה ח.) דבר', [])):  # there, in Sotah
            with self.subTest(text=text):
                self.assertEqual(self.walked(text, ('סוטה ח.', 'Sotah 8a', False)), ([], expected))

    def test_the_tractate_discussed_past_one_cited_on_the_way(self):
        """Only the words quoted bring "שם" back over the tractate cited last, and never "(שם ע"ב)" from its own page."""
        text = 'אמרו (שבת לא ע"א) דבר ועיין (סוטה ז.) דבר, ועוד ({}) דבר'
        for ibid, quoted, expected in (('שם לג.', {}, 'Sotah 33a'), ('שם לג.', {'Shabbat 33a': 2}, 'Shabbat 33a'),
                                       ('שם לג.', {'Shabbat 33a': 2, 'Sotah 33a': 2}, 'Sotah 33a'),
                                       ('שם ע"ב', {'Shabbat 31b': 2}, 'Sotah 7b'), ('שם ז:', {'Shabbat 7b': 2}, 'Sotah 7b')):
            self.quoted = quoted
            with self.subTest(ibid=ibid, quoted=quoted):
                self.assertEqual(self.targets(text.format(ibid)), ['Shabbat 31a', 'Sotah 7a', expected])

    def test_a_lone_ibid_goes_on_from_a_siman_the_resolver_read(self):
        """The unplaced address before the siman does not matter after it."""
        siman = NS(index=NS(title='Shulchan Arukh, Orach Chayim', categories=['Halakhah'], base_text_titles=[]),
                   sections=[25], toSections=[25], normal=lambda: 'Shulchan Arukh, Orach Chayim 25')
        text = 'ועוד (כ"ב ע"ב) דבר ועוד (סי\' כה) דבר ודעת השואל (שם) דבר'
        marks = [lb._PrintedMark(text.index(printed), text.index(printed) + len(printed), siman, False, True, ibid)
                 for printed, ibid in (("(סי' כה)", False), ('(שם)', True))]
        place = lb._PrintedPlace(0, ref_factory('Shabbat 31a'), False, 0, None)
        self.assertEqual(lb.printed_ibid_citations(text, marks, place, ref_factory, line_index=0)[0], [])

    def test_nothing_goes_on_from_a_dropped_link(self):
        self.assertEqual(self.walked('ועוד (שם מו:יא) דבר ועוד (שם) דבר ועוד (שם ע"ב) דבר', ('שם מו:יא', 'Shabbat 46a', True),
                                     ('שם', 'Shabbat 46a', True), ('שם ע"ב', 'Shabbat 46b', True)),
                         ([('שם מו:יא', None), ('שם', None), ('שם ע"ב', None)], []))

    def test_an_anchor_over_two_brackets_is_dropped_once(self):
        self.assertEqual(self.walked('ועוד (שם מז:יא) פ"ה (מי"א) דבר ועוד (שם ע"ב) דבר', ('שם מז:יא) פ"ה (מי"א', 'Shabbat 47a', True)),
                         ([('שם מז:יא) פ"ה (מי"א', None)], []))


class RelativePageTest(Fixture):
    """"לעיל", "לקמן" before a page, at Shabbat 61a of a book on Shabbat."""

    def cites(self, text, position='Shabbat 61a', **more):
        return [(text[s:e], ref.normal(), side) for s, e, ref, side in lb.relative_page_citations(
            text, (), PageRef, position and PageRef(position), source_title='חידושים על שבת', **more)]

    def test_forms(self):
        for text, expected in (
                ('כדאמרינן לעיל (דף ל"א ע"א) דבר', ('דף ל"א ע"א', 'Shabbat 31a', 'above')),
                ('וכדלקמן [דף צ:]', ('דף צ:', 'Shabbat 90b', 'below')), ('דלקמן (<b>צ</b> ב)', ('צ</b> ב', 'Shabbat 90b', 'below')),
                ("ולהלן (צ״ג ב')", ("צ״ג ב'", 'Shabbat 93b', 'below')), ('מלקמן, (דף  צ)', ('דף  צ', 'Shabbat 90', 'below')),
                ('כדאמר לקמן (צ)', ('צ', 'Shabbat 90', 'below'))):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [expected])

    def test_abstentions(self):
        for text in ('כדאמרינן לעיל (דף צ:)', 'כדאמרינן לקמן (דף ל:)', 'לקמן (דף ס"א)',  # the wrong side, or its own page
                     'לקמן (דף ק"צ.)', "לקמן (סי' צ)", 'לקמן (צ: דבר)', 'לקמן (ע"ב)', 'לקמן (ס"ק צ)', 'לקמן צ:',
                     'במה שכתבתי לקמן (דף צ:)', 'כמו שכתב לקמן (דף צ:)', 'בסוטה לקמן (דף צ:)', 'בסוטה איתא דבר לקמן (דף צ:)',
                     'הביא הרמב"ם מה שאמרו לקמן (דף צ:)', 'ספר אחר מה שאמרו לקמן (דף צ:)', 'בפירקין דלקמן (דף צ:)',
                     'דברי הירושלמי לקמן (דף צ:)', 'דבר (דף צ:)'):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [])
        # What the Gemara says there is its own page, whoever brings it.
        self.assertEqual(self.cites('ספר אחר דבר לקמן (דף צ:) דבר'), [])
        for said in ("ספר אחר דא\"כ מאי פריך הגמ' לקמן", 'ספר אחר מהא דקאמר לקמן', 'ספר אחר למאי דס"ד דהמקשן לקמן', 'ספר אחר בסוגיא לקמן'):
            with self.subTest(said=said):
                self.assertEqual(self.cites(f'{said} (דף צ:) דבר'), [('דף צ:', 'Shabbat 90b', 'below')])
                self.assertEqual(self.cites(f'בסוטה {said} (דף צ:) דבר'), [])  # of that tractate
        self.assertEqual(self.cites("מאי פריך הגמ' ומה שכתב לקמן (דף צ:)"), [])
        # otzaria#6778: the Talmud's own voice right before the word says it as well, whoever is named earlier.
        for voice in ('כדאמרינן', 'וכדאמרינן', 'דאמרינן', "כדאמרי'", 'מדאמרינן', 'אמרינן', 'דאמר', 'דתנן', 'תנן', 'דתניא', 'כדאיתא',
                      'איתא', "במתני'", 'המשנה', 'דקתני', 'כדפריך', 'כדמשני', 'דמיבעיא לן', 'דקי"ל', "מדקאמרי'", 'וכדדרשינן'):
            with self.subTest(voice=voice):
                self.assertEqual(self.cites(f'והקשה הרשב"א בזה מאי נפקא מינה {voice} לקמן (דף צ:) דבר'), [('דף צ:', 'Shabbat 90b', 'below')])
                self.assertEqual(self.cites(f'בסוטה הקשה הרשב"א בזה מאי נפקא מינה {voice} לקמן (דף צ:) דבר'), [])
        said = 'והקשה הרשב"א בזה מאי נפקא מינה דהא'
        for after, kept in (('יליף בברייתא', 1), ('דרשינן מקרא', 1), ('בעי רב פלוני', 1), ('ופריך', 1), ('כתב דבר', 0), ('מפרש דבר', 0),
                            ('דבר', 0), ('בעיקר הדבר', 0)):
            with self.subTest(after=after):
                self.assertEqual(len(self.cites(f'{said} לקמן (דף צ:) {after}')), kept)
                self.assertEqual(self.cites(f'בסוטה {said} לקמן (דף צ:) {after}'), [])
        for writers in ('כדאמרן', 'שאמרו', 'דכתב', 'כדפרישית', 'דפירש', 'הרשב"א דאמר', "התוס' דאמרינן", 'שהעליתי', 'סובר'):
            with self.subTest(writers=writers):
                self.assertEqual(self.cites(f'והקשה הרשב"א בזה מאי נפקא מינה {writers} לקמן (דף צ:) דבר'), [])
        self.assertEqual(self.cites('כדאמרינן לקמן (דף צ:)', None), [])
        self.assertEqual(self.cites('כדאמרינן לקמן (דף צ:)', rejected=[(9, 22)]), [])
        self.quoted = {'Shabbat 90b': 2}
        self.assertEqual(len(self.cites('בסוטה איתא דבר לקמן (דף צ:)')), 1)


class StateTest(Fixture):
    BOOKS = (
        ['אמרו (שבת לא ע"א).', 'סתם', 'ועוד (שם לג ע"ב)', 'ועוד (שם)', '(סוטה ז.) וכן (שם ח.)', 'ועוד (שם ט:)'],
        ['אמרו (שבת לא ע"א) דבר, וכתב הרמב"ם', 'סתם', 'ועוד (שם לג ע"ב)', 'ועוד'],
        ['אמרו (שבת לא ע"א, לג ע"ב).', 'ועוד (שם)', 'ועוד (שם לד.)', 'ועוד (שם)'],
        ['אמרו (שבת לא ע"א).', '<h2>פרק</h2>', 'ועוד (שם לג ע"ב)'],
        ['כדכתיב (ישעיה יז, ה) והיה כאסף', 'וכתיב (שם פסוק ו) ונשאר', 'וכתיב (שם שם ז) ביום'],
        ['אמרו (סוטה ז.) דבר', 'ובמסכת ברכות ז אמרו', 'סתם', 'ועוד (שם ח.) דבר', 'ועוד (שבת לא ע"א) ועוד (שם לב.)'],
    )

    def test_every_batch_cut_gives_the_same_links(self):
        for lines in self.BOOKS:
            whole = self.book(lines)
            self.assertTrue(whole)
            for size in range(1, len(lines)):
                self.assertEqual(self.book(lines, batch_lines=size), whole, (lines, size))

    def test_a_checkpoint_resumes_the_same_links(self):
        for lines in self.BOOKS:
            rows, linker, headings = self.rows(lines), self.linker(lines), lb.heading_line_indices(self.rows(lines))
            for cut in range(1, len(lines)):
                if any(lb.is_heading_line(lines[at]) for at in (cut - 1, cut)):
                    continue
                parts = [[row for row in part if not lb.is_heading_line(row[1])] for part in (rows[:cut], rows[cut:])]
                first = lb.IbidContext()
                head = lb.process_batch(linker, BOOK, parts[0], print, context_ref_factory=ref_factory,
                                        ibid_context=first, heading_lines=headings)[0]
                state = json.loads(json.dumps(first.state(BOOK, 0, parts[0], 'd' * 64)))
                resumed = lb.IbidContext()
                resumed.restore_state(state, ref_factory, BOOK, 0, parts[0], 'd' * 64)
                self.assertEqual(resumed.printed_place is None, first.printed_place is None)
                tail = lb.process_batch(linker, BOOK, parts[1], print, context_ref_factory=ref_factory,
                                        ibid_context=resumed, heading_lines=headings)[0]
                self.assertEqual([(r.line_index, lines[r.line_index][r.start:r.end], r.target_ref) for r in head + tail],
                                 self.book(lines), (lines, cut))

    def test_a_malformed_place_is_refused(self):
        rows = [(0, 'שורה', None)]
        context = lb.IbidContext()
        context.printed_place = lb._PrintedPlace(0, ref_factory('Shabbat 31a'), True, 1, 'רש"י')
        good = context.state(BOOK, 0, rows, 'd' * 64)
        restored = lb.IbidContext()
        restored.restore_state(good, ref_factory, BOOK, 0, rows, 'd' * 64)
        self.assertEqual(restored.printed_place._replace(ref=None), context.printed_place._replace(ref=None))
        self.assertEqual(restored.printed_place.ref.normal(), 'Shabbat 31a')
        for bad in ({}, 'Shabbat 31a', {**good['printed_place'], 'doubt': 4}, {**good['printed_place'], 'unseen': 1},
                    {**good['printed_place'], 'line': -1}, {**good['printed_place'], 'label': 5}, {**good['printed_place'], 'beyond': [1]},
                    {**good['printed_place'], 'unplaced': 0}):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                lb.IbidContext().restore_state({**good, 'printed_place': bad}, ref_factory, BOOK, 0, rows, 'd' * 64)
        context.misread_place = ref_factory('Shabbat 72a'), None
        good = json.loads(json.dumps(context.state(BOOK, 0, rows, 'd' * 64)))
        restored.restore_state(good, ref_factory, BOOK, 0, rows, 'd' * 64)
        self.assertEqual((restored.misread_place[0].normal(), restored.misread_place[1]), ('Shabbat 72a', None))
        for bad in ('Shabbat 72a', [], [None, 'Shabbat 4b'], ['Shabbat 72a', 4]):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                lb.IbidContext().restore_state({**good, 'misread_place': bad}, ref_factory, BOOK, 0, rows, 'd' * 64)
        for closing in (None, (None,), ('Shabbat 31a',)):
            context.closing_source = closing
            good = json.loads(json.dumps(context.state(BOOK, 0, rows, 'd' * 64)))
            restored.restore_state(good, ref_factory, BOOK, 0, rows, 'd' * 64)
            self.assertEqual(restored.closing_source, closing)
        for bad in ('Shabbat 31a', [], [1], ['Shabbat 31a', None]):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                lb.IbidContext().restore_state({**good, 'closing_source': bad}, ref_factory, BOOK, 0, rows, 'd' * 64)
        for bad in (-1, '3', True):
            with self.subTest(linked_line=bad), self.assertRaises(RuntimeError):
                lb.IbidContext().restore_state({**good, 'linked_line': bad}, ref_factory, BOOK, 0, rows, 'd' * 64)
        for name in ('printed_place', 'misread_place', 'closing_source', 'linked_line'):
            missing = dict(good)
            del missing[name]
            with self.assertRaises(RuntimeError):
                lb.IbidContext().restore_state(missing, ref_factory, BOOK, 0, rows, 'd' * 64)

    def closers(self, lines):
        return [(text, target) for _, text, target in self.book(lines) if text.startswith('שם')]

    def test_the_source_that_closes_a_passage(self):
        """"... .(שם)" at the end of a passage is the source that closed the one before, not an address cited in it."""
        note = '<i class="footnote">כדאיתא (סוטה ט.) דבר.</i>'
        for said, lines, expected in (
                ('the source', ['דבר.(שבת לא.)', 'דבר (סוטה ז.) דבר.(שם)'], [('שם', 'Shabbat 31a')]),
                ('after a note', ['דבר.(שבת לא.)', f'דבר {note}.<br>(שם)'], [('שם', 'Shabbat 31a')]),
                ('twice, over a heading', ['דבר. (שבת לא.)', 'דבר.(שם)', '<h3>פסוק ב</h3>', 'דבר (סוטה ז.) דבר.(שם)'],
                 [('שם', 'Shabbat 31a'), ('שם', 'Shabbat 31a')]),
                ('the same page', ['דבר.(שבת לא.)', 'דבר (סוטה ז.) דבר.(שם שם)'], [('שם שם', 'Shabbat 31a')]),
                ('its other side', ['דבר.(שבת לא.)', 'דבר (סוטה ז.) דבר.(שם שם ב׳)', 'דבר.(שם)'], [('שם שם ב׳', 'Shabbat 31b'), ('שם', 'Shabbat 31b')]),
                ('its tractate', ['דבר.(שבת לא.)', 'דבר (סוטה ז.) דבר.(שם ל"ב ב\')', 'דבר.(שם)'],
                 [('שם ל"ב ב\'', 'Shabbat 32b'), ('שם', 'Shabbat 32b')]),
                ('one without a link', ['דבר.(שבת לא.)', 'דבר.(מ"ר)', 'דבר (סוטה ז.) דבר.(שם)', 'דבר.(שם שם)'], []),
                ('none before it', ['דבר (סוטה ז.) דבר.(שם)'], [('שם', 'Sotah 7a')]),
                ('maybe no page', ['דבר.(שבת לא.)', "דבר.(שם ד' ב')"], self.closers(["דבר.(שבת לא.)", "דבר. (שם ד' ב')"])),
                ('over lines between', ['דבר.(שבת לא.)', 'דבר (סוטה ז.) דבר', 'דבר.(שם)'], [('שם', 'Shabbat 31a')]),
                ('after a space', ['דבר.(שבת לא.)', 'דבר (סוטה ז.) דבר', 'דבר. (שם)'], [])):
            with self.subTest(said):
                self.assertEqual(self.closers(lines), expected)
                for size in (1, 2):
                    self.assertEqual(self.book(lines, batch_lines=size), self.book(lines))

        # The address that a source without a link does not give way to.
        self.assertEqual(self.closers(['דבר.(מ"ר)', 'דבר (סוטה ז.) דבר.(שם)']), [])

    def test_the_midrash_is_no_other_book(self):
        for words, target, denied in (
                ('מ"ר', 'Torah Temimah on Esther 1:7:4', True), ('מד״ר', 'Tosafot on Avodah Zarah 22b:11:1', True),
                ('מ"ר', 'Esther Rabbah 1', False), ('ע"ז כב:', 'Tosafot on Avodah Zarah 22b:11:1', False)):
            with self.subTest(words=words, target=target):
                self.assertEqual(lb.midrash_misread(words, target), denied)
        with mock.patch.object(lb, 'midrash_misread', lambda words, target: words == 'שבת לא.'):
            self.assertEqual(self.closers(['דבר (סוטה ז.) דבר.(שבת לא.)', 'דבר.(שם)']), [])
            self.assertEqual(self.targets('דבר (סוטה ז.) דבר.(שבת לא.)'), ['Sotah 7a'])

    def test_a_line_the_gate_lets_pass_changes_nothing(self):
        """A line without a bracket or a citation moves the place only by naming another work, and then
        line_baseline.moves_ibid_context sends the whole book."""
        import line_baseline
        lines = ['אמרו (סוטה ז.) דבר', 'ועוד (שם ח.) דבר']
        for between, moves in (('סתם שורה', False), ('ועוד יש לומר בזה דבר אחר', False), ('כתב הרמב"ם בהלכות דעות', True),
                               ('ובמסכת ברכות ז אמרו', True), ("וכן <b>ברש''י</b> דבר", True)):
            with self.subTest(between=between):
                self.assertEqual(line_baseline.moves_ibid_context(between), moves)
                self.assertEqual(self.targets(lines[0], between, lines[1]), ['Sotah 7a'] if moves else ['Sotah 7a', 'Sotah 8a'])
                # The same words say the same on the line of the "שם" itself.
                self.assertEqual(self.targets(lines[0], f'{between} {lines[1]}'), self.targets(lines[0], between, lines[1]))
        self.quoted = {'Sotah 8a': 2}
        self.assertEqual(self.targets(lines[0], 'ובמסכת ברכות ז אמרו', lines[1]), ['Sotah 7a', 'Sotah 8a'])


if __name__ == '__main__':
    unittest.main()
