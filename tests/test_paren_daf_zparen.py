"""A daf-only bracket after its tractate or a Bavli chapter's own name.

"כדאמרינן בברכות (דף נא.)", "מהא דפסחים (דף עא)", "בפרק מפנין (דף קכ"ח)": the bracket
holds only the daf. "בפסוק (דברים ז, יב)", "במדרש [שמו"ר א, כז]": a word that names no
work before a complete address. Each is read only under positive evidence and never
where a writer, another work, a self-reference, another tractate or an NER citation
owns the words.
"""
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS
from test_fused_daf_7720 import BOOKS, Chapter, DafRef

# Shabbat's "מפנין" (126b-129a) is unique in the whole Bavli; "המביא" is not.
SHABBAT = ((Chapter('Shabbat', 3, 40), frozenset({'פ"ק', 'יציאות השבת'})),
           (Chapter('Shabbat', 252, 257), frozenset({'פ"ח', 'מפנין', 'פרק מפנין'})),
           (Chapter('Shabbat', 258, 270), frozenset({'פ"ט', 'המביא'})))
KETUBOT = ((Chapter('Ketubot', 3, 30), frozenset({'פ"ק', 'בתולה נשאת'})),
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

    def test_rebuilt_address_stays_out_of_the_ibid_history(self):
        ibid = NS(resolve=lambda _linker, invoke: invoke(), last_emitted_ref=None,
                  previous_citation=None, recovered_citation=None)
        cits = []
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'x'), [(5, 'כדאמרינן בברכות (דף נא.)', None)],
                                   lambda *_: None, context_ref_factory=DafRef, ibid_context=ibid)[0]
        self.assertEqual([r.target_ref for r in records], ['Berakhot 51a'])
        self.assertIsNone(ibid.last_emitted_ref)

    def test_perturbation_keeps_the_target(self):
        for before, after in (('', ''), ('והנה זה דבר אחר לגמרי. ', ''), ('', ' ועוד דבר אחר לגמרי.')):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.cites(before + 'כדאמרינן בברכות (דף נא.) טרוקו' + after),
                                 [('בברכות (דף נא.)', 'Berakhot 51a')])


if __name__ == '__main__':
    unittest.main()
