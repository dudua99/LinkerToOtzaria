"""A daf-only bracket after its tractate or a Bavli chapter's own name, and neutral leads.

"כדאמרינן בברכות (דף נא.)", "מהא דפסחים (דף עא)", "בפרק מפנין (דף קכ"ח)": the bracket
holds only the daf. "בפסוק (דברים ז, יב)", "במדרש [שמו"ר א, כז]": a word that names no
work before a complete address. Each is read only under positive evidence and never
where a writer, another work, a self-reference, another tractate or an NER citation
owns the words.
"""
import re
import sys
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS
from test_fused_daf_7720 import BOOKS, Chapter, DafRef
import line_baseline as baseline

# Shabbat's "מפנין" (126b-129a) is unique in the whole Bavli; "המביא" is not.
SHABBAT = ((Chapter('Shabbat', 3, 40), frozenset({'פ"ק', 'יציאות השבת'})),
           (Chapter('Shabbat', 252, 257), frozenset({'פ"ח', 'מפנין', 'פרק מפנין'})),
           (Chapter('Shabbat', 258, 270), frozenset({'פ"ט', 'המביא'})))
KETUBOT = ((Chapter('Ketubot', 3, 30), frozenset({'פ"ק', 'פרק קמא', 'בתולה נשאת'})),
           (Chapter('Ketubot', 31, 60), frozenset({'פ"ב', 'המביא'})))
CHAPTERED = tuple(
    (title, aliases, SHABBAT if title == 'Shabbat' else KETUBOT if title == 'Ketubot' else chapters)
    for title, aliases, chapters in BOOKS)


class ParenDafTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        for cached in (lb._fused_daf_books, lb._paren_daf_pattern, lb._paren_chapter_table):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_bavli_chapter_books', return_value=CHAPTERED).start()
        chapters = {title: chapters for title, _, chapters in CHAPTERED}
        mock.patch.object(lb, '_book_chapters', side_effect=lambda title: chapters.get(title, ())).start()

    def links(self, text, ner=(), source=('DictaToOtzaria', 'אחיעזר חלק ג')):
        cits = [citation(text, anchor, parts, [DafRef(r) for r in refs], failed=not refs)
                for anchor, parts, refs in ner]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey(*source), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=DafRef)[0]
        units = text.encode('utf-16-le')
        return [(units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref) for r in records]

    def cites(self, text, title='אחיעזר חלק ג'):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.paren_daf_citations(
            text, [], DafRef, source_title=title)]

    def test_a_books_name_between_quotation_marks_before_a_tractate(self):
        for name in ('פני יהושע', 'ה"פני יהושע"', '"פני יהושע"', 'ה״פני יהושע״'):
            with self.subTest(name):
                self.assertEqual(self.cites(f'וכמו שכתב {name} בברכות (דף נא.) ע"ש'), self.cites('וכמו שכתב הפני יהושע בברכות (דף נא.) ע"ש'))
        clause = lb._paren_daf_clause('וכמו שכתב ה"פני יהושע" בברכות (דף נא.)', len('וכמו שכתב ה"פני יהושע" '))
        self.assertIn('הפני יהושע', ' '.join(clause[0]))
        self.assertEqual(self.cites('כדאמרינן "אלו דברים" בברכות (דף נא.)'), [('בברכות (דף נא.)', 'Berakhot 51a')])

    def test_a_tractate_before_a_daf_bracket(self):
        for text, expected in (
            ('כדאמרינן בברכות (דף נא.) טרוקו גלי', [('בברכות (דף נא.)', 'Berakhot 51a')]),
            ('מהא דפסחים (דף עא) דתנן', [('דפסחים (דף עא)', 'Pesachim 71')]),
            ('ממסכת שבת [סג.] ע"ש', [('ממסכת שבת [סג.]', 'Shabbat 63a')]),
            ('ובסוטה <small>(כ"ג א\')</small> דעג', [('ובסוטה <small>(כ"ג א\')', 'Sotah 23a')]),
            ('וכדמוכח בכתובות (ג\', א) דתנן', [('בכתובות (ג\', א)', 'Ketubot 3a')]),
            ('עיין כתובות (דף ז.) ע"ש', [('כתובות (דף ז.)', 'Ketubot 7a')]),
            ('כדאיתא בב"ק (דף ע"ט). ובזה', [('בב"ק (דף ע"ט)', 'Bava Kamma 79')]),
            ('ובש"ס בחולין (ד\' ק"א) איתא', [('בחולין (ד\' ק"א)', 'Chullin 101')]),
            ('דאמר רבא בשבת (ל"א ע"א) הכי', [('בשבת (ל"א ע"א)', 'Shabbat 31a')]),
            # The Rambam's הלכות בית הבחירה, not the Meiri; and the Gemara's passage a writer asks on.
            ('ואי"ה בהלכות בית הבחירה יתבאר דכך מוכח ג"כ בגמ\' דידן בפסחים (דף ס"ו ע"ב) וה"נ',
             [('בפסחים (דף ס"ו ע"ב)', 'Pesachim 66b')]),
            ('וכן יש להקשות כעין קושית החתם סופר הנ"ל בהא דחולין (דף ק\' ע"ב) דשקל וטרי',
             [('דחולין (דף ק\' ע"ב)', 'Chullin 100b')]),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), expected)

    def test_the_bracket_must_print_a_page_word_or_an_amud(self):
        for text in (
            'בשבת (ז) ויש',  # perhaps a note marker
            'בכתובות (ד\' ע"א) ע"ש',  # daf 4a or daf 71
            'בכתובות (ד\' ע"ב) ע"ש',  # daf 4b or daf 72
            'במכות (דף ל"ב) ע"ש',  # Makkot has 24 dapim
            'בתמיד (דף י"ב) ע"ש',  # Tamid starts at 25b
            'בכתובות (פרק ב) ע"ש',
            'בכתובות (דף ז. ושם) ע"ש',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [])

    def test_writers_works_and_self_reference_own_the_address(self):
        for text in (
            'ופירש רש"י בכתובות (דף כ"א) והר"ש',
            'הרשב"א בחי\' לברכות (דף י"א ע"ב) כתב',
            'וכמו שבארנו בחידושינו למסכת שבת <small>(נג.)</small> בהא',
            'ועיין פני יהושע כתובות (דף ז.) ע"ש',
            'וכן מצאתי בפני יהושע בכתובות (דף ז.) שכתב',
            'ואחר כותבי מצאתי להפני יהושע במס\' כתובות (דף ז.) דכתב',
            'ובהפלאה בכתובות (דף ז.) הקשה',
            'וכן משמע מבית הבחירה בכתובות (דף ז.) ע"ש',
            'כעין קושית החתם סופר הנ"ל בחולין (דף ק\' ע"ב) דשקל',
            'וכתב החת"ס בשבת (דף ז.) ע"ש',
            'מתני\' פ"ק דקדושין (כ"ט א\'):',
            'בירושלמי בכתובות (דף ז:) ע"ש',
            'ועיין לעיל בשבת (דף ז:) מה שכתבנו',
            'הגהות רע"א על הלכות שבת (דף ז:) ע"ש',
            'ועיין עוד ח"ב מס\' פסחים (נ.) ע"ש',
            'ובתוס\' רי"ד לכתובות (דף ז.) ע"ש',
            'שהביאו תוס\' מהגמ\' בסוטה (ט"ו ע"א) אע"פ',
            'דהא מבואר בהדיא בבעל המאור בסוגיא בב"ק (דף ק"ד) דהיכא',
            'והקשה במלחמות בב"ק (דף ק"ד) דהיכא',
            'ובה"ג בחולין (דף קל"ו א\') כתב',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [])

    def test_qa_shapes_a_commentator_owns(self):
        for text in (
            'אבל לשיטת התוס\' בבכורות (דף כ\') וקידושין (דף ל\') דאף במיעוט',  # the list's writer
            'ומוסיף בתפארת יוסף מס\' שבת (פח:): ובעת',  # a book on the tractate
            'ברפ"ק דכתובות (דף ד\') הקשו התוספת לרבא',  # a writer's verb after the address
            'ובאסיפת זקנים בב"מ [נ"ח ע"א] כתב הריטב"א',
            'מדברי התום\' במכות (דף ו\') משמע',  # OCR for התוס'
            'כדאיתא סוף (פרק) מסכת ברכות [ה\' ע"א]. וליבון',  # not the last chapter
            'כדאמרינן בשבת (דף כ"ב) [דף כ"ד] המפטיר',  # an editor's corrected page
            'וכן כתב [רש"י] במסכת כתובות <small>(דף פ״ג ע״ב)</small> ד׳׳ה כל הארצות',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [])
        # A verb after a bracket does not continue its list.
        self.assertEqual(self.cites('ותנן לעיל מינה [מ"א] ומייתי לה בשבת [נ"ז, ע"א] אלו'),
                         [('בשבת [נ"ז, ע"א]', 'Shabbat 57a')])
        self.assertEqual(self.cites('כדאיתא בבכורות (דף כ\') וקידושין (דף ל\') דאף'),
                         [('וקידושין (דף ל\')', 'Kiddushin 30')])  # Bekhorot is not in this fixture

    def test_a_quotation_found_elsewhere_in_the_chapter_vetoes_a_misnumbered_page(self):
        chapter = DafRef('Gittin 20')
        with mock.patch.object(lb, 'quote_after_citation', return_value=[('a', True)] * 4), \
                mock.patch.object(lb, 'quote_evidence', return_value=NS(proves=True)), \
                mock.patch.object(lb, '_quote_narrowable', return_value=True):
            chapter.sections, chapter.toSections = [45], [60]
            for held, expected in ((False, True), (True, False)):
                with mock.patch.object(lb, '_qe_holds_run', return_value=held):
                    self.assertEqual(lb.paren_daf_misnumbered(
                        'x', 0, 0, DafRef('Gittin 27'), chapter, lambda text: NS(normal=lambda: text)), expected)

    def test_the_talmuds_words_are_stronger_than_a_writer_beside_the_page(self):
        for text, target in (
            ('ואמנם ראיתי בדבריהם בכתובות (דף ז.) ושם', 'Ketubot 7a'),
            ('וע"ש בהרא"ש [וההיא דכתובות (דף ז.)] דאשתו', 'Ketubot 7a'),
            ('בשם הרשב"א והיינו מפרק מפנין (דף קל) דאמרינן', 'Shabbat 130'),
            ('כדפירשתי על תירוציה פרק מפנין (דף קל) הכי', 'Shabbat 130'),
        ):
            with self.subTest(text=text):
                with mock.patch.object(lb, '_paren_daf_quoted', return_value=False):
                    self.assertEqual(self.cites(text), [])
                self.assertEqual([found for _, found in self.quoted(text)], [target])
        for proven, expected in ((True, ['Ketubot 7a']), (False, [])):
            with mock.patch.object(lb, 'quoted_on_daf_alone', return_value=proven), \
                    mock.patch.object(lb, '_paren_daf_work_named', return_value=True):
                self.assertEqual([found for _, found in self.cites('וראיתי בתורת חיים בכתובות (דף ז.) גבי הא')], expected)

    def test_the_words_before_a_writer_do_not_make_his_page_the_talmuds(self):
        asked = []
        with mock.patch.object(lb, 'quoted_on_daf_alone', side_effect=lambda *_a, before=True: asked.append(before)), \
                mock.patch.object(lb, '_paren_daf_work_named', return_value=True):
            self.assertEqual(self.cites('המחה את החלב וגמעו וראיתי בתורת חיים בכתובות (דף ז.)'), [])
        self.assertEqual(asked, [False])

    def test_the_tractates_other_name_after_its_edge(self):
        text = 'כדאיתא בשלהי שחיטת חולין [קמ"א ע"א]'
        lead = lb._paren_daf_lead(text, text.index('חולין'), '', 'Chullin', {'Chullin': {'חולין'}, '': {'חולין'}})
        self.assertEqual(lead[1:], (None, 'last', False))

    def test_discourse_abbreviations_name_no_work(self):
        for text, expected in (
            ('ולפע"ד צ"ע טובא דהא מבואר בהדיא בסוגיא בב"ק (דף ק"ד) דהיכא', [('בב"ק (דף ק"ד)', 'Bava Kamma 104')]),
            ('וא"כ ג"כ קשה מהא דכתובות (דף ז.) ע"ש', [('דכתובות (דף ז.)', 'Ketubot 7a')]),
            ('עכ"ל. ואע"ג דבגמ\' דפ"ק דברכות (ה.) מחלק', [('דברכות (ה.)', 'Berakhot 5a')]),
            ('וזה ראיה שאין עליה תשובה אמנם בשבת (דף ז.) פליגי', [('בשבת (דף ז.)', 'Shabbat 7a')]),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), expected)

    def test_a_caption_or_writer_after_the_bracket_owns_it(self):
        for text in ('ובע"ז (ל"ד.) תד"ה במה', 'ועיין בכתובות (דף ז.) ד"ה אלא', 'ועיין בכתובות (דף ז.) ברש"י'):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [])

    def test_another_tractate_in_the_clause_abstains(self):
        self.assertEqual(self.cites('ועיין במס\' שבת וכתובות (דף ז.) ע"ש'), [])
        self.assertEqual(self.cites('ובשבת ובכתובות (דף ז.) ע"ש'), [])

    def test_an_unprefixed_tractate_needs_a_lead_word_or_a_new_sentence(self):
        self.assertEqual(self.cites('אנא סוטה (מ"ט א\'). והיוחסין'), [])
        self.assertEqual(self.cites('ע"כ. סוטה (מ"ט א\'). והיוחסין'), [('סוטה (מ"ט א\')', 'Sotah 49a')])
        self.assertEqual(self.cites('וכן הוא בגמ\' סוטה (מ"ט א\')'), [('סוטה (מ"ט א\')', 'Sotah 49a')])

    def test_a_chapter_or_edge_before_the_tractate_must_contain_the_daf(self):
        self.assertEqual(self.cites('כדאיתא בפ"ק דברכות (דף ה.) הכי'), [('דברכות (דף ה.)', 'Berakhot 5a')])
        self.assertEqual(self.cites('כדאיתא בפ"ב דברכות (דף ה.) הכי'), [])
        self.assertEqual(self.cites('כדאיתא בספ"ק דברכות (דף ה.) הכי'), [('דברכות (דף ה.)', 'Berakhot 5a')])
        self.assertEqual(self.cites('כדאיתא בריש ברכות (דף ה.) הכי'), [('ברכות (דף ה.)', 'Berakhot 5a')])
        self.assertEqual(self.cites('כדאיתא בסוף ברכות (דף ה.) הכי'), [])
        self.assertEqual(self.cites('כדאיתא בפרק בתולה נשאת דכתובות (דף ז.)'), [('דכתובות (דף ז.)', 'Ketubot 7a')])
        self.assertEqual(self.cites('כדאיתא בפרק המביא דכתובות (דף ז.)'), [])

    def test_rif_paged_yerushalmi_and_mishnah_sources(self):
        text = 'כדאמרינן בברכות (דף נא.) טרוקו'
        self.assertEqual(self.cites(text, 'נמוקי יוסף על בבא קמא'), [])
        self.assertEqual(self.cites(text, 'פני משה על תלמוד ירושלמי ברכות'), [])
        self.assertEqual(self.cites('כדאמרינן בבבלי בברכות (דף נא.)', 'פני משה על תלמוד ירושלמי ברכות'),
                         [('בברכות (דף נא.)', 'Berakhot 51a')])
        self.assertEqual(self.cites('כדאמרינן בכתובות (ו, ב)', 'תפארת ישראל על משנה כתובות'), [])
        self.assertEqual(self.cites('כדאמרינן בכתובות (ו:)', 'תפארת ישראל על משנה כתובות'),
                         [('בכתובות (ו:)', 'Ketubot 6b')])

    def test_a_chapter_name_unique_in_the_bavli(self):
        self.assertEqual(self.cites('ואמרינן בפרק מפנין (דף קכ"ח) הכי'), [('בפרק מפנין (דף קכ"ח)', 'Shabbat 128')])
        self.assertEqual(self.cites('ואמרינן בפרק מפנין (דף קל) הכי'), [])  # outside the chapter
        self.assertEqual(self.cites('ואמרינן בפרק המביא (דף קל) הכי'), [])  # two tractates
        self.assertEqual(self.cites('ואמרינן בפרק מפנין דשבת (דף קכ"ח) הכי'),
                         [('דשבת (דף קכ"ח)', 'Shabbat 128')])
        self.assertEqual(self.cites('ופירש"י בפרק מפנין (דף קכ"ח) הכי'), [])
        self.assertEqual(self.cites('ובירושלמי פרק מפנין (דף קכ"ח) הכי'), [])
        self.assertEqual(self.cites('ובכתובות בפרק מפנין (דף קכ"ח) הכי'), [])

    def test_ner_citations_and_records(self):
        text = 'כדאמרינן בברכות (דף נא.) טרוקו'
        anchor = 'בברכות (דף נא.'
        parts = [('NAMED', 'בברכות'), ('NUMBERED', 'דף נא.')]
        self.assertEqual(self.links(text), [('בברכות (דף נא.)', 'Berakhot 51a')])
        # A failed NER citation is re-read from the text.
        self.assertEqual(self.links(text, ner=[(anchor, parts, [])]), [('בברכות (דף נא.)', 'Berakhot 51a')])
        # A resolved one keeps its own reading.
        self.assertEqual(self.links(text, ner=[(anchor, parts, ['Berakhot 52a'])]), [(anchor, 'Berakhot 52a')])

    def test_a_record_inside_a_printed_tractate_bracket_follows_the_tractate(self):
        for text, refs, expected in (
            # Sefaria's history read "(דף ה' ע"א)" as Yevamot: the printed tractate governs.
            ('והכי אמרינן ובכתובות (דף ה\' ע"א) הכי', ['Yevamot 5a'],
             [('ובכתובות (דף ה\' ע"א)', 'Ketubot 5a')]),
            ('והכי אמרינן ובכתובות (דף ה\' ע"א) הכי', ['Ketubot 5a'], [('דף ה\' ע"א', 'Ketubot 5a')]),
            # A writer owns the address: not the Gemara of either tractate.
            ('ופירש רש"י בכתובות (דף ה\' ע"א) הכי', ['Yevamot 5a'], []),
            # "בשבת" may be the day: without a quotation's proof nothing is linked.
            ('ואסור לעשות כן בשבת (דף ה\' ע"א) הכי', ['Yevamot 5a'], []),
            # A chapter's own name is no such word.
            ('כההיא דפרק מפנין (דף קכ"ח ע"א) הכי', ['Yevamot 5a'], [('דפרק מפנין (דף קכ"ח ע"א)', 'Shabbat 128a')]),
        ):
            with self.subTest(text=text, refs=refs):
                anchor = text[text.index('(') + 1:text.index(')')]
                self.assertEqual(self.links(text, ner=[(anchor, [('NUMBERED', anchor)], refs)]), expected)
        # Words that both pages hold leave it where it is printed; words of the record's page alone keep that one.
        read = lambda title: NS(index=NS(title=title.rpartition(' ')[0]), normal=lambda: title)
        for held, expected in ((('Berakhot 2a', 'Taanit 2a'), 'Taanit 2a'), (('Taanit 2a',), 'Taanit 2a'), (('Berakhot 2a',), 'keep')):
            with self.subTest(held=held), mock.patch.object(lb, '_qe_holds_run', lambda _t, ref: ref.normal() in held), \
                    mock.patch.object(lb, '_record_tractates', lambda *_a: ('Berakhot',)):
                found = lb.printed_tractate_decision('x', (0, 1, 0, 'Taanit', read('Taanit 2a'), False), 'Berakhot 2a', read)
                self.assertEqual(found if found == 'keep' else found.normal(), expected)
        # A commentary on the printed tractate is its own reading.
        rashi = 'Rashi on Ketubot 5a'
        self.assertEqual(lb.printed_tractate_decision(
            'x', (0, 1, 0, 'Ketubot', None, True), rashi,
            lambda text: NS(index=NS(title=rashi, categories=['Talmud'], dependence='Commentary',
                                     base_text_titles=['Ketubot']))), 'keep')

    def test_a_name_that_can_only_be_the_tractates_needs_no_quotation(self):
        # "בשבת" may be the day; "במס' שבת" and a chapter of Shabbat may not.
        parts = [('NUMBERED', 'דף ה\' ע"א')]
        for text, expected in (
            ('ואסור לעשות כן בשבת (דף ה\' ע"א) הכי', []),
            ('ואסור לעשות כן במס\' שבת (דף ה\' ע"א) הכי', 'Shabbat 5a'),
            ('ואסור לעשות כן במסכת שבת (דף ה\' ע"א) הכי', 'Shabbat 5a'),
        ):
            with self.subTest(text=text):
                links = self.links(text, ner=[('דף ה\' ע"א', parts, ['Yevamot 5a'])])
                self.assertEqual([target for _, target in links], [expected] if expected else [])
        text = 'ואמרינן בפרק מפנין (דף קכ"ח) הכי'
        links = self.links(text, ner=[('דף קכ"ח', [('NUMBERED', 'דף קכ"ח')], ['Yevamot 120'])])
        self.assertEqual([target for _, target in links], ['Shabbat 128'])

    def test_a_section_heading_of_another_work_owns_the_bracket(self):
        # Under a recurring "תלמוד ירושלמי" heading the daf bracket is not the Bavli,
        # neither as a rebuilt address nor as a record moved to the printed tractate.
        def factory(name):
            return NS(name=name) if name.startswith('Jerusalem Talmud ') else DafRef(name)

        parts = [('NUMBERED', 'דף ה\' ע"א')]
        for text, ner, expected in (
            ('כדאמרינן בברכות (דף נא.) טרוקו גלי', [], [('בברכות (דף נא.)', 'Berakhot 51a')]),
            ('והכי אמרינן ובכתובות (דף ה\' ע"א) הכי', [('דף ה\' ע"א', parts, ['Yevamot 5a'])],
             [('ובכתובות (דף ה\' ע"א)', 'Ketubot 5a')]),
        ):
            cits = [citation(text, anchor, p, [DafRef(r) for r in refs]) for anchor, p, refs in ner]
            linker = NS(bulk_link=lambda *_a, _c=cits, **_k: [NS(resolved_refs=_c)])
            units = text.encode('utf-16-le')
            for label, want in ((None, expected), ('תלמוד ירושלמי', [])):
                with self.subTest(text=text, label=label):
                    records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'x'), [(5, text, None)],
                                               lambda *_: None, context_ref_factory=factory,
                                               heading_labels={5: label} if label else {})[0]
                    self.assertEqual([(units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref)
                                      for r in records], want)

    def test_rebuilt_address_stays_out_of_the_ibid_history(self):
        ibid = NS(resolve=lambda _linker, invoke: invoke(), last_emitted_ref=None,
                  previous_citation=None, recovered_citation=None)
        cits = []
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'x'), [(5, 'כדאמרינן בברכות (דף נא.)', None)],
                                   lambda *_: None, context_ref_factory=DafRef, ibid_context=ibid)[0]
        self.assertEqual([r.target_ref for r in records], ['Berakhot 51a'])
        self.assertIsNone(ibid.last_emitted_ref)

    def quoted(self, text, title='אחיעזר חלק ג'):
        """cites() when the words beside the bracket are found on the printed daf."""
        with mock.patch.object(lb, '_paren_daf_quoted', return_value=True):
            return self.cites(text, title)

    def test_a_doubtful_lead_needs_a_quotation_from_the_daf(self):
        for text, title, expected in (
            ('אנא סוטה (מ"ט א\'). והיוחסין', '', [('סוטה (מ"ט א\')', 'Sotah 49a')]),
            ('שנק"ט בכתובות (דף ז.) ע"ש', '', [('בכתובות (דף ז.)', 'Ketubot 7a')]),
            ('כדאיתא בפ"ב דברכות (דף ה.) הכי', '', [('דברכות (דף ה.)', 'Berakhot 5a')]),
            ('ואמרינן בפרק מפנין (דף קל) הכי', '', [('בפרק מפנין (דף קל)', 'Shabbat 130')]),
            ('ובשבת ובכתובות (דף ז.) ע"ש', '', [('ובכתובות (דף ז.)', 'Ketubot 7a')]),
            ('כדאמרינן בברכות (דף נא.) טרוקו', 'נמוקי יוסף על בבא קמא', [('בברכות (דף נא.)', 'Berakhot 51a')]),
            ('כדאמרינן בברכות (דף נא.) טרוקו', 'פני משה על תלמוד ירושלמי ברכות',
             [('בברכות (דף נא.)', 'Berakhot 51a')]),
            ('עבש"ס כתובות (דף ז.) הכי', '', [('כתובות (דף ז.)', 'Ketubot 7a')]),
            ('לשיטת הפוסקים מסוגיא דכתובות (כא) הכי', '', [('דכתובות (כא)', 'Ketubot 21')]),
            ('ויש בכתובות (כא) הכי', '', [('בכתובות (כא)', 'Ketubot 21')]),
            ('מתני\' פ"ק דקדושין (כ"ט א\'):', '', [('דקדושין (כ"ט א\')', 'Kiddushin 29a')]),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text, title), [])
                self.assertEqual(self.quoted(text, title), expected)

    def test_a_quotation_never_accepts_a_writers_place(self):
        for text in (
            'ופירש רש"י בכתובות (דף כ"א) והר"ש', 'וכתב החת"ס בכתובות (דף ז.) ע"ש', 'וכתב הפ"י בכתובות (דף ז.) ע"ש',
            'ובחידושי לכתובות (דף ז.) ע"ש', 'ועיין בכתובות (דף ז.) ד"ה אלא', 'ומדברי הט״א בכתובות (דף ז.) ע"ש',
            'חולקים אותו, עברא"ש כתובות (דף ז.) דכתב', 'ועי\' עבח"מ בכתובות (דף ז.) הכי',
            'דהנה בכפות תמרים בכתובות (דף ז.) נסתפק', 'וכן נקטו ה<b>בכור שור</b> בכתובות [דף ז]',
            'פשיט ליה להרב בעל מנחת אהרן בכתובות (ז ב)', 'עי\' בתורת חיים כתובות [ז ע"א]',
            'אינן נפסלין קודם שיפתחו וכ"כ בכתובות (דף ז.) ועיין', 'מטהר. עי\' מ"ש בכתובות (ז ע"ב), שהארכתי',
            'דברי תוס\' שם ע"ש, וער"ן כתובות (דף ז.) על', 'להחמיר ע"ע וכ"כ נמי באלפס במסכת כתובות [ד\' ס"ו] גבי',
            'מהש"ס בכתובות <sup class="footnote-marker">(ס)</sup> דף',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.quoted(text), [])

    def test_the_quotation_is_read_from_the_printed_daf(self):
        text = 'אנא סוטה (מ"ט א\') חורבה דליתבה עופות מנקרין'
        for words, expected in (('חורבה דליתבה עופות מנקרין בה', [('סוטה (מ"ט א\')', 'Sotah 49a')]),
                                ('דברים אחרים לגמרי נאמרו כאן', [])):
            with self.subTest(words=words), mock.patch.object(
                    lb, 'quote_target_segments', return_value=[('Sotah 49a:1', lb._qe_segment_words(words))]):
                lb._QE_TARGET_CACHE.clear()
                self.addCleanup(lb._QE_TARGET_CACHE.clear)
                self.assertEqual(self.cites(text), expected)
                self.assertEqual(self.links(text), expected)

    def test_a_bare_number_above_every_chapter_count(self):
        for text, expected in (
            ('כדאיתא בכתובות (נ"ט) הכי', [('בכתובות (נ"ט)', 'Ketubot 59')]),
            ('כדאיתא בכתובות (נ״ט) הכי', [('בכתובות (נ״ט)', 'Ketubot 59')]),
            ('כדאיתא בכתובות  [נט] הכי', [('בכתובות  [נט]', 'Ketubot 59')]),
            ('כדאיתא בכתובות <small>(נט א)</small> הכי', [('בכתובות <small>(נט א)', 'Ketubot 59a')]),
            ('כדאיתא בכתובות (דף נט א) הכי', [('בכתובות (דף נט א)', 'Ketubot 59a')]),
            ('כדאיתא בכתובות (כא) הכי', []),  # may be a chapter or a note
            ('ואסור לטלטל בשבת (נט) הכי', []),  # "בשבת" may be the day
            ('כדאיתא בכתובות (נט) הכי (ס) ועוד', []),  # a run of note markers
            ('כדאיתא בכתובות (ד ב) הכי', []),
            ('ובדמ"י בכתובות (נ"ט) הכי', []),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), expected)
        # "[פ"ב]": the second chapter or daf 82; an amud, a page word or the line's habit settles it.
        for text, expected in (
            ('כך פשוט בסנהדרין [פ"ב] ואם', []),
            ('כך פשוט בסנהדרין (פ״ב) ואם', []),
            ('כך פשוט בסנהדרין (פ"ב א\') ואם', [('בסנהדרין (פ"ב א\')', 'Sanhedrin 82a')]),
            ('כך פשוט בסנהדרין (דף פ"ב) ואם', [('בסנהדרין (דף פ"ב)', 'Sanhedrin 82')]),
            ('כמבואר בכתובות (ק"ה) ובסנהדרין (פ"ב) ואם', [
                ('בכתובות (ק"ה)', 'Ketubot 105'), ('ובסנהדרין (פ"ב)', 'Sanhedrin 82')]),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), expected)

    def test_the_words_that_place_an_unprefixed_tractate(self):
        for text, expected in (
            ('ואין לזה ענין ממה שאמר רבא מכות (ו.) והוא', [('מכות (ו.)', 'Makkot 6a')]),
            ('וכן הוא לר\' מאיר מכות (דף ד) הוא אזהרה', [('מכות (דף ד)', 'Makkot 4')]),
            ('דעת החיים מאיר מכות (דף ד) הוא אזהרה', []),
            ('כמו שמחלק בש"ס דילן גיטין (דף כ\') שלחו', [('גיטין (דף כ\')', 'Gittin 20')]),
            ('ומפרשינן בשחיטת חולין [כ"ד:] תוכו', [('חולין [כ"ד:]', 'Chullin 24b')]),
            ('ממה שאמרו בראשון של כתובות [דף י\' ע"ב] הכי', [('כתובות [דף י\' ע"ב]', 'Ketubot 10b')]),
            ('ממה שאמרו בשני של כתובות [דף י\' ע"ב] הכי', []),  # the second chapter starts later
            ('ובידו האחת של כתובות [דף י\' ע"ב] הכי', []),
            ('כמבואר יבמות (דף ל.), גיטין (דף ה:), סוטה (ט.)', [
                ('יבמות (דף ל.)', 'Yevamot 30a'), ('גיטין (דף ה:)', 'Gittin 5b'), ('סוטה (ט.)', 'Sotah 9a')]),
            ('רש"י יבמות (דף ל.), גיטין (דף ה:)', []),
            ('ולד טרפה חשיב חולין (נח ע"א) דאמר רבא הכי', [('חולין (נח ע"א)', 'Chullin 58a')]),
            ('ועיין בהפלאה כתובות (דף ז) דאמר רבא הכי', []),  # a book on the tractate
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), expected)

    def test_the_talmuds_own_voice_frees_the_address_from_a_writer_before_it(self):
        self.assertEqual(self.cites('הקשו התוס\' מהא דתנן בכתובות (דף ז.) ע"ש'), [('בכתובות (דף ז.)', 'Ketubot 7a')])
        self.assertEqual(self.cites('כדתנן ופירש רש"י בכתובות (דף ז.) ע"ש'), [])
        self.assertEqual(self.cites('ובדמ"י איתא בגמ\' בכתובות (דף ז.) ע"ש'), [('בכתובות (דף ז.)', 'Ketubot 7a')])

    def test_the_spellings_of_a_chapter_number(self):
        for text in ('כדמוכח בפירקא קמא דכתובות (דף ה.) הכי', 'כדאיתא בהדיא בריש פירקא דכתובות (דף ה.) הכי', 'הוא גופיה קא דריש בפירקא קמא דכתובות (דף ה.) הכי',
                     'חזר ולקח מבעלים הראשונים בפ"ק דכתובות (דף ה.) הכי',
                     'כדמוכח בפרקא קמא דכתובות (דף ה.) הכי',
                     'כדמוכח [ב]פ"ק דכתובות (דף ה.) הכי', 'כדמוכח ההוא דכתובות (דף ה.) הכי',
                     'כדמוכח בעובדא דכתובות (דף ה.) הכי'):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), [('דכתובות (דף ה.)', 'Ketubot 5a')])
        self.assertEqual(self.cites('כדמוכח בטרקלין דכתובות (דף ה.) הכי'), [])

    def test_a_chapter_name_shared_shortened_or_without_its_word(self):
        table = {
            'הזורק': {('Shabbat', 1)}, 'הזורק גט': {('Ketubot', 0)}, 'אלו דברים': {('Shabbat', 1), ('Ketubot', 0)},
            'מפנין': {('Shabbat', 1)}, 'השולח': {('Shabbat', 1)}, 'השליח שעשה': {('Ketubot', 0)},
            'שואל': {('Shabbat', 1)}, 'השואל': {('Ketubot', 0)}, 'כל הכלים': {('Shabbat', 1)}, 'במה מדליקין': {('Ketubot', 0)}}
        with mock.patch.object(lb, '_paren_chapter_table', return_value=table):
            for text, expected in (
                ('ותנן בפרק הזורק (דף קכ"ז:) הכי', [('בפרק הזורק (דף קכ"ז:)', 'Shabbat 127b')]),
                ('ותנן בפרק הזורק (דף ז:) הכי', [('בפרק הזורק (דף ז:)', 'Ketubot 7b')]),
                ('ותנן בפרק  הזורק <small>[דף ז:]</small> הכי', [('בפרק  הזורק <small>[דף ז:]', 'Ketubot 7b')]),
                ('ותנן בפ\' אלו דברים (דף ז:) הכי', [('בפ\' אלו דברים (דף ז:)', 'Ketubot 7b')]),
                ('ותנן בפ\' אלו דברים (דף ק:) הכי', []),  # neither chapter holds it
                ('ותנן בפ\' ב"מ (דף ז:) הכי', []),  # an acronym needs a quotation
                ('ותנן במפנין (דף קכ"ז:) הכי', [('במפנין (דף קכ"ז:)', 'Shabbat 127b')]),
                ('ותנן בכל הכלים (דף קכ"ז:) הכי', [('בכל הכלים (דף קכ"ז:)', 'Shabbat 127b')]),
                ('ותנן בכל הבתים (דף קכ"ז:) הכי', []),
                ('כדפסק הרב בפרק השולח (דף ז:) דדינא', []),  # another chapter's exact name
                ('ותנן בפרק המפנין (דף קכ"ז:) הכי', [('בפרק המפנין (דף קכ"ז:)', 'Shabbat 127b')]),
                ('ותנן בפרק השואל (דף קכ"ז:) הכי', [('בפרק השואל (דף קכ"ז:)', 'Shabbat 127b')]),
                ('ותנן בפרק שואל (דף ז:) הכי', []),  # "השואל", another tractate's chapter
                ('ותנן בפרק השליח (דף ז:) הכי', [('בפרק השליח (דף ז:)', 'Ketubot 7b')]),
                ('ותנן במפנין (קכ"ז) הכי', []),  # no page word and no amud
                ('ופירש רש"י במפנין (דף קכ"ז:) הכי', []),
                ('ותנן במפנין, (דף קכ"ז:) הכי', []),
            ):
                with self.subTest(text=text):
                    self.assertEqual(self.cites(text), expected)
            # The tractate and the chapter are both tried: the quotation decides.
            for proven, expected in (('Ketubot', ('בפ\' ב"מ (דף ז:)', 'Ketubot 7b')),
                                     ('Bava Metzia', ('ב"מ (דף ז:)', 'Bava Metzia 7b'))):
                with self.subTest(proven=proven), mock.patch.object(
                        lb, '_paren_daf_quoted', side_effect=lambda _c, _s, _e, ref, _stop, p=proven: ref.index.title == p):
                    self.assertEqual(self.cites('ותנן בפ\' ב"מ (דף ז:) הכי'), [expected])

    def test_the_mishnah_is_cited_by_its_place_in_the_gemara(self):
        for text, expected in (
            ('וכהן גדול אוכל. משנה סוטה (דף י"ד) שכ"ג', [('סוטה (דף י"ד)', 'Sotah 14')]),
            ('ומשנה שלימה היא בגיטין (ע"ו:) אם', [('בגיטין (ע"ו:)', 'Gittin 76b')]),
            ('דשנינו במתניתין דשבת (דף ס"ד) מהא', [('דשבת (דף ס"ד)', 'Shabbat 64')]),
            ('ועיין כסף משנה סוטה (דף י"ד) שכתב', []),  # a work on the Rambam
            ('ועיין משנה ראשונה סוטה (דף י"ד) שכתב', []),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), expected)

    def test_the_tractate_before_a_chapter_name_chooses_the_chapter(self):
        # "המביא" is in Shabbat 129b-135b and in Ketubot 16a-30b of this fixture.
        for text, expected in (
            ('כדאיתא בכתובות פרק המביא (דף כ.) גבי', [('פרק המביא (דף כ.)', 'Ketubot 20a')]),
            ('כדאיתא בשבת בפ\' המביא (דף ק"ל) גבי', [('בפ\' המביא (דף ק"ל)', 'Shabbat 130')]),
            ('כדאיתא בכתובות פרק המביא (דף ק"ל) גבי', []),  # not a daf of Ketubot's chapter
            ('כדאיתא בכתובות פרק מפנין (דף קכ"ח) גבי', []),  # Shabbat's chapter
        ):
            with self.subTest(text=text):
                self.assertEqual(self.cites(text), expected)

    def test_a_series_of_commentaries_owns_the_address(self):
        text = 'וכמ"ש בזרע הארץ במס\' כתובות [טז:] דכל'  # a work only Sefaria's library names
        self.assertEqual(self.cites(text), [('במס\' כתובות [טז:]', 'Ketubot 16b')])
        index = NS(title='Zera HaAretz on Ketubot', dependence='Commentary', base_text_titles=['Ketubot'], categories=['Talmud'],
                   collective_title=None, nodes=NS(get_titles=lambda lang: ['זרע הארץ על כתובות', 'בדק הבית על תורת הבית']))
        model = types.ModuleType('sefaria.model')
        model.library, model.Term = NS(all_index_records=lambda: [index]), None
        lb._pa_commentaries.cache_clear()
        self.addCleanup(lb._pa_commentaries.cache_clear)
        with mock.patch.dict(sys.modules, {'sefaria': types.ModuleType('sefaria'), 'sefaria.model': model}):
            for case, expected in (
                (text, []),
                ('וכמ"ש בפני יהושע במס\' כתובות [טז:] דכל', []),
                ('עיין הפני יהושע בכתובות (דף ז.) דכל', []),
                ('כמ"ש בשער המלך בכתובות (דף ז.) דכל', []),
                ('כמ"ש בפני יהושע בפרק קמא דכתובות (דף ז.) דכל', []),
                ('שראיתי בפני יהושע על מסכת הנ"ל בפרק קמא דכתובות (דף ז.) דכל', []),
                ('להזיקו על שלקח ממנו עי\' בפני יהושע כתובות [טז ע"א] דכל', []),
                ('קושית הפני יהושע דבכתובות (דף ז.) דכל', [('דבכתובות (דף ז.)', 'Ketubot 7a')]),
                ('פרה קדשי בדק הבית בפ"ק דכתובות (דף ז.) דכל', [('דכתובות (דף ז.)', 'Ketubot 7a')]),
                ('כתבו בפני רבים בכתובות (דף ז.) דכל', []),
                ('כמבואר בפני יהושע מהא דאמרינן בכתובות (דף ז.) דכל', [('בכתובות (דף ז.)', 'Ketubot 7a')]),
                ('כמבואר בפני הבית בכתובות (דף ז.) דכל', [('בכתובות (דף ז.)', 'Ketubot 7a')]),
            ):
                with self.subTest(case=case):
                    self.assertEqual(self.cites(case), expected)

    def test_an_ambiguous_ner_citation_does_not_block(self):
        text = 'כדאמרינן בברכות (דף נא.) טרוקו'
        anchor, parts = 'בברכות (דף נא.', [('NAMED', 'בברכות'), ('NUMBERED', 'דף נא.')]
        cit = citation(text, anchor, parts, [DafRef('Berakhot 51a')])
        for ambiguous, failed, blocks in ((False, False, True), (True, False, False), (False, True, False)):
            cit.is_ambiguous, cit.resolution_failed = ambiguous, failed
            self.assertEqual(bool(lb.paren_daf_blocking_spans([cit])), blocks)

    def test_odd_input_never_raises(self):
        for text in ('', '(דף ז.)', '[ז.', 'בכתובות (', 'בכתובות (דף )', 'בפרק (דף ז.)', '" (דף ז.)', 'ב (דף ז.)',
                     'של כתובות (דף ז.)', 'בפ\' " (דף ז.)', '&nbsp;(נט)', '<b>(דף ז.)</b>', 'בכתובות (דף ז.]',
                     'ב"  (דף ז.)', "ב' (דף ז.)", '\n(דף ז.)\n', 'ערבי פסחים (דף ז.)', '[ב] [ג] (דף ז.)'):
            with self.subTest(text=text):
                self.cites(text)
                self.quoted(text)

    def test_perturbation_keeps_the_target(self):
        for before, after in (('', ''), ('והנה זה דבר אחר לגמרי. ', ''), ('', ' ועוד דבר אחר לגמרי.')):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.cites(before + 'כדאמרינן בברכות (דף נא.) טרוקו' + after),
                                 [('בברכות (דף נא.)', 'Berakhot 51a')])


