"""v36 reports: chapter locators, cut-off amud marks and absolute daf lists."""
import re
import sys
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, Raw, NS


class Ref:
    BASES = {
        'Tosafot on Shevuot': ['Shevuot'],
        'Rashi on Shevuot': ['Shevuot'],
        'Tosafot on Zevachim': ['Zevachim'],
        'Rashba on Shabbat': ['Shabbat'],
        'Ran on Shevuot': ['Rif Shevuot'],
        'Rif Shevuot': [],
    }

    def __init__(self, text):
        title, daf, amud, segment = re.fullmatch(
            r'(.+?)(?: (\d+)([ab])?(?::([\d:]+))?)?', text).groups()
        if title not in {'Shevuot', 'Sukkah', 'Shabbat', 'Gittin', 'Zevachim', *self.BASES}:
            raise ValueError(text)
        base = self.BASES.get(title, [])
        self.index = NS(title=title, base_text_titles=base,
                        dependence='Commentary' if base else None,
                        categories=['Talmud', 'Bavli'] + (['Rishonim on Talmud'] if base else [])
                        + ['Seder Moed'], get_title=lambda _: title)
        self.sections = [] if daf is None else [2 * int(daf) - (amud != 'b')]
        if segment:
            self.sections += [int(n) for n in segment.split(':')]
        self.toSections = self.sections[:]
        if daf and amud is None:
            self.toSections[0] = 2 * int(daf)
        self.value = text

    def normal(self):
        return self.value

    def is_talmud(self):
        return bool(self.sections)

    def is_empty(self):
        return not self.sections or self.sections[0] > 300

    def is_range(self):
        return False

    def order_id(self):
        return tuple(self.sections)


class Chapter:
    def __init__(self, title, first, last):
        self.title, self.first, self.last = title, first, last

    def overlaps(self, ref):
        return ref.index.title == self.title and self.first <= ref.sections[0] <= self.last


BOOKS = (
    ('Shevuot', ('שבועות',), (
        (Chapter('Shevuot', 3, 27), {'פרק קמא', 'פ"ק'}),
        (Chapter('Shevuot', 27, 38), {'פ"ב', 'ספ"ב'}),
        (Chapter('Shevuot', 38, 58), {'פ"ג'}),
        (Chapter('Shevuot', 59, 70), {'פרק שבועת העדות', 'שבועת העדות'}),
    )),
    ('Sukkah', ('סוכה',), ((Chapter('Sukkah', 3, 40), {'פרק קמא', 'פ"ק'}),)),
    ('Shabbat', ('שבת',), ((Chapter('Shabbat', 3, 40), {'פרק קמא', 'פ"ק'}),)),
    ('Gittin', ('גיטין',), ((Chapter('Gittin', 3, 40), {'פרק קמא', 'פ"ק'}),)),
)


class ChapterDafRecoveryTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        lb._chapter_alias_works.cache_clear()
        self.addCleanup(lb._chapter_alias_works.cache_clear)
        self.addCleanup(mock.patch.stopall)
        module = types.ModuleType('sefaria.model.linker.ref_part')
        module.RawRef = Raw
        module.LEAF_TRIE_ENTRY = 'leaf'
        mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': module}).start()
        # Only the NER citations are under test: the text pass over "בגיטין (דף עד.)" would add
        # its own (correct) link, or not, depending on which test filled its caches first.
        mock.patch.object(lb, 'paren_daf_citations', return_value=[]).start()
        mock.patch.object(lb, '_bavli_chapter_books', return_value=BOOKS).start()
        mock.patch.object(lb, '_book_chapters', side_effect=lambda title: next(
            (chapters for book, _, chapters in BOOKS if title == book), ())).start()
        def continuation(phrase, **_):
            if phrase == 'בגיטין':
                return {'leaf': [NS(ref=lambda: Ref('Gittin'))]}, None
            if phrase == 'תורה':
                return {}, None  # incomplete ordinary-word title prefix
            return None, None
        self.linker = NS(_ref_resolver=NS(get_ref_part_title_trie=lambda: NS(
            get_continuations=continuation)))

    def records(self, text, anchor, parts, refs=(), source='Tosafot on Shevuot 3a:1:1',
                book_source='Sefaria', context_type=None):
        rr = citation(text, anchor, parts, [Ref(r) for r in refs], failed=not refs)
        rr.context_type = None if context_type is None else NS(name=context_type)
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[rr])]
        return lb.process_batch(self.linker, lb.BookKey(book_source, source), [(7, text, source)],
                                self.fail, context_ref_factory=Ref)[0]

    def test_a_chapter_and_failed_relative_address_use_the_new_governing_clause(self):
        for before, anchor, target, source in (
            ('דקאמר ידיעה בתחלה ויש בה ידיעה בסוף בר קרבן הוא ואמר נמי ',
             'בספ"ב (לקמן דף יט:', 'Shevuot 19b', 'Tosafot on Shevuot 3a:1:1'),
            ('דהא גמרינן מע"ז דכל שחייבים על זדונו כרת חייבים על שגגתו חטאת והא דאמר ',
             'בפ"ק (לעיל דף ב.', 'Shevuot 2a', 'Tosafot on Shevuot 19a:1:1'),
        ):
            parts = [('NUMBERED', anchor.split(' ')[0]),
                     ('RELATIVE', 'לעיל' if 'לעיל' in anchor else 'לקמן'),
                     ('NUMBERED', anchor[anchor.index('דף'):])]
            rows = self.records(before + anchor + ') אמרו', anchor, parts,
                                refs=['Tosafot on Shevuot 2a'] if 'לעיל' in anchor else (), source=source)
            self.assertEqual([r.target_ref for r in rows], [target])

    def test_cut_off_amud_is_recovered_before_relative_resolution_with_utf16_offsets(self):
        for gap in ('', ' ', '</small> '):
            anchor = 'בפ"ב (לקמן דף יד'
            text = '😀 וכן משמע ' + anchor + gap + ': ושם) אמרו'
            rows = self.records(text, anchor, [
                ('NUMBERED', 'בפ"ב'), ('RELATIVE', 'לקמן'), ('NUMBERED', 'דף יד')])
            self.assertEqual([r.target_ref for r in rows], ['Shevuot 14b'])
            row = rows[0]
            self.assertEqual(text.encode('utf-16-le')[2 * row.start:2 * row.end].decode('utf-16-le'),
                             anchor + gap + ':')
            self.assertEqual(row.source_hash, lb.content_hash(text))
            self.assertEqual(row.relative_direction, 'below')

    def test_chapter_outside_the_ner_entity_still_validates_the_cut_off_address(self):
        text = 'כדאמר בפ"ג (לקמן דף כא: ושם) דקאי בלהבא'
        rows = self.records(text, 'לקמן דף כא', [('RELATIVE', 'לקמן'), ('NUMBERED', 'דף כא')],
                            refs=['Shevuot 21a', 'Tosafot on Shevuot 21b'])
        self.assertEqual([(r.target_ref, text[r.start:r.end]) for r in rows],
                         [('Shevuot 21b', 'לקמן דף כא:')])

    def test_wrong_chapter_direction_foreign_work_and_dh_do_not_become_gemara(self):
        for before, anchor, after in (
            ('כדאמר ', 'בפ"ב (לקמן דף כא:', ')'),
            ('כדאמר ', 'בפ"ב (לעיל דף יד:', ')'),
            ('בקונטרס גופיה פירש ', 'לעיל (דף ב.', ')'),
            ('כדאמר ', 'לעיל (דף ב.', ') [בד"ה אחר וכו\']'),
        ):
            relative = 'לעיל' if 'לעיל' in anchor else 'לקמן'
            parts = [('RELATIVE', relative), ('NUMBERED', anchor[anchor.index('דף'):])]
            if anchor.startswith('בפ'):
                parts.insert(0, ('NUMBERED', anchor.split(' ')[0]))
            self.assertEqual(self.records(before + anchor + after, anchor, parts), [], anchor)
        text = 'כדאמר לקמן דף כא:'
        self.assertEqual(self.records(text, 'לקמן דף כא:', [('RELATIVE', 'לקמן'), ('NUMBERED', 'דף כא:')],
                                      refs=['Gittin 21b']), [])

    def test_cut_off_mark_is_not_taken_from_sentence_punctuation_or_html_attributes(self):
        for tail in (':', ': עוד אמרו', '. עוד אמרו', '<span title=": ושם">אחר</span>', ': ושםדבר',
                     '<span title=">: ושם">אחר</span>', ': <span title=">ושם">אחר</span>'):
            text = 'לקמן דף יד' + tail
            self.assertEqual(lb.relative_address_end(text, 0, len('לקמן דף יד')), len('לקמן דף יד'))

    def test_a_nearby_relative_in_rashba_uses_the_direct_base_tractate(self):
        text = 'וכדאיתא נמי לקמן בסמוך (מ, א)'
        rows = self.records(text, 'לקמן בסמוך (מ, א', [
            ('RELATIVE', 'לקמן'), ('RELATIVE', 'בסמוך'), ('NUMBERED', 'מ, א')],
            refs=['Rashba on Shabbat 40a'], source='Rashba on Shabbat 39b:6')
        self.assertEqual([r.target_ref for r in rows], ['Shabbat 40a'])

    def test_a_unique_named_chapter_in_ran_on_rif_uses_absolute_bavli_daf(self):
        anchor = 'בפרק שבועת העדות (דף לה.'
        rows = self.records('כמאן כרבי חנינא בר אידי ' + anchor + ') איתא', anchor,
                            [('NAMED', 'בפרק שבועת העדות'), ('NUMBERED', 'דף לה.')],
                            source='Ran on Shevuot 18a:7')
        self.assertEqual([r.target_ref for r in rows], ['Shevuot 35a'])
        self.assertIsNone(rows[0].relative_direction)
        self.assertIsNone(rows[0].context_ref)

    def test_an_explicit_chapter_daf_list_is_split_at_the_printed_addresses(self):
        anchor = 'בפרק קמא דסוכה (יג, ב. יד, א'
        text = '😀 והכין מוכח ' + anchor + ') גבי קצר לאכילה'
        rows = self.records(text, anchor, [('NAMED', 'בפרק קמא'), ('NAMED', 'דסוכה'),
                            ('NUMBERED', 'יג, ב'), ('NUMBERED', 'יד'), ('NUMBERED', 'א')],
                            refs=['Sukkah 20a'], source='Rashba on Shabbat 52b:1')
        self.assertEqual([r.target_ref for r in rows], ['Sukkah 13b', 'Sukkah 14a'])
        self.assertEqual([text.encode('utf-16-le')[2*r.start:2*r.end].decode('utf-16-le') for r in rows],
                         ['בפרק קמא דסוכה (יג, ב', 'יד, א'])
        self.assertLessEqual(rows[0].end, rows[1].start)
        self.assertTrue(all(r.source_hash == lb.content_hash(text) for r in rows))

    def test_self_reference_list_retains_each_members_independent_printed_daf(self):
        anchor = 'בפ"ב (יד, ב. יט, א'
        text = 'כתבתי ' + anchor + ')'
        rows = self.records(text, anchor, [('NAMED', 'בפ"ב'), ('NUMBERED', 'יד, ב'),
            ('NUMBERED', 'יט, א')])
        self.assertEqual([r.target_ref for r in rows],
                         ['Tosafot on Shevuot 14b', 'Tosafot on Shevuot 19a'])

    def test_ambiguous_chapter_in_rif_commentary_cannot_use_its_unrelated_pagination(self):
        anchor = 'בפרק קמא (דף יג, ב'
        self.assertEqual(self.records(anchor + ')', anchor,
                                     [('NAMED', 'בפרק קמא'), ('NUMBERED', 'דף יג, ב')],
                                     source='Ran on Shevuot 18a:7'), [])

    def test_a_named_writer_or_following_dh_blocks_chapter_reconstruction(self):
        anchor = 'בפרק שבועת העדות (דף לה.'
        parts = [('NAMED', 'בפרק שבועת העדות'), ('NUMBERED', 'דף לה.')]
        for before, after in [('פירשתי ', ')'), ('כתבתיה וכן ', ')'), ('ביארנוה וכן ', ')'),
                              ('וכמו שכתב ', ')'), ('', ') בד"ה אחר')]:
            self.assertEqual(self.records(before + anchor + after, anchor, parts,
                                          source='Ran on Shevuot 18a:7'), [])

    def test_chapter_reconstruction_requires_every_list_member_to_be_valid(self):
        for body in ('יג, ב. מא, א', 'יג, ב. פנ, א', 'יג, ב. יד', 'יג, ב. שם', 'יג, ב-יד, א'):
            anchor = 'בפרק קמא דסוכה (' + body
            rr = citation(anchor, anchor, [('NAMED', 'בפרק קמא'), ('NAMED', 'דסוכה')], failed=True)
            self.assertEqual(lb.explicit_chapter_dapim(self.linker, rr, anchor,
                                                      Ref('Rashba on Shabbat 52b:1'), Ref), (), body)

    def test_already_correct_precise_segment_is_retained(self):
        anchor = 'בפרק קמא דסוכה (יג, ב'
        rows = self.records(anchor + ')', anchor,
                            [('NAMED', 'בפרק קמא'), ('NAMED', 'דסוכה'), ('NUMBERED', 'יג, ב')],
                            refs=['Sukkah 13b:5'], source='Rashba on Shabbat 52b:1')
        self.assertEqual([r.target_ref for r in rows], ['Sukkah 13b:5'])

    def test_replacing_successful_list_clears_legacy_antecedent_and_checkpoints_printed_address(self):
        anchor = 'בפרק קמא דסוכה (יג, ב. יד, א'
        rr = citation(anchor, anchor, [('NAMED', 'בפרק קמא'), ('NAMED', 'דסוכה'),
                      ('NUMBERED', 'יג, ב'), ('NUMBERED', 'יד'), ('NUMBERED', 'א')],
                      refs=[Ref('Sukkah 20a')])
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[rr])]
        history = lb.IbidContext()
        history.resolve = lambda _linker, invoke: invoke()
        history.last_emitted_ref = Ref('Shevuot 2a')
        history.resolved_refs = (Ref('Shevuot 2a'),)
        book = lb.BookKey('Sefaria', 'רשבא על שבת')
        batch = [(7, anchor, 'Rashba on Shabbat 52b:1')]
        rows, _ = lb.process_batch(self.linker, book, batch, self.fail,
                                    context_ref_factory=Ref, ibid_context=history)
        self.assertEqual([r.target_ref for r in rows], ['Sukkah 13b', 'Sukkah 14a'])
        self.assertIsNone(history.last_emitted_ref)
        self.assertEqual([r.normal() for r in history.resolved_refs], ['Shevuot 2a'])
        state = history.state(book, 0, batch, 'a' * 64)
        restored = lb.IbidContext()
        restored.restore_state(state, Ref, book, 0, batch, 'a' * 64)
        self.assertEqual(restored.state(book, 0, batch, 'a' * 64), state)
        self.assertEqual(restored.previous_citation[4].normal(), 'Sukkah 14a')

    def test_replaced_citation_cannot_leave_an_old_work_for_an_ambiguous_ibid(self):
        anchor = 'בפרק קמא דסוכה (יג, ב. יד, א'
        text = anchor + ') וכן (שם)'
        first = citation(text, anchor, [('NAMED', 'בפרק קמא'), ('NAMED', 'דסוכה'),
            ('NUMBERED', 'יג, ב'), ('NUMBERED', 'יד'), ('NUMBERED', 'א')], refs=[Ref('Sukkah 20a')])
        following = citation(text, 'שם', [('IBID', 'שם')], refs=[Ref('Shevuot 2a'), Ref('Sukkah 20a')])
        history = lb.IbidContext()
        history.resolve = lambda _linker, invoke: invoke()
        history.last_emitted_ref = Ref('Shevuot 2a')
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[first, following])]
        rows, _ = lb.process_batch(self.linker, lb.BookKey('Sefaria', 'רשבא על שבת'),
            [(7, text, 'Rashba on Shabbat 52b:1')], self.fail,
            context_ref_factory=Ref, ibid_context=history)
        self.assertEqual([r.target_ref for r in rows], ['Sukkah 13b', 'Sukkah 14a'])
        self.assertIsNone(history.last_emitted_ref)

    def test_an_added_failed_chapter_citation_does_not_reset_legacy_history(self):
        anchor = 'בפרק קמא דסוכה (יג, ב'
        first = citation(anchor, anchor, [('NAMED', 'בפרק קמא'), ('NAMED', 'דסוכה'),
            ('NUMBERED', 'יג, ב')], failed=True)
        history = lb.IbidContext()
        history.resolve = lambda _linker, invoke: invoke()
        history.last_emitted_ref = Ref('Shevuot 2a')
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[first])]
        rows, _ = lb.process_batch(self.linker, lb.BookKey('Sefaria', 'רשבא על שבת'),
            [(7, anchor, 'Rashba on Shabbat 52b:1')], self.fail,
            context_ref_factory=Ref, ibid_context=history)
        self.assertEqual([r.target_ref for r in rows], ['Sukkah 13b'])
        self.assertEqual(history.last_emitted_ref.normal(), 'Shevuot 2a')

    def test_a_longer_competing_chapter_name_does_not_supply_unique_work_identity(self):
        competing = ('Gittin', ('גיטין',), ((Chapter('Gittin', 3, 160),
                                           {'פרק שבועת העדות והדיינים'}),))
        with mock.patch.object(lb, '_bavli_chapter_books', return_value=BOOKS + (competing,)):
            anchor = 'בפרק שבועת העדות (דף לה.'
            self.assertEqual(self.records(anchor, anchor,
                [('NAMED', 'בפרק שבועת העדות'), ('NUMBERED', 'דף לה.')],
                source='Ran on Shevuot 18a:7'), [])

    def test_tractate_before_chapter_has_the_same_targets_and_raw_anchors(self):
        for lead in ('במסכת סוכה בפרק קמא', 'בסוכה בפרק קמא', 'מסכת סוכה פרק קמא',
                     'בהדיא במסכת סוכה בפרק קמא'):
            anchor = lead + ' (יג, ב. יד, א'
            text = '😀 וכדתניא ' + anchor + ')'
            rows = self.records(text, anchor, [('NAMED', lead), ('NUMBERED', 'יג, ב'),
                ('NUMBERED', 'יד'), ('NUMBERED', 'א')], source='Ran on Shevuot 18a:7')
            self.assertEqual([r.target_ref for r in rows], ['Sukkah 13b', 'Sukkah 14a'])
            self.assertEqual([text.encode('utf-16-le')[2*r.start:2*r.end].decode('utf-16-le') for r in rows],
                             [lead + ' (יג, ב', 'יד, א'])

    def test_an_ordinary_word_title_prefix_does_not_name_a_foreign_work(self):
        anchor = 'במסכת סוכה בפרק קמא (יג, ב'
        text = 'וזיעה נמי דבר תורה מותרת כדאיתא ' + anchor + ')'
        for source in ('Sefaria', 'DictaToOtzaria'):
            rows = self.records(text, anchor, [('NAMED', 'במסכת סוכה'),
                ('NAMED', 'בפרק קמא'), ('NUMBERED', 'יג, ב')], book_source=source)
            self.assertEqual([r.target_ref for r in rows], ['Sukkah 13b'])

    def test_short_chapter_name_requires_explicit_tractate_and_unique_chapter(self):
        book = ('Sukkah', ('סוכה',), ((Chapter('Sukkah', 3, 40), {'פרק המביא כדי יין'}),))
        anchor = 'במסכת סוכה בפרק המביא (יג, ב'
        parts = [('NAMED', 'במסכת סוכה'), ('NUMBERED', 'בפרק המביא'), ('NUMBERED', 'יג, ב')]
        with mock.patch.object(lb, '_bavli_chapter_books', return_value=(book,)):
            rows = self.records(anchor, anchor, parts)
            self.assertEqual([r.target_ref for r in rows], ['Sukkah 13b'])
        competing = ('Sukkah', ('סוכה',), book[2] + (
            (Chapter('Sukkah', 41, 80), {'פרק המביא גט'}),))
        with mock.patch.object(lb, '_bavli_chapter_books', return_value=(competing,)):
            self.assertEqual(self.records(anchor, anchor, parts), [])
        for lead in ('במסכת סוכה בפרק', 'בפרק המביא'):
            with mock.patch.object(lb, '_bavli_chapter_books', return_value=(book,)):
                text = lead + ' (יג, ב'
                self.assertEqual(self.records(text, text, [('NAMED', lead), ('NUMBERED', 'יג, ב')]), [])

    def test_tractate_first_cannot_discard_writer_wrong_chapter_or_invalid_address(self):
        for lead, before, body in (
            ('במסכת סוכה בפרק שבועת העדות', '', 'לה, א'),
            ('במסכת סוכה בפרק קמא', 'כדפרישנא ', 'יג, ב'),
            ('במסכת סוכה בפרק קמא', '', 'מא, א'),
            ('במסכת סוכה בפרק קמא', '', 'יג, ב. פנ, א'),
        ):
            anchor = lead + ' (' + body
            self.assertEqual(self.records(before + anchor + ')', anchor,
                [('NAMED', lead), ('NUMBERED', body)]), [], anchor)

    def test_all_first_person_forms_block_absolute_and_relative_gemara_recovery(self):
        for word in ('כדפרישית', 'כדפרישנא', 'כדכתיבנא', 'כדפרשינן',
                     'כתבתיו', 'פירשתיו', 'בארנו', 'ובארנוה', 'כדביארתי', 'שכתבנוה',
                     'הארכתי', 'אמרתי', 'שאמרנו', 'הבאתי', 'הבאנו', 'הוכחתי', 'כדכתבינן', 'אפרש', "כדפי'"):
            with self.subTest(word=word):
                anchor = 'בפרק שבועת העדות (דף לה.'
                self.assertEqual(self.records(word + ' ' + anchor + ')', anchor,
                    [('NAMED', 'בפרק שבועת העדות'), ('NUMBERED', 'דף לה.')],
                    source='Ran on Shevuot 18a:7'), [])
                anchor = 'לקמן (דף כו.'
                rows = self.records(word + ' ' + anchor + ')', anchor,
                    [('RELATIVE', 'לקמן'), ('NUMBERED', 'דף כו.')])
                self.assertEqual([r.target_ref for r in rows], ['Tosafot on Shevuot 26a'])
                # The same evidence must veto an already resolved sole base
                # candidate outside Tosafot, not just an ambiguous recovery.
                rows = self.records(word + ' ' + anchor + ')', anchor,
                    [('RELATIVE', 'לקמן'), ('NUMBERED', 'דף כו.')], refs=['Shevuot 26a'],
                    source='Rashi on Shevuot 3a:1:1')
                self.assertEqual([r.target_ref for r in rows], ['Rashi on Shevuot 26a'])

    def test_aramaic_self_reference_keeps_an_offered_rashi_target(self):
        # Rashi Shevuot36b cites his own explanation at31a, without a DH.
        anchor = 'בפירקין לעיל (דף לא.'
        text = 'והתם בב"ד כדפרישנא ' + anchor + '):'
        rows = self.records(text, anchor, [('NAMED', 'בפירקין'), ('RELATIVE', 'לעיל'),
            ('NUMBERED', 'דף לא.')], refs=['Rashi on Shevuot 31a'],
            source='Rashi on Shevuot 36b:6:2', context_type='CURRENT_BOOK')
        self.assertEqual([r.target_ref for r in rows], ['Rashi on Shevuot 31a'])

    def test_an_established_chapter_without_a_proven_own_address_preserves_gemara(self):
        anchor = 'בפרק שבועת העדות'
        for source in ('Rashi on Shevuot 36b:6:2', 'Ran on Shevuot 18a:7'):
            rows = self.records('פירשתיו ' + anchor, anchor, [('NAMED', anchor)],
                refs=['Shevuot 35a'], source=source)
            self.assertEqual([r.target_ref for r in rows], ['Shevuot 35a'])

    def test_third_person_sage_predicate_preserves_heading_based_gemara_recovery(self):
        # Keren Ora Nedarim305: Rav Huna follows his own earlier Gemara view;
        # 'דפירש' is not a first-person author or a named commentator.
        anchor = 'לקמן (דף כו.'
        text = 'והוא לטעמיה אזיל דפירש ' + anchor + ')'
        rr = citation(text, anchor, [('RELATIVE', 'לקמן'), ('NUMBERED', 'דף כו.')], failed=True)
        self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[rr])]
        rows, _ = lb.process_batch(self.linker, lb.BookKey('DictaToOtzaria', 'ספר'),
            [(7, text, 'Rashi on Shevuot 3a:1:1')], self.fail, context_ref_factory=Ref,
            talmud_positions={7: Ref('Shevuot 3a')})
        self.assertEqual([r.target_ref for r in rows], ['Shevuot 26a'])

    def test_present_tense_native_discussion_is_not_a_completed_self_reference(self):
        anchor = 'לעיל (דף ב.'
        rows = self.records('ועוד דהא מפרשינן ' + anchor + ') משום דין זה', anchor,
            [('RELATIVE', 'לעיל'), ('NUMBERED', 'דף ב.')], source='Tosafot on Shevuot 19a:1:1')
        self.assertEqual([r.target_ref for r in rows], ['Shevuot 2a'])

    def test_native_predicate_after_a_new_coordinated_citation_keeps_gemara_identity(self):
        for before, anchor, after in (
            ('כדפרישית שם ומיהו ', 'בפ"ק (לעיל דף ב.', ') משמע דכן הוא'),
            ('ותירץ מורי בענין אחר ', 'ולעיל (דף ב.', ') נמי אמרינן הכי'),
        ):
            parts = [('RELATIVE', 'ולעיל' if anchor.startswith('ו') else 'לעיל'), ('NUMBERED', 'דף ב.')]
            if anchor.startswith('בפ'):
                parts.insert(0, ('NUMBERED', 'בפ"ק'))
            rows = self.records(before + anchor + after, anchor, parts,
                source='Tosafot on Shevuot 19a:1:1')
            self.assertEqual([r.target_ref for r in rows], ['Shevuot 2a'])
        for before in ('בגיטין ', 'כדפרישנא ', 'כתב רש"י '):
            anchor = 'ולעיל (דף ב.'
            rows = self.records(before + anchor + ') נמי אמרינן', anchor,
                [('RELATIVE', 'ולעיל'), ('NUMBERED', 'דף ב.')], source='Tosafot on Shevuot 19a:1:1')
            self.assertEqual([r.target_ref for r in rows],
                ['Tosafot on Shevuot 2a'] if before == 'כדפרישנא ' else [], before)

    def test_cut_off_mark_still_narrows_a_legacy_whole_commentary_daf(self):
        anchor = 'לעיל (דף ב'
        text = 'כדפרישנא ' + anchor + ': ושם)'
        rows = self.records(text, anchor, [('RELATIVE', 'לעיל'), ('NUMBERED', 'דף ב')],
            refs=['Tosafot on Shevuot 2'], context_type='CURRENT_BOOK')
        self.assertEqual([r.target_ref for r in rows], ['Tosafot on Shevuot 2b'])

    def test_native_quotation_predicates_share_the_verified_chapter_rule(self):
        for verb in ('כדאמרינן', 'דתנן', 'כדתניא', 'וכדמוכח', 'דפריך', 'דקאמר',
                     'דמשמע', 'כדמייתי', 'מדתנן', 'ומדתנן', 'ומדאמרינן',
                     'והא דאמר', 'ואמר נמי'):
            anchor = 'בפ"ק (לעיל דף ב.'
            # Earlier foreign-work evidence belongs to a completed argument.
            before = 'דגמרינן מע"ז שכל שחייבים על זדונו כרת חייבים על שגגתו חטאת ' + verb + ' '
            rows = self.records(before + anchor + ')', anchor,
                [('NUMBERED', 'בפ"ק'), ('RELATIVE', 'לעיל'), ('NUMBERED', 'דף ב.')],
                source='Tosafot on Shevuot 19a:1:1')
            self.assertEqual([r.target_ref for r in rows], ['Shevuot 2a'], verb)

    def test_native_chapter_scope_does_not_depend_on_the_ner_chapter_boundary(self):
        before = 'דגמרינן מע"ז שכל שחייבים על זדונו כרת חייבים על שגגתו חטאת כדתניא '
        text = before + 'בפ"ק (לעיל דף ב.)'
        for anchor in ('בפ"ק (לעיל דף ב.', 'לעיל דף ב.'):
            parts = [('RELATIVE', 'לעיל'), ('NUMBERED', 'דף ב.')]
            if anchor.startswith('בפ'):
                parts.insert(0, ('NUMBERED', 'בפ"ק'))
            rows = self.records(text, anchor, parts, source='Tosafot on Shevuot 19a:1:1')
            self.assertEqual([r.target_ref for r in rows], ['Shevuot 2a'])

    def test_a_new_predicate_does_not_erase_an_adjacent_work_or_writer(self):
        for before in ('בגיטין דתנן ', 'דתנן כדפרישנא ', 'רש"י אמר ', 'כדאמרינן בארנו '):
            anchor = 'בפ"ק (לעיל דף ב.'
            rows = self.records(before + anchor + ')', anchor,
                [('NUMBERED', 'בפ"ק'), ('RELATIVE', 'לעיל'), ('NUMBERED', 'דף ב.')],
                source='Tosafot on Shevuot 19a:1:1')
            self.assertEqual([r.target_ref for r in rows],
                ['Tosafot on Shevuot 2a'] if any(w in before for w in ('כדפרישנא', 'בארנו')) else [], before)

    def test_non_sefaria_paragraph_context_cannot_disambiguate_a_shared_chapter(self):
        anchor = 'בפרק קמא (דף יג, ב'
        self.assertEqual(self.records(anchor, anchor,
            [('NAMED', 'בפרק קמא'), ('NUMBERED', 'דף יג, ב')], book_source='DictaToOtzaria'), [])

    def test_established_base_targets_keep_their_existing_ownership_checks(self):
        # A stricter recovery refusal is not proof an established Gemara target
        # was wrong. This was caught by replaying the whole Rashba book.
        anchor = 'לקמן (מ, א'
        with mock.patch.object(lb, 'relative_clause_is_clear', return_value=False), \
                mock.patch.object(lb, 'clause_names_elsewhere', return_value=False):
            rows = self.records('כדאמרינן ' + anchor + ')', anchor,
                [('RELATIVE', 'לקמן'), ('NUMBERED', 'מ, א')],
                refs=['Shabbat 40a'], source='Rashba on Shabbat 39b:6')
        self.assertEqual([r.target_ref for r in rows], ['Shabbat 40a'])

    def test_what_the_gemara_says_further_on_is_its_own_page(self):
        """"הביא דברי המהרי"ט, שהקשה בהא דקאמר לקמן (דף יב:)", "למאי דס"ד דהמקשן לקמן (דף ט ע"א)"."""
        anchor = 'לקמן (דף כו.'
        parts = [('RELATIVE', 'לקמן'), ('NUMBERED', 'דף כו.')]
        for source in ('Sefaria', 'DictaToOtzaria'):
            for before, links in (('הביא דברי הרב שהקשה בהא דקאמר ', True), ('כתב הרב למאי דס"ד דהמקשן ', True),
                                  ('הביא דברי הרב שהקשה בזה ', False), ('בסוכה הביא דברי הרב שהקשה בהא דקאמר ', False)):
                with self.subTest(source=source, before=before), mock.patch.object(
                        lb, 'relative_clause_is_clear', return_value=False), mock.patch.object(
                        lb, 'clause_names_elsewhere', return_value=True), mock.patch.object(
                        lb, 'citation_local_attribution', return_value=None):
                    text = before + anchor + ') דבר'
                    self.linker.bulk_link = lambda *_a, **_k: [NS(resolved_refs=[citation(text, anchor, parts, failed=True)])]
                    rows = lb.process_batch(self.linker, lb.BookKey(source, 'Shevuot 3a:1'), [(7, text, 'Shevuot 3a:1')], self.fail,
                                            context_ref_factory=Ref, talmud_positions={7: Ref('Shevuot 3a:1')})[0]
                    self.assertEqual([r.target_ref for r in rows], ['Shevuot 26a'] if links else [])

    def test_an_explicit_self_reference_in_rashba_keeps_its_commentary_identity(self):
        anchor = 'לקמן בסמוך (מ, א'
        rows = self.records('כבר כתבתי ' + anchor + ')', anchor,
            [('RELATIVE', 'לקמן'), ('RELATIVE', 'בסמוך'), ('NUMBERED', 'מ, א')],
            refs=['Rashba on Shabbat 40a'], source='Rashba on Shabbat 39b:6', context_type='CURRENT_BOOK')
        self.assertEqual([r.target_ref for r in rows], ['Rashba on Shabbat 40a'])

    def test_a_prior_self_explanation_can_introduce_a_separate_gemara_citation(self):
        for before in ('לפי מה שפירשנו ועוד נראה לפרש ההיא ', 'כתבתיה אבל אמרינן '):
            anchor = 'דלקמן (דף כו.'
            rows = self.records(before + anchor + ') גבי העלם שבועה', anchor,
                [('RELATIVE', 'דלקמן'), ('NUMBERED', 'דף כו.')],
                source='Tosafot on Shevuot 19a:1:1')
            self.assertEqual([r.target_ref for r in rows], ['Shevuot 26a'])


    def test_own_chapters_before_the_relative_word_link_the_printed_address(self):
        # Otzaria/otzaria#6778: Rashi Yevamot 26a 'ובפרקין דלעיל (דף יז:)', quoted in
        # Reshimot Shiurim. "פירקין דלעיל" is this or an earlier chapter.
        source = 'Rashi on Shevuot 36b:6:2'
        for before, anchor, target in (
            ('ז"ל ובגיטין פליגי בה איכא למ"ד זקוקתו כאשתו ואיכא למ"ד אין זיקה ',
             'ובפרקין דלעיל (דף כא:', 'Shevuot 21b'),
            ('כדאמרינן ', 'בפירקין דלעיל (דף כא.', 'Shevuot 21a'),
            ('ומיהו ', 'בסוף פירקין דלעיל (דף לה.', 'Shevuot 35a'),
            ('', 'ובפ"ג דלעיל (דף כא.', 'Shevuot 21a'),
        ):
            with self.subTest(anchor=anchor):
                lead, address = anchor.split(' (')
                rows = self.records(before + anchor + ') איפליגו בה', anchor,
                                    [('NAMED', lead), ('NUMBERED', address)], source=source)
                self.assertEqual([r.target_ref for r in rows], [target])

    def test_own_chapters_before_the_relative_word_keep_every_guard(self):
        source = 'Rashi on Shevuot 36b:6:2'
        # Only the recovery under test; Sefaria's own chapter-led retry is not stubbed here.
        mock.patch.object(lb, 'chapter_led_citation', return_value=None).start()
        for before, anchor in (
            ('', 'ובפרקין דלעיל (דף נ.'),  # below the citing amud
            ('', 'ובפרקין דלקמן (דף כא.'),  # 'לקמן' to an earlier amud
            ('', 'לקמן בפירקין דלעיל (דף כא.'),  # two relative words
            ('', 'ובפ"ב דלעיל (דף כא.'),  # a named chapter without the address
            ('', 'באידך פירקין דלעיל (דף כא.'),
            ('ז"ל בגיטין ', 'ובפרקין דלעיל (דף כא.'),  # another tractate right before it
            ('ופירש רש"י דאיכא למ"ד אין זיקה ', 'ובפרקין דלעיל (דף כא.'),
        ):
            with self.subTest(anchor=anchor, before=before):
                lead, address = anchor.split(' (')
                rows = self.records(before + anchor + ')', anchor,
                                    [('NAMED', lead), ('NUMBERED', address)], source=source)
                self.assertEqual([r.target_ref for r in rows if r.target_ref.startswith('Shevuot ')], [])
        anchor = 'בפירקין דלעיל (דף כא.'  # the writer's own explanation stays his
        rows = self.records('כדפרישנא ' + anchor + ')', anchor,
                            [('NAMED', 'בפירקין דלעיל'), ('NUMBERED', 'דף כא.')], source=source)
        self.assertEqual([r.target_ref for r in rows], ['Rashi on Shevuot 21a'])
        # Without the ד, a resolved own commentary keeps its target (Rashbam BB 84b).
        anchor = 'בפירקין לעיל (דף כא:'
        rows = self.records(anchor + ') פרישית לה', anchor, [('RELATIVE', 'בפירקין'),
                            ('RELATIVE', 'לעיל'), ('NUMBERED', 'דף כא:')],
                            refs=['Rashi on Shevuot 21b'], source=source, context_type='CURRENT_BOOK')
        self.assertEqual([r.target_ref for r in rows], ['Rashi on Shevuot 21b'])

if __name__ == '__main__':
    unittest.main()
