"""A Taz/Shakh se'if katan cited with its siman and Shulchan Arukh section (Otzaria/otzaria#7642)."""
import os
import re
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), 'src'))
import link_books as lb
from test_recovery_evidence import citation

NS = types.SimpleNamespace
TZ_YD = "Turei Zahav on Shulchan Arukh, Yoreh De'ah"
SK_YD = "Siftei Kohen on Shulchan Arukh, Yoreh De'ah"
EXISTING = {f'{TZ_YD} 371:3', f'{TZ_YD} 371:6', f'{TZ_YD} 123:5', f'{TZ_YD} 16:3', f'{TZ_YD} 371:16',
            f'{SK_YD} 371:5', f'{SK_YD} 320:3', f'{SK_YD} 189:13',
            'Turei Zahav on Shulchan Arukh, Orach Chayim 511:8', 'Turei Zahav on Shulchan Arukh, Orach Chayim 371:3',
            'Siftei Kohen on Shulchan Arukh, Choshen Mishpat 25:1'}
KNOWN_TITLES = {TZ_YD, SK_YD, 'Turei Zahav on Shulchan Arukh, Orach Chayim',
                'Siftei Kohen on Shulchan Arukh, Choshen Mishpat'}


class NoteRef:
    def __init__(self, normal):
        found = re.fullmatch(r'(.+) (\d+):(\d+)', normal)
        if found is None:
            raise ValueError(normal)
        title, siman, note = found.groups()
        if title not in KNOWN_TITLES:
            raise ValueError(normal)
        self.value = normal
        self.index = NS(title=title)
        self.sections = self.toSections = [int(siman), int(note)]

    def normal(self):
        return self.value

    def is_empty(self):
        return self.value not in EXISTING

    def is_range(self):
        return False


def source(title="Nekudot HaKesef on Shulchan Arukh, Yoreh De'ah", base=("Shulchan Arukh, Yoreh De'ah",),
           siman=371):
    return NS(index=NS(title=title, base_text_titles=list(base), categories=['Halakhah', 'Shulchan Arukh', 'Commentary'],
                       dependence='Commentary'),
              index_node=NS(sectionNames=['Siman', 'Seif']), sections=[siman, 1] if siman else [],
              is_talmud=lambda: False, is_range=lambda: False, normal=lambda: f'{title} {siman}:1')


def find(text, anchor, src=source()):
    start = text.index(anchor)
    return lb.sa_commentator_note_ref(text, start, start + len(anchor), src, NoteRef)


class SaCommentatorNoteTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()

    def assertLinks(self, text, anchor, expected, linked=None, src=source()):
        found = find(text, anchor, src)
        self.assertIsNotNone(found, text)
        ref, start, end = found
        self.assertEqual(ref.normal(), expected, text)
        self.assertEqual(text[start:end], linked or anchor, text)

    def test_reported_heading_links_the_taz_se_if_katan(self):
        text = "<b>(סימן שע\"א בט\"ז ס\"ק ג') רוצה להוכיח דלא מועיל חציצת דלת כו'. </b>ולפע\"ד זה אינו"
        self.assertLinks(text, "סימן שע\"א בט\"ז ס\"ק ג'", f'{TZ_YD} 371:3')

    def test_printed_siman_variants(self):
        for text, anchor in [
            ("(סי' שע\"א ט\"ז סק\"ג) רוצה", "סי' שע\"א ט\"ז סק\"ג"),
            ("(סימן שע\"א ט\"ז סעיף קטן ג') רוצה", "סימן שע\"א ט\"ז סעיף קטן ג'"),
            ("(סימן שע״א בט״ז ס״ק ג׳) רוצה", "סימן שע״א בט״ז ס״ק ג׳"),
            ("ועיין לעיל סי' קכ\"ג בט\"ז ס\"ק ה' מה שכתב", "לעיל סי' קכ\"ג בט\"ז ס\"ק ה'"),
            ("ועיין (סימן קכ\"ג בט\"ז סוף ס\"ק ה') כו'", "סימן קכ\"ג בט\"ז סוף ס\"ק ה'"),
        ]:
            expected = f'{TZ_YD} 123:5' if 'קכ"ג' in text else f'{TZ_YD} 371:3'
            self.assertLinks(text, anchor, expected)

    def test_writer_before_siman_and_printed_section(self):
        self.assertLinks("ועיין הט\"ז יו\"ד סי' קכ\"ג ס\"ק ה' שכתב", "הט\"ז יו\"ד סי' קכ\"ג ס\"ק ה'",
                         f'{TZ_YD} 123:5', src=None)
        self.assertLinks("עיין ש\"ך יו\"ד סי' קפ\"ט ס\"ק י\"ג", "ש\"ך יו\"ד סי' קפ\"ט ס\"ק י\"ג",
                         f'{SK_YD} 189:13', src=None)
        self.assertLinks("כתב הש\"ך חו\"מ סימן כה סק\"א כמהר\"ל", "הש\"ך חו\"מ סימן כה סק\"א",
                         'Siftei Kohen on Shulchan Arukh, Choshen Mishpat 25:1', src=None)
        # A siman above 400 (Orach Chayim) is still a canonical numeral.
        self.assertLinks("אמנם בסי' תקי\"א בט\"ז סק\"ח משמע", "בסי' תקי\"א בט\"ז סק\"ח",
                         'Turei Zahav on Shulchan Arukh, Orach Chayim 511:8',
                         src=source('Kaf HaChayim on Shulchan Arukh, Orach Chayim', ('Shulchan_Arukh,_Orach_Chayim',), 1))
        # The printed section wins over the source commentary's own.
        self.assertLinks("(או\"ח סימן שע\"א בט\"ז ס\"ק ג')", "או\"ח סימן שע\"א בט\"ז ס\"ק ג'",
                         'Turei Zahav on Shulchan Arukh, Orach Chayim 371:3')

    def test_own_siman_of_the_source_commentary(self):
        self.assertLinks("<b>(בט\"ז ס\"ק ג') רוצה</b>", "בט\"ז ס\"ק ג'", f'{TZ_YD} 371:3')
        self.assertLinks("<b>(שם בט\"ז ס\"ק ו') וכן</b>", "שם בט\"ז ס\"ק ו'", f'{TZ_YD} 371:6')
        self.assertLinks("ולק\"מ וכמ\"ש בש\"ך ס\"ק ה' ע\"ש", "בש\"ך ס\"ק ה'", f'{SK_YD} 371:5')
        self.assertLinks("ולק\"מ. ט\"ז ס\"ק ט\"ז. ש\"ך", "ט\"ז ס\"ק ט\"ז", f'{TZ_YD} 371:16')

    def test_numerals_are_not_the_taz_or_the_shakh(self):
        for text, anchor in [
            ("עיין סימן ט\"ז ס\"ק ג' שם", "ט\"ז ס\"ק ג'"),
            ("עיין בסימן ט\"ז ס\"ק ג' שם", "ט\"ז ס\"ק ג'"),
            ("עיין סימן ש\"ך ס\"ק ג' שם", "ש\"ך ס\"ק ג'"),
            ("התו\"ח כלל ל' דין ג' ט\"ז סק\"ו", "ט\"ז סק\"ו"),
            ("כמ\"ש בסעיף ג' וט\"ז ס\"ק ה'", "וט\"ז ס\"ק ה'"),
            ("ועיין אות ט\"ז ס\"ק ה'", "ט\"ז ס\"ק ה'"),
            ("ועיין דף ט\"ז ס\"ק ה'", "ט\"ז ס\"ק ה'"),
            ("והקריב ט\"ז חטאות", "ט\"ז חטאות"),
        ]:
            self.assertIsNone(find(text, anchor), text)

    def test_unproven_siman_or_section_abstains(self):
        oc_book = source('Machatzit HaShekel on Orach Chayim', ('Shulchan Arukh, Orach Chayim', 'Magen Avraham'))
        for text, anchor, src in [
            # No section: neither printed nor the source commentary's.
            ("ועיין בט\"ז ס\"ק ג'", "בט\"ז ס\"ק ג'", None),
            ("(סימן שע\"א בט\"ז ס\"ק ג')", "סימן שע\"א בט\"ז ס\"ק ג'", None),
            ("(סימן שע\"א בט\"ז ס\"ק ג')", "סימן שע\"א בט\"ז ס\"ק ג'",
             source('Kol Yaakov on Shulchan Arukh', ("Shulchan Arukh, Yoreh De'ah", 'Shulchan Arukh, Orach Chayim'))),
            # "שם" inside the prose continues an earlier citation.
            ("ועיין שם בט\"ז ס\"ק ג'", "שם בט\"ז ס\"ק ג'", source()),
            # The siman belongs to another work.
            ("רש\"ל פ\"ק דחולין סי' ב' ט\"ז סק\"ז", "סי' ב' ט\"ז סק\"ז", source()),
            ("תה\"ד סי' ס' ט\"ז סק\"י", "ט\"ז סק\"י", source()),
            # Another siman or section in the clause, or printed after the note.
            ("ועיין באו\"ח סי' רנ\"ג ובט\"ז ס\"ק ג'", "ובט\"ז ס\"ק ג'", source()),
            ("ועיין בסי' קכ\"ג בהגה ובט\"ז ס\"ק ג'", "ובט\"ז ס\"ק ג'", source()),
            ("ועיין בט\"ז ס\"ק ג' בסי' קכ\"ג", "בט\"ז ס\"ק ג'", source()),
            ("ועיין בט\"ז ס\"ק ג' ביו\"ד", "בט\"ז ס\"ק ג'", oc_book),
            ("ועיין לקמן בט\"ז ס\"ק ג'", "לקמן בט\"ז ס\"ק ג'", source()),
            # The Shakh wrote nothing on Orach Chayim; a missing or non-canonical note.
            ("ועיין בש\"ך ס\"ק ג'", "בש\"ך ס\"ק ג'", oc_book),
            ("ועיין בט\"ז ס\"ק ד'", "בט\"ז ס\"ק ד'", source()),
            ("ועיין ט\"ז ס\"ק יו\"ד", "ט\"ז ס\"ק יו\"ד", source()),
            ("ועיין ט\"ז ס\"ק ך'", "ט\"ז ס\"ק ך'", source()),
            # Two simanim.
            ("סי' שע\"א בט\"ז סי' קכ\"ג ס\"ק ה'", "סי' שע\"א בט\"ז סי' קכ\"ג ס\"ק ה'", source()),
            # A comment opening with another siman than its own (a misprint under siman 371).
            ("(סימן ט\"ז בט\"ז ס\"ק ג')", "סימן ט\"ז בט\"ז ס\"ק ג'", source()),
            # The context is the source's siman heading, not one of its comments.
            ("ועיין בט\"ז ס\"ק ג'", "בט\"ז ס\"ק ג'", source(siman=None)),
        ]:
            self.assertIsNone(find(text, anchor, src), text)

    def test_a_writer_inside_a_longer_citation_is_not_taken_over(self):
        text = "וכן כתב הרמב\"ם בהלכות שבת ובט\"ז ס\"ק ג'"
        start = text.index('הרמב"ם')
        self.assertIsNone(lb.sa_commentator_note_ref(text, start, len(text), source(), NoteRef))

    def test_perturbation_keeps_the_target(self):
        cite = "(סימן שע\"א בט\"ז ס\"ק ג')"
        for text in (f"{cite} רוצה להוכיח", f"והנה זה דבר אחר לגמרי. {cite} רוצה להוכיח",
                     f"{cite} רוצה להוכיח. והנה זה דבר אחר לגמרי."):
            self.assertLinks(text, cite.strip('()'), f'{TZ_YD} 371:3')
        cite = "ועיין בט\"ז ס\"ק ג'"
        for text in (cite, f"והנה זה דבר אחר לגמרי. {cite}", f"{cite} והנה זה דבר אחר לגמרי."):
            self.assertLinks(text, cite.split(' ', 1)[1], f'{TZ_YD} 371:3')