# Sefaria raises its InputError for an address a tractate lacks ("Ketubot 122a").
InputError = type('InputError', (ValueError,), {})


class CommentaryRef:
    """"Rashi on Yevamot 6a": a commentary on a Bavli amud."""

    def __init__(self, text):
        found = re.fullmatch(r'(Rashi) on (.+)', text)
        if found is None:
            raise ValueError(text)
        base = DafRef(found[2])
        self.index = NS(title=f'{found[1]} on {base.index.title}', categories=['Talmud', 'Bavli', 'Commentary'],
                        dependence='Commentary', base_text_titles=[base.index.title])
        self.sections, self.toSections, self.value = base.sections, base.toSections, f'{found[1]} on {base.value}'

    def normal(self):
        return self.value

    def is_talmud(self):
        return True

    def is_empty(self):
        return False

    def is_range(self):
        return False


def sefaria_daf(text):
    try:
        return CommentaryRef(text) if text.startswith('Rashi on ') else DafRef(text)
    except ValueError as error:
        raise InputError(text) from error


class PrintedTractateHistoryTest(unittest.TestCase):
    """A record a printed tractate corrects is the "שם" antecedent in that tractate (PR #31 review 3)."""

    setUp = ParenDafTest.setUp
    FIRST = 'והכי אמרינן ובכתובות (דף ה\' ע"א) הכי'

    @staticmethod
    def daf(text, anchor, refs, ibid=False):
        parts = ([('IBID', 'שם'), ('NUMBERED', anchor.split(' ', 1)[1])] if ibid
                 else [('NUMBERED', anchor)])
        return citation(text, anchor, parts, [DafRef(r) for r in refs], failed=not refs)

    @staticmethod
    def linker(lines, docs):
        by_text = {text: NS(resolved_refs=refs) for text, refs in zip(lines, docs)}
        resolver = NS(_ibid_history=NS(last_refs=[]), reset_ibid_history=lambda: None)
        return NS(_ref_resolver=resolver, bulk_link=lambda texts, **_k: [by_text[t] for t in texts])

    def book(self, lines, docs, size=100):
        rows = [(i, text, None) for i, text in enumerate(lines)]
        with mock.patch.object(lb, 'BATCH_LINES', size):
            records = lb.process_book(self.linker(lines, docs), lb.BookKey('DictaToOtzaria', 'ספר'), rows,
                                      self.fail, lambda: None, context_ref_factory=sefaria_daf)[0]
        return [(r.line_index, r.target_ref) for r in records]

    def assert_book(self, lines, docs, expected):
        """Every batch cut, and every resume from a checkpoint, links as one batch."""
        for size in (100, *range(1, len(lines))):
            self.assertEqual(self.book(lines, docs, size), expected, (lines, size))
        rows = [(i, text, None) for i, text in enumerate(lines)]
        linker, book = self.linker(lines, docs), lb.BookKey('DictaToOtzaria', 'ספר')
        headings = lb.heading_line_indices(rows)
        for cut in range(1, len(rows)):
            first = lb.IbidContext()
            head = lb.process_batch(linker, book, rows[:cut], self.fail, context_ref_factory=sefaria_daf,
                                    ibid_context=first, heading_lines=headings)[0]
            resumed = lb.IbidContext()
            resumed.restore_state(first.state(book, 0, rows[:cut], 'd' * 64), sefaria_daf, book, 0, rows[:cut], 'd' * 64)
            tail = lb.process_batch(linker, book, rows[cut:], self.fail, context_ref_factory=sefaria_daf,
                                    ibid_context=resumed, heading_lines=headings)[0]
            self.assertEqual([(r.line_index, r.target_ref) for r in head + tail], expected, (lines, cut))

    def chain(self, *rest, read='Yevamot'):
        """The printed-tractate line, then "שם" lines; Sefaria reads all of them in ``read``."""
        lines = [self.FIRST] + [f'ועוד שם (שם {address})' for address, _ in rest]
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', [f'{read} 5a'])]] + [
            [self.daf(line, f'שם {address}', [f'{read} {daf}'], ibid=True)]
            for line, (address, daf) in zip(lines[1:], rest)]
        return lines, docs

    def test_every_print_of_a_side_is_governed_by_the_tractate(self):
        """"(דף ה עמוד א)" and "(ה ע''א)" are "(דף ה' ע"א)"."""
        for address in ('דף ה עמוד א', "דף ה' עמוד א'", 'דף ה, עמוד א', "ה ע''א", 'ה ע׳׳א'):
            line = f'והכי אמרינן ובכתובות ({address}) הכי'
            for read in ([], ['Yevamot 5a'], ['Ketubot 5a']):
                with self.subTest(address=address, read=read):
                    self.assertEqual(self.book([line], [[self.daf(line, address, read)]] if read else [[]]), [(0, 'Ketubot 5a')])
        # Which page "(ד' ע"ב)" is stays in doubt, but not whose; "(דף ד עמוד ב)" is 4b.
        line = 'והכי אמרינן ובכתובות (ד\' ע"ב) הכי'
        self.assertEqual(self.book([line], [[self.daf(line, 'ד\' ע"ב', ['Yevamot 4b'])]]), [])
        self.assertEqual(self.book([line], [[self.daf(line, 'ד\' ע"ב', ['Ketubot 4b'])]]), [(0, 'Ketubot 4b')])
        line = 'והכי אמרינן ובכתובות (ד עמוד ב) הכי'
        self.assertEqual(self.book([line], [[]]), [(0, 'Ketubot 4b')])

    def test_a_shem_after_the_corrected_record_continues_the_printed_tractate(self):
        # Codex's reproduction: on the next line, and on the same line.
        self.assert_book(*self.chain(('ו\' ע"א', '6a')), [(0, 'Ketubot 5a'), (1, 'Ketubot 6a')])
        line = self.FIRST + ' ועוד שם (שם ו\' ע"א)'
        docs = [[self.daf(line, 'דף ה\' ע"א', ['Yevamot 5a']), self.daf(line, 'שם ו\' ע"א', ['Yevamot 6a'], True)]]
        self.assertEqual(self.book([line], docs), [(0, 'Ketubot 5a'), (0, 'Ketubot 6a')])
        # A bare "(דף ו' ע"א)" right after "התם"/"שם" points back to it as a "שם" does.
        for lead in ('והתם', 'ללמדו שם'):
            lines = [self.FIRST, f'ועוד אמרו בזה {lead} (דף ו\' ע"א)']
            docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])],
                    [self.daf(lines[1], 'דף ו\' ע"א', ['Yevamot 6a'])]]
            self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Ketubot 6a')])
        # A chain of them, each read in the printed tractate.
        self.assert_book(*self.chain(('ו\' ע"א', '6a'), ('ז\' ע"ב', '7b')),
                         [(0, 'Ketubot 5a'), (1, 'Ketubot 6a'), (2, 'Ketubot 7b')])

    def test_a_corrected_record_is_not_what_the_resolver_saw(self):
        """Another record inside the printed site leaves the corrected one its own span. The pass over "(שם)" gets
        the printed tractate, and that the resolver's history holds another."""
        seen = []

        def ibid(content, marks, place, *_, **__):
            seen.extend(marks)
            return [], [], place
        docs = [[self.daf(self.FIRST, 'ובכתובות', ['Ketubot 50']), self.daf(self.FIRST, 'דף ה\' ע"א', ['Yevamot 5a'])]]
        with mock.patch.object(lb, 'printed_ibid_citations', side_effect=ibid):
            self.assertEqual(self.book([self.FIRST], docs), [(0, 'Ketubot 50'), (0, 'Ketubot 5a')])
        mark = next(mark for mark in seen if mark.ref.normal() == 'Ketubot 5a')
        self.assertEqual(self.FIRST[mark.start:mark.end], 'דף ה\' ע"א')
        self.assertFalse(mark.seen)

    def test_a_non_citation_between_keeps_the_correction(self):
        # "(לך) [לי]" is transparent to the "שם" history, the correction with it.
        line = self.FIRST + ' ואמר (לך) [לי] בזה'
        lines = [line, 'ועוד שם (שם ו\' ע"א)']
        docs = [[self.daf(line, 'דף ה\' ע"א', ['Yevamot 5a']),
                 citation(line, 'לך', [('NAMED', 'לך')], [DafRef('Yevamot 50')])],
                [self.daf(lines[1], 'שם ו\' ע"א', ['Yevamot 6a'], True)]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Ketubot 6a')])

    def test_a_commentator_on_the_shem_follows_the_printed_tractate(self):
        # "רש"י שם (דף ו' ע"א)" read by Sefaria's history as Rashi on the refuted Yevamot.
        aliases = {'Yevamot': frozenset({'יבמות', 'מסכת יבמות'})}
        mock.patch.object(lb, '_index_he_aliases', lambda title: aliases.get(title, frozenset())).start()
        mock.patch.object(lb, '_prefix_stripped_names', lambda name: [name[i:] for i in (1, 2) if len(name) > i]).start()
        lb._TARGET_TEXT_CACHE.clear()
        for text, parts, expected in (
            ('ועיין רש"י שם (דף ו\' ע"א)', [('NAMED', 'רש"י'), ('IBID', 'שם')], 'Rashi on Ketubot 6a'),
            # Control: the refuted tractate printed again names its own Rashi.
            ('ועיין רש"י ביבמות (דף ו\' ע"א)', [('NAMED', 'רש"י'), ('NAMED', 'ביבמות')], 'Rashi on Yevamot 6a'),
        ):
            lines = [self.FIRST, text]
            anchor = text[text.index('רש"י'):text.index(')')]
            rashi = citation(text, anchor, parts + [('NUMBERED', 'דף ו\' ע"א')],
                             [CommentaryRef('Rashi on Yevamot 6a')])
            docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])], [rashi]]
            with self.subTest(text=text):
                self.assertEqual(self.book(lines, docs), [(0, 'Ketubot 5a'), (1, expected)])

    def test_a_failed_entity_inside_the_quotation_does_not_cut_it(self):
        # The quotation after the site runs to the next resolved citation, not to a
        # failed NER entity ("רבא") inside it.
        def evidence(tokens, ref, **_):
            found = any(t and 'טרוקו' in t[0] for t in tokens) and ref.normal().startswith('Shabbat')
            return NS(proves=found, score=5 if found else 0, flipped=False)
        mock.patch.object(lb, 'quote_evidence', evidence).start()
        mock.patch.object(lb, '_qe_holds_run', lambda tokens, ref: evidence(tokens, ref).proves).start()
        text = 'ואסור לעשות כן בשבת (דף ה\' ע"א) ואמר רבא טרוקו גלי'
        site = [self.daf(text, 'דף ה\' ע"א', ['Yevamot 5a'])]
        expected = [(0, 'Shabbat 5a')]
        self.assertEqual(self.book([text], [site]), expected)
        failed = citation(text, 'רבא', [('NAMED', 'רבא')], [], failed=True)
        self.assertEqual(self.book([text], [site + [failed]]), expected)
        # Control: a resolved citation there ends the quotation before "טרוקו".
        resolved = citation(text, 'רבא', [('NAMED', 'רבא')], [DafRef('Yevamot 60a')])
        self.assertNotIn((0, 'Shabbat 5a'), self.book([text], [site + [resolved]]))

    def test_controls_where_nothing_was_corrected(self):
        # Sefaria read the printed tractate itself.
        self.assert_book(*self.chain(('ו\' ע"א', '6a'), read='Ketubot'), [(0, 'Ketubot 5a'), (1, 'Ketubot 6a')])
        # A citation in between names its own tractate: the "שם" after it is that one's.
        lines = [self.FIRST, 'ועיין ביבמות (דף ח\' ע"א) הכי', 'ועוד שם (שם ט\' ע"א)']
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])],
                [self.daf(lines[1], 'דף ח\' ע"א', ['Yevamot 8a'])],
                [self.daf(lines[2], 'שם ט\' ע"א', ['Yevamot 9a'], True)]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Yevamot 8a'), (2, 'Yevamot 9a')])
        # The refuted tractate printed at the next citation itself governs it.
        lines = [self.FIRST, 'ועיין ביבמות (דף ו\' ע"א) הכי']
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])],
                [self.daf(lines[1], 'דף ו\' ע"א', ['Yevamot 6a'])]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Yevamot 6a')])

    def test_an_address_the_printed_tractate_lacks_is_not_linked(self):
        # Ketubot ends at daf 112: "שם קכ"ב ע"א" is neither Ketubot nor the refuted Yevamot.
        self.assert_book(*self.chain(('קכ"ב ע"א', '122a')), [(0, 'Ketubot 5a')])
        # A bare daf without "שם" that the printed tractate lacks is the writer's own
        # tractate again, as Sefaria read it ("בזבחים בפרק דם חטאת [צ"ד ע"ב] ...
        # כדאמרינן [קנ"ב ע"א]" in a Shabbat compilation).
        lines = [self.FIRST, 'ועוד אמרו שם בזה [קכ"ב ע"א] הכי']
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])],
                [self.daf(lines[1], 'קכ"ב ע"א', ['Yevamot 122a'])]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Yevamot 122a')])

    def test_a_bare_daf_without_a_back_reference_keeps_sefarias_reading(self):
        # PR #31 review 4: "שם קיום הדף אינו ראיה". The corrected tractate having daf 6a
        # proves nothing: "דהתנן [ל"ט ע"ב] לא ילעוס חטין" inside a Menachot correction is
        # Pesachim 39b, as Sefaria read it. Every batch cut and checkpoint agrees, and in
        # a book with no "שם" at all as well (requires_book_context).
        for text in ('ועוד אמרו בזה (דף ו\' ע"א)', 'ועוד אמרו שם בזה (דף ו\' ע"א)',
                     'וליתא דהתנן [ו\' ע"א] לא ילעוס חטין', 'ואמר בשם (דף ו\' ע"א)'):
            lines = [self.FIRST, text]
            anchor = 'ו\' ע"א' if '[' in text else 'דף ו\' ע"א'
            docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])], [self.daf(text, anchor, ['Yevamot 6a'])]]
            with self.subTest(text=text):
                self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (1, 'Yevamot 6a')])

    def test_the_quotation_still_judges_a_back_referenced_daf(self):
        # "והתם" makes the corrected tractate the reading; its own quotation (quote_sibling_ref)
        # may still prove another one, as for any untitled address.
        proven = []

        def sibling(tokens, rr, ref, factory):
            if ref.normal() == 'Ketubot 6a' and any(t and 'חלצה' in t[0] for t in tokens):
                proven.append(ref.normal())
                return factory('Yevamot 6a')
            return None
        mock.patch.object(lb, 'quote_sibling_ref', sibling).start()
        lines = [self.FIRST, 'ועוד והתם (דף ו\' ע"א) מצות חליצה']
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])], [self.daf(lines[1], 'דף ו\' ע"א', ['Yevamot 6a'])]]
        self.assertEqual(self.book(lines, docs), [(0, 'Ketubot 5a'), (1, 'Yevamot 6a')])
        self.assertEqual(proven, ['Ketubot 6a'])

    def test_a_refuted_reading_is_not_continued_even_without_a_correction(self):
        # "שם קכ"ב ע"א" is not in Ketubot and stays unlinked; the "שם" after it is not the
        # refuted Yevamot either.
        self.assert_book(*self.chain(('קכ"ב ע"א', '122a'), ('ו\' ע"א', '6a')), [(0, 'Ketubot 5a')])
        # "בשבת (דף ה' ע"א)" may be the day and is dropped: nothing continues Sefaria's Yevamot,
        # below a heading as well, until another citation.
        first = 'ואסור לעשות כן בשבת (דף ה\' ע"א) הכי'
        shem = 'ועוד שם (שם ו\' ע"א)'
        dropped, ibid = self.daf(first, 'דף ה\' ע"א', ['Yevamot 5a']), self.daf(shem, 'שם ו\' ע"א', ['Yevamot 6a'], True)
        self.assert_book([first, shem], [[dropped], [ibid]], [])
        self.assert_book([first, '<h4>מחבר אחר</h4>', shem], [[dropped], [], [ibid]], [])
        other = 'ועיין ביבמות (דף ח\' ע"א) הכי'
        self.assert_book([first, other, shem], [[dropped], [self.daf(other, 'דף ח\' ע"א', ['Yevamot 8a'])], [ibid]],
                         [(1, 'Yevamot 8a'), (2, 'Yevamot 6a')])

    def test_a_shems_own_quotation_proves_its_tractate_after_a_refuted_reading(self):
        # תשובות מהר"ם 974: "(ט"ו ע"ב)" read as Shabbat was dropped, and "(שם ט"ז ע"א) בהדי זה
        # חומר בשבועות מבנדרים" is Nedarim by its own words, not
        # a "שם" of the refuted tractate (Ketubot stands for it here).
        def sibling(tokens, rr, ref, factory):
            quoted = any(t and 'חומר' in t[0] for t in tokens)
            return factory(ref.normal().replace('Yevamot', 'Ketubot')) if quoted and 'Yevamot' in ref.normal() else None
        mock.patch.object(lb, 'quote_sibling_ref', sibling).start()
        lines = ['ואסור לעשות כן בשבת (דף ה\' ע"א) הכי', 'מדלא תני (שם ו\' ע"א) בהדי זה חומר בשבועות מבנדרים',
                 'ועוד שם (שם ז\' ע"א)']
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])], [self.daf(lines[1], 'שם ו\' ע"א', ['Yevamot 6a'], True)],
                [self.daf(lines[2], 'שם ז\' ע"א', ['Yevamot 7a'], True)]]
        self.assert_book(lines, docs, [(1, 'Ketubot 6a'), (2, 'Ketubot 7a')])
        # Control: words that prove nothing leave both unlinked.
        lines[1] = 'מדלא תני (שם ו\' ע"א) בהדי זה דבר אחר לגמרי'
        docs[1] = [self.daf(lines[1], 'שם ו\' ע"א', ['Yevamot 6a'], True)]
        self.assert_book(lines, docs, [])

    def test_a_shem_after_a_corrected_commentator_never_returns_to_the_refuted_tractate(self):
        aliases = {'Yevamot': frozenset({'יבמות', 'מסכת יבמות'})}
        mock.patch.object(lb, '_index_he_aliases', lambda title: aliases.get(title, frozenset())).start()
        mock.patch.object(lb, '_prefix_stripped_names', lambda name: [name[i:] for i in (1, 2) if len(name) > i]).start()
        lb._TARGET_TEXT_CACHE.clear()
        rashi, shem = 'ועיין רש"י שם (דף ו\' ע"א)', 'ועוד שם (שם ז\' ע"א)'
        docs = [[self.daf(self.FIRST, 'דף ה\' ע"א', ['Yevamot 5a'])],
                [citation(rashi, 'רש"י שם (דף ו\' ע"א', [('NAMED', 'רש"י'), ('IBID', 'שם'), ('NUMBERED', 'דף ו\' ע"א')],
                          [CommentaryRef('Rashi on Yevamot 6a')])],
                [self.daf(shem, 'שם ז\' ע"א', ['Yevamot 7a'], True)]]
        links = self.book([self.FIRST, rashi, shem], docs)
        self.assertEqual(links[:2], [(0, 'Ketubot 5a'), (1, 'Rashi on Ketubot 6a')])
        self.assertNotIn('Yevamot 7a', [target for _, target in links])

    def test_a_heading_ends_the_correction(self):
        # PR #31 review 4: another source's "שם" is not the corrected record's, whether the
        # heading is tagged or a plain "<work>:" line the book's headings make one.
        tagged = [self.FIRST, '<h4>מחבר אחר</h4>', 'ועוד שם (שם ו\' ע"א)']
        prefix = ['<h4>משנה תורה</h4>', 'דברים', '<h4>משנה תורה</h4>', 'דברים אחרים',
                  '<h4>משנה תורה</h4>', '<h4>ילקוט ראובני</h4>']
        plain = prefix + [self.FIRST, 'משנה תורה:', 'ועוד שם (שם ו\' ע"א)']
        self.assertIn(len(prefix) + 1, lb.heading_line_indices([(i, t, None) for i, t in enumerate(plain)]))
        for lines in (tagged, plain):
            first = lines.index(self.FIRST)
            docs = [[] for _ in lines]
            docs[first] = [self.daf(self.FIRST, 'דף ה\' ע"א', ['Yevamot 5a'])]
            docs[-1] = [self.daf(lines[-1], 'שם ו\' ע"א', ['Yevamot 6a'], True)]
            with self.subTest(heading=lines[first + 1]):
                # Sefaria's Yevamot "שם" is no longer read in Ketubot, nor kept (its work is not
                # the antecedent's): nothing is linked.
                self.assert_book(lines, docs, [(first, 'Ketubot 5a')])
        # Control: the same lines with no heading between them.
        self.assert_book(*self.chain(('ו\' ע"א', '6a')), [(0, 'Ketubot 5a'), (1, 'Ketubot 6a')])
        # After the heading, an explicit tractate opens a history of its own.
        lines = [self.FIRST, '<h4>מחבר אחר</h4>', 'ועיין ביבמות (דף ח\' ע"א)', 'ועוד שם (שם ט\' ע"א)']
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])], [],
                [self.daf(lines[2], 'דף ח\' ע"א', ['Yevamot 8a'])],
                [self.daf(lines[3], 'שם ט\' ע"א', ['Yevamot 9a'], True)]]
        self.assert_book(lines, docs, [(0, 'Ketubot 5a'), (2, 'Yevamot 8a'), (3, 'Yevamot 9a')])

    def test_the_shem_reads_what_it_prints_and_the_corrected_antecedent(self):
        # PR #31 review 4: Sefaria read the printed "דף ה' ע"א" as Yevamot 50a, wrong in
        # tractate AND daf. The "שם" after it never inherits the 50 Sefaria completed:
        # "שם" alone is the corrected Ketubot 5a, "שם ע"ב" its amud b, "שם ו' ע"א" daf 6a.
        aliases = {'Yevamot': frozenset({'יבמות'})}
        mock.patch.object(lb, '_index_he_aliases', lambda title: aliases.get(title, frozenset())).start()
        mock.patch.object(lb, '_prefix_stripped_names', lambda name: [name[1:]]).start()
        cases = (
            ('ועיין שם', [('IBID', 'שם')], 'Yevamot 50a', 'Ketubot 5a'),
            ('ועיין שם ע"ב', [('IBID', 'שם'), ('NUMBERED', 'ע"ב')], 'Yevamot 50b', 'Ketubot 5b'),
            ('ועיין שם ו\' ע"א', [('IBID', 'שם'), ('NUMBERED', 'ו\' ע"א')], 'Yevamot 60a', 'Ketubot 6a'),
            ('ועיין שם בד\' ו\' ע"א', [('IBID', 'שם'), ('NUMBERED', 'בד\' ו\' ע"א')], 'Yevamot 6a', 'Ketubot 6a'),
            ('ועיין שם בדף ו\' ע"א', [('IBID', 'שם'), ('NUMBERED', 'בדף ו\' ע"א')], 'Yevamot 6a', 'Ketubot 6a'),
            ('ועיין שם דף ע"ב', [('IBID', 'שם'), ('NUMBERED', 'דף ע"ב')], 'Yevamot 72', 'Ketubot 72'),
            # "ד' ע"ב" is daf 4b or daf 72: no reading.
            ('ועיין שם ד\' ע"ב', [('IBID', 'שם'), ('NUMBERED', 'ד\' ע"ב')], 'Yevamot 4b', None),
            ('ועיין רש"י שם', [('NAMED', 'רש"י'), ('IBID', 'שם')], 'Rashi on Yevamot 50a', 'Rashi on Ketubot 5a'),
            ('ועיין רש"י שם ע"ב', [('NAMED', 'רש"י'), ('IBID', 'שם'), ('NUMBERED', 'ע"ב')],
             'Rashi on Yevamot 50b', 'Rashi on Ketubot 5b'),
            # Typographic geresh and gershayim are the same address.
            ('ועיין שם ו’ ע”א', [('IBID', 'שם'), ('NUMBERED', 'ו’ ע”א')], 'Yevamot 60a', 'Ketubot 6a'),
            # "פ"ב" is a chapter, never daf 82: no reading.
            ('ועיין שם פ"ב', [('IBID', 'שם'), ('NUMBERED', 'פ"ב')], 'Yevamot 13', None),
            # A word that names no work or chapter ("בגמרא שם") leaves the "שם" to its antecedent;
            # a chapter of the refuted tractate ("שם בפרק החולץ") decides Sefaria's reading itself.
            ('ועיין בגמרא שם ו\' ע"א', [('NAMED', 'בגמרא'), ('IBID', 'שם'), ('NUMBERED', 'ו\' ע"א')],
             'Yevamot 60a', 'Ketubot 6a'),
            ('ועיין שם בפרק החולץ', [('IBID', 'שם'), ('NAMED', 'בפרק החולץ')], 'Yevamot 35b', 'Yevamot 35b'),
        )
        chapters = {'Yevamot': ((DafRef('Yevamot 35b'), {'החולץ', 'פרק החולץ'}),)}
        mock.patch.object(lb, '_book_chapters', lambda title: chapters.get(title, ())).start()
        for text, parts, upstream, expected in cases:
            lines = [self.FIRST, text]
            anchor = text[len('ועיין '):]
            docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 50a'])],
                    [citation(text, anchor, parts, [sefaria_daf(upstream)])]]
            with self.subTest(text=text):
                self.assert_book(lines, docs, [(0, 'Ketubot 5a')] + ([(1, expected)] if expected else []))

    def test_an_incremental_plan_never_reuses_a_line_the_correction_reaches(self):
        # PR #31 review 4: the first line's printed tractate changes the second line's
        # target, so a line plan may not reuse the second line, from any prior baseline.
        old = ['והכי אמרינן וביבמות (דף ה\' ע"א) הכי', 'ועוד אמרו בזה והתם (דף ו\' ע"א)']
        new = [self.FIRST, old[1]]

        def docs(lines):
            return [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])],
                    [self.daf(lines[1], 'דף ו\' ע"א', ['Yevamot 6a'])]]
        self.assertEqual(self.book(old, docs(old)), [(0, 'Yevamot 5a'), (1, 'Yevamot 6a')])
        self.assertEqual(self.book(new, docs(new)), [(0, 'Ketubot 5a'), (1, 'Ketubot 6a')])
        rows = [(i, text, None) for i, text in enumerate(new)]
        prior = baseline.line_fingerprints([(i, text, None) for i, text in enumerate(old)])
        for flags in (None, {0: True, 1: True}):
            delta = baseline.compute_line_delta(
                prior, rows, prior_artifact_sha256='a' * 64, old_entities=flags,
                old_book_context=flags is not None, old_ibid_seams=[] if flags else None,
                batch_seams=lambda _rows: [])
            with self.subTest(flags=flags):
                self.assertEqual(delta.reuse, ())

    def test_a_refuted_record_is_no_antecedent(self):
        # "בשבת" may be the day: the record is dropped, and no "שם" continues it.
        lines = ['ואסור לעשות כן בשבת (דף ה\' ע"א) הכי', 'ועוד שם (שם ו\' ע"א)']
        docs = [[self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])],
                [self.daf(lines[1], 'שם ו\' ע"א', ['Yevamot 6a'], True)]]
        self.assert_book(lines, docs, [])
        # Control: no tractate printed, nothing refuted.
        lines[0] = 'ואסור לעשות כן (דף ה\' ע"א) הכי'
        docs[0] = [self.daf(lines[0], 'דף ה\' ע"א', ['Yevamot 5a'])]
        self.assert_book(lines, docs, [(0, 'Yevamot 5a'), (1, 'Yevamot 6a')])

    def test_the_correction_state_is_checked_on_restore(self):
        rows = [(0, 'שורה', None)]
        book = lb.BookKey('DictaToOtzaria', 'ספר')
        context = lb.IbidContext()
        context.printed_correction = ('Yevamot', DafRef('Ketubot 5a'))
        state = context.state(book, 0, rows, 'd' * 64)
        restored = lb.IbidContext()
        restored.restore_state(state, DafRef, book, 0, rows, 'd' * 64)
        self.assertEqual((restored.printed_correction[0], restored.printed_correction[1].normal()),
                         ('Yevamot', 'Ketubot 5a'))
        for broken in ({k: v for k, v in state.items() if k != 'printed_correction'},
                       {**state, 'printed_correction': {'ref': 'Ketubot 5a'}},
                       {**state, 'printed_correction': {'refuted': 1, 'ref': 'Ketubot 5a'}},
                       {**state, 'schema': 6}):
            with self.assertRaises(RuntimeError):
                lb.IbidContext().restore_state(broken, DafRef, book, 0, rows, 'd' * 64)