class QuotedNeighbourTest(unittest.TestCase):
    """Editions number notes differently: an adjoining quotation may prove the next note."""

    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        EXISTING.update({f'{TZ_YD} 371:4', f'{TZ_YD} 371:9'})
        self.addCleanup(EXISTING.difference_update, {f'{TZ_YD} 371:4', f'{TZ_YD} 371:9'})
        self.addCleanup(mock.patch.stopall)
        self.proven = f'{TZ_YD} 371:4'
        self.printed_holds = False
        mock.patch.object(lb, '_qe_may_prove', lambda tokens: True).start()
        mock.patch.object(lb, '_qe_holds_run', lambda tokens, ref: self.printed_holds).start()
        mock.patch.object(lb, 'quote_evidence', lambda tokens, ref: NS(proves=True)).start()
        mock.patch.object(lb, 'quote_narrowed_ref',
                          lambda match, ref, factory: NoteRef(self.proven)).start()

    def factory(self, normal):
        if re.fullmatch(r'.+ \d+', normal):
            return NS(normal=lambda: normal)  # the siman, read only by the mocked evidence
        return NoteRef(normal)

    def found(self, text, anchor):
        start = text.index(anchor)
        ref, _, _ = lb.sa_commentator_note_ref(text, start, start + len(anchor), source(), self.factory)
        return ref.normal()

    def test_a_quotation_in_the_same_sentence_proves_the_neighbour(self):
        text = "(סימן שע\"א בט\"ז ס\"ק ג') רוצה להוכיח דלא מועיל חציצת דלת"
        self.assertEqual(self.found(text, "סימן שע\"א בט\"ז ס\"ק ג'"), f'{TZ_YD} 371:4')

    def test_the_printed_note_stands_otherwise(self):
        anchor = "סימן שע\"א בט\"ז ס\"ק ג'"
        text = f"({anchor}) רוצה להוכיח דלא מועיל חציצת דלת"
        self.printed_holds = True  # the printed note holds a run of the words itself
        self.assertEqual(self.found(text, anchor), f'{TZ_YD} 371:3')
        self.printed_holds = False
        self.assertEqual(self.found(f"({anchor}). רוצה להוכיח דלא מועיל", anchor), f'{TZ_YD} 371:3')
        self.proven = f'{TZ_YD} 371:9'  # too far to be another edition's number
        self.assertEqual(self.found(text, anchor), f'{TZ_YD} 371:3')


class SaCommentatorNoteBookTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()

    def factory(self, value):
        if value == 'ctx':
            return source()
        return NoteRef(value)

    def run_rows(self, rows, docs):
        resolver = NS(_ibid_history=NS(last_refs=[]), reset_ibid_history=lambda: None)
        linker = NS(_ref_resolver=resolver, bulk_link=lambda texts, **_: [docs[t] for t in texts])
        records, _ = lb.process_book(linker, lb.BookKey('Sefaria', 'נקודות הכסף'), rows,
                                     lambda _: None, lambda: None, context_ref_factory=self.factory)
        return [(r.line_index, rows[r.line_index][1][r.start:r.end], r.target_ref) for r in records]

    def test_failed_model_citation_is_linked_and_seeds_no_ibid(self):
        first = "<b>(סימן שע\"א בט\"ז ס\"ק ג') רוצה להוכיח כו'. </b>ולפע\"ד"
        anchor = "סימן שע\"א בט\"ז ס\"ק ג'"
        failed = citation(first, anchor, [('NUMBERED', 'סימן שע"א'), ('NAMED', 'בט"ז'), ('NUMBERED', "ס\"ק ג'")],
                          failed=True)
        second = "<b>(שם) ומטעם זה</b>"
        ibid = citation(second, 'שם', [('IBID', 'שם')])
        docs = {first: NS(resolved_refs=[failed]), second: NS(resolved_refs=[ibid])}
        self.assertEqual(self.run_rows([(0, first, 'ctx'), (1, second, 'ctx')], docs),
                         [(0, anchor, f'{TZ_YD} 371:3')])

    def test_resolver_misreading_of_sq_is_replaced(self):
        # "סק"ג" read as ק"ג = 103: Sefaria's own reading has no text.
        text = "(סי' שע\"א ט\"ז סק\"ג) רוצה"
        anchor = "סי' שע\"א ט\"ז סק\"ג"
        wrong = citation(text, anchor, [('NUMBERED', 'סי\' שע"א'), ('NAMED', 'ט"ז'), ('NUMBERED', 'סק"ג')],
                         [NoteRef(f'{TZ_YD} 371:3')])
        wrong.ref = wrong.resolved_raw_refs[0].ref = NS(normal=lambda: f'{TZ_YD} 371:103',
                                                        index=NS(title=TZ_YD), is_empty=lambda: True,
                                                        is_range=lambda: False)
        self.assertEqual(self.run_rows([(0, text, 'ctx')], {text: NS(resolved_refs=[wrong])}),
                         [(0, anchor, f'{TZ_YD} 371:3')])


if __name__ == '__main__':
    unittest.main()