class _Part:
    def __init__(self, type_name, start, end, text):
        self.type = types.SimpleNamespace(name=type_name)
        self.span = types.SimpleNamespace(range=(start, end))
        self.text = text

    def realign_to_new_raw_ref(self, *_):
        return self


def _raw(content, citation_text, parts):
    start = content.index(citation_text)
    found, cursor = [], 0
    for type_name, part_text in parts:
        at = citation_text.index(part_text, cursor)
        found.append(_Part(type_name, at, at + len(part_text), part_text))
        cursor = at + len(part_text)
    raw = types.SimpleNamespace(span=types.SimpleNamespace(range=(start, start + len(citation_text))),
                                raw_ref_parts=found, lang='he')
    raw.subspan = lambda sl: types.SimpleNamespace(
        range=(start + found[sl.start].span.range[0], start + len(citation_text)))
    return raw


def _index(title, categories, dependence=None):
    return types.SimpleNamespace(title=title, categories=categories, dependence=dependence, base_text_titles=None)


class NeutralLeadTest(unittest.TestCase):
    def setUp(self):
        fake = types.ModuleType('sefaria.model.linker.ref_part')
        fake.RawRef = lambda span, lang, parts: types.SimpleNamespace(span=span, parts=parts)
        for name in ('sefaria', 'sefaria.model', 'sefaria.model.linker'):
            mock.patch.dict(sys.modules, {name: sys.modules.get(name) or types.ModuleType(name)}).start()
        mock.patch.dict(sys.modules, {'sefaria.model.linker.ref_part': fake}).start()
        self.addCleanup(mock.patch.stopall)

    def address(self, content, citation_text, parts, target):
        resolver = types.SimpleNamespace(resolve_raw_ref=lambda *_: types.SimpleNamespace(
            is_ambiguous=False, ref=target, context_type=None))
        linker = types.SimpleNamespace(_ref_resolver=resolver)
        rr = types.SimpleNamespace(raw_entity=_raw(content, citation_text, parts))
        result = lb.neutral_parenthesized_address(linker, rr, content, None)
        return None if result is None else result[0].normal()

    def target(self, normal, title, categories, dependence=None):
        return types.SimpleNamespace(normal=lambda: normal, index=_index(title, categories, dependence))

    def test_each_neutral_word_fits_its_own_kind_of_work(self):
        deut = self.target('Deuteronomy 7:12', 'Deuteronomy', ['Tanakh', 'Torah'])
        psalms = self.target('Psalms 18:6', 'Psalms', ['Tanakh', 'Writings'])
        rabbah = self.target('Shemot Rabbah 1:27', 'Shemot Rabbah', ['Midrash', 'Aggadah', 'Midrash Rabbah'])
        content = 'ובזה יבואר בפסוק (דברים ז, יב) והיה עקב'
        verse = [('NAMED', 'בפסוק ('), ('NAMED', 'דברים'), ('NUMBERED', 'ז'), ('NUMBERED', 'יב')]
        self.assertEqual(self.address(content, 'בפסוק (דברים ז, יב', verse, deut), 'Deuteronomy 7:12')
        content = 'כמו שאמרו במדרש [שמו"ר א, כז] על זה'
        midrash = [('NAMED', 'במדרש'), ('NAMED', 'שמו"ר'), ('NUMBERED', 'א'), ('NUMBERED', 'כז')]
        self.assertEqual(self.address(content, 'במדרש [שמו"ר א, כז', midrash, rabbah), 'Shemot Rabbah 1:27')
        # "במדרש (תהלים יח, ו)" is Midrash Tehillim, not the psalm.
        content = 'כמו שאמרו במדרש (תהלים יח, ו) על זה'
        parts = [('NAMED', 'במדרש'), ('NAMED', 'תהלים'), ('NUMBERED', 'יח'), ('NUMBERED', 'ו')]
        self.assertIsNone(self.address(content, 'במדרש (תהלים יח, ו', parts, psalms))
        # A verse word does not fit a midrash.
        content = 'ובזה יבואר בפסוק (שמו"ר א, כז) והיה'
        parts = [('NAMED', 'בפסוק'), ('NAMED', 'שמו"ר'), ('NUMBERED', 'א'), ('NUMBERED', 'כז')]
        self.assertIsNone(self.address(content, 'בפסוק (שמו"ר א, כז', parts, rabbah))

    def test_writers_and_works_are_never_neutral(self):
        exodus = self.target('Exodus 4', 'Exodus', ['Tanakh', 'Torah'])
        content = 'ועיין בזוהר (שמות ד) על זה'
        parts = [('NAMED', 'בזוהר'), ('NAMED', 'שמות'), ('NUMBERED', 'ד')]
        self.assertIsNone(self.address(content, 'בזוהר (שמות ד', parts, exodus))
        content = 'ועיין רש"י עה"פ (שמות ד) על זה'
        parts = [('NAMED', 'עה"פ'), ('NAMED', 'שמות'), ('NUMBERED', 'ד')]
        self.assertIsNone(self.address(content, 'עה"פ (שמות ד', parts, exodus))
        self.assertEqual(self.address('ועיין עה"פ (שמות ד) על זה', 'עה"פ (שמות ד', parts, exodus), 'Exodus 4')

    def test_a_gemara_word_needs_the_bavli(self):
        bb = self.target('Bava Batra 141a', 'Bava Batra', ['Talmud', 'Bavli', 'Seder Nezikin'])
        rashi = self.target('Rashi on Bava Batra 141a', 'Rashi on Bava Batra',
                            ['Talmud', 'Bavli', 'Rishonim'], dependence='Commentary')
        content = 'וכן הוא בהש"ס (ב"ב קמא, א) ע"ש'
        parts = [('NAMED', 'בהש"ס'), ('NAMED', 'ב"ב'), ('NUMBERED', 'קמא'), ('NUMBERED', 'א')]
        with mock.patch.object(lb, '_fused_daf_books', return_value=(('Bava Batra', ('ב"ב',)),)):
            self.assertEqual(self.address(content, 'בהש"ס (ב"ב קמא, א', parts, bb), 'Bava Batra 141a')
            self.assertIsNone(self.address(content, 'בהש"ס (ב"ב קמא, א', parts, rashi))

    def test_bracket_parts(self):
        content = 'ובזה יבואר בפסוק [בראשית ב, טז] ויצו'
        raw = _raw(content, 'בפסוק [בראשית ב, טז', [('NAMED', 'בפסוק ['), ('NAMED', 'בראשית'),
                                                     ('NUMBERED', 'ב'), ('NUMBERED', 'טז')])
        self.assertEqual(lb.bracketed_address_parts(raw, content), 1)
        raw = _raw(content, 'בפסוק [בראשית ב, טז] ויצו', [('NAMED', 'בפסוק ['), ('NAMED', 'בראשית'),
                                                          ('NUMBERED', 'ב'), ('NUMBERED', 'טז')])
        self.assertIsNone(lb.bracketed_address_parts(raw, content))


if __name__ == '__main__':
    unittest.main()
