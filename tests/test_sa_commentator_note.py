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
            f'{SK_YD} 371:5', f'{SK_YD} 320:3', f'{SK_YD} 189:13', f'{SK_YD} 36:12', f'{SK_YD} 66:6', f'{SK_YD} 371:13', f'{SK_YD} 371:113', f'{SK_YD} 371:14',
            'Turei Zahav on Shulchan Arukh, Orach Chayim 511:8', 'Turei Zahav on Shulchan Arukh, Orach Chayim 371:3',
            'Siftei Kohen on Shulchan Arukh, Choshen Mishpat 25:1', 'Siftei Kohen on Shulchan Arukh, Choshen Mishpat 39:40'}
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
        # Sefaria's Peri Megadim is one index per section; Mishbezot Zahav is its node.
        self.index = NS(title=title.split(', ')[0] if title.startswith('Peri Megadim on ') else title)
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


def find(text, anchor, src=source(), resolver=None):
    start = text.index(anchor)
    return lb.sa_commentator_note_ref(text, start, start + len(anchor), src, NoteRef,
                                      resolver_ref=None if resolver is None else NoteRef(resolver))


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

    def test_a_siman_printed_just_before_the_models_span(self):
        # The model splits "ביו"ד סי' קפ"ט" (the code) from "וש"ך ס"ק י"ג" (its commentator).
        self.assertLinks("ועיין ביו\"ד סי' קפ\"ט וש\"ך ס\"ק י\"ג שכתב", "וש\"ך ס\"ק י\"ג", f'{SK_YD} 189:13', src=None)
        self.assertLinks("ועיין סי' קכ\"ג ובט\"ז ס\"ק ה'", "ובט\"ז ס\"ק ה'", f'{TZ_YD} 123:5')
        for text, anchor in [("ועיין סי' קכ\"ג וט\"ז ס\"ק ה'", "וט\"ז ס\"ק ה'"),  # simanim 123 and 16?
                             ("רש\"ל פ\"ק דחולין סי' ב' ט\"ז סק\"ז", "ט\"ז סק\"ז")]:  # another work's siman
            self.assertIsNone(find(text, anchor), text)

    def test_own_siman_of_the_source_commentary(self):
        self.assertLinks("<b>(בט\"ז ס\"ק ג') רוצה</b>", "בט\"ז ס\"ק ג'", f'{TZ_YD} 371:3')
        self.assertLinks("<b>(שם בט\"ז ס\"ק ו') וכן</b>", "שם בט\"ז ס\"ק ו'", f'{TZ_YD} 371:6')
        self.assertLinks("ולק\"מ וכמ\"ש בש\"ך ס\"ק ה' ע\"ש", "בש\"ך ס\"ק ה'", f'{SK_YD} 371:5')
        self.assertLinks("ולק\"מ. ט\"ז ס\"ק ט\"ז. ש\"ך", "ט\"ז ס\"ק ט\"ז", f'{TZ_YD} 371:16')

    def test_a_place_just_outside_the_bracket_is_the_notes_place(self):
        for text, anchor in (
            ("ועיין בסי' ק\"י (ש\"ך ס\"ק ה') מה שכתב", "ש\"ך ס\"ק ה'"),
            ("ועיין בסי' ק\"י סעיף ב' [בש\"ך ס\"ק ה']", "בש\"ך ס\"ק ה'"),
            ("(סי' ק\"י) בט\"ז ס\"ק ג' כתב", "בט\"ז ס\"ק ג'"),
            ("ועיין בסי' ק\"י (סעיף ב') בש\"ך ס\"ק ה'", "בש\"ך ס\"ק ה'"),
            ("ע' בסי' שאח\"ז (ש\"ך סק\"ה)", "ש\"ך סק\"ה"),
            ("ועיין בחו\"מ (ש\"ך ס\"ק ה')", "ש\"ך ס\"ק ה'"),
        ):
            self.assertIsNone(find(text, anchor), text)
        # A direction alone is still this siman ("העתקתיו לקמן (ש"ך ס"ק ס"א)", Rabbi Akiva Eger YD 190).
        self.assertLinks("העתקתיו לקמן (ש\"ך ס\"ק ה')", "ש\"ך ס\"ק ה'", f'{SK_YD} 371:5')
        # A sentence that names no place, or an earlier one, leaves the source's own siman.
        self.assertLinks("ולק\"מ וכן כתבו (ש\"ך ס\"ק ה')", "ש\"ך ס\"ק ה'", f'{SK_YD} 371:5')
        self.assertLinks("עיין סי' ק\"י. וכן כתבו (ש\"ך ס\"ק ה')", "ש\"ך ס\"ק ה'", f'{SK_YD} 371:5')

    def test_ateret_zekenim_is_not_the_taz(self):
        for text in ("ועיין בעט\"ז ס\"ק ג'", "והעט\"ז ס\"ק ג'"):
            self.assertIsNone(find(text, text.split()[-3] + " ס\"ק ג'"), text)
        for word in ("עט\"ז", "ועט\"ז", "ועבט\"ז"):
            self.assertLinks(f"ולק\"מ {word} ס\"ק ג'", f"{word} ס\"ק ג'", f'{TZ_YD} 371:3')

    def test_an_unnamed_note_is_the_sources_own_base_commentators(self):
        text = "(ס\"ק ג) ויחתוך הפת קודם הברכה"
        with mock.patch.object(lb, '_qe_may_prove', return_value=True), \
                mock.patch.object(lb, '_qe_holds_run', return_value=False), \
                mock.patch.object(lb, 'quote_evidence', return_value=NS(proves=True)):
            oc = ('Shulchan Arukh, Orach Chayim',)
            taz = lb.sa_comment_opening_note(text, [], source('Levushei Serad', oc), NoteRef)
            self.assertEqual(taz[0].normal(), 'Turei Zahav on Shulchan Arukh, Orach Chayim 371:3')
            self.assertIsNone(lb.sa_comment_opening_note(
                text, [], source('Machatzit HaShekel on Orach Chayim', oc + ('Magen Avraham',)), NoteRef))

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


class QaFollowUpTest(unittest.TestCase):
    """Independent QA of otzaria#7642."""

    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()

    def test_a_siman_end_printed_before_the_writer(self):
        text = "עי' סס\"י ל\"ו בש\"ך סקי\"ב"
        start = text.index('בש"ך')
        found = lb.sa_commentator_note_ref(text, start, len(text), source(siman=24), NoteRef)
        self.assertEqual(found[0].normal(), f'{SK_YD} 36:12')
        for text, anchor in [("ועיין בסי' הקודם בש\"ך ס\"ק ה'", "בש\"ך ס\"ק ה'"),
                             ("וכמ\"ש ר\"ס ל\"ו ושם בש\"ך ס\"ק ה'", "בש\"ך ס\"ק ה'"),
                             ("ועיין בש\"ך ס\"ק ה' שם", "בש\"ך ס\"ק ה'")]:  # "שם": a siman cited before
            self.assertIsNone(find(text, anchor), text)

    def test_siman_abbreviations_need_a_marked_numeral(self):
        # "ס"ס" is also ספק ספיקא: no other siman.
        for text in ("ולכן הוי ס\"ס דלמא כשר וכמ\"ש בש\"ך ס\"ק ה'",):
            self.assertEqual(find(text, "בש\"ך ס\"ק ה'")[0].normal(), f'{SK_YD} 371:5', text)
        # A printed siman after an explicit one is another citation; after an own-siman one it is its place.
        self.assertIsNone(find("ועיין בט\"ז ס\"ק ג' בר\"ס ת\"ל", "בט\"ז ס\"ק ג'"))
        self.assertEqual(find("ועיין הט\"ז יו\"ד סי' קכ\"ג ס\"ק ה' ור\"ס קפ\"ב", "הט\"ז יו\"ד סי' קכ\"ג ס\"ק ה'", None)[0].normal(),
                         f'{TZ_YD} 123:5')

    def test_a_printed_section_survives_another_section_in_the_clause(self):
        text = "ועיין באו\"ח סי' רנ\"ג ובט\"ז יו\"ד סי' קכ\"ג ס\"ק ה'"
        found = find(text, "ובט\"ז יו\"ד סי' קכ\"ג ס\"ק ה'", None)
        self.assertEqual(found[0].normal(), f'{TZ_YD} 123:5')

    def test_an_abbreviated_lemma_keeps_the_printed_note(self):
        printed = NS(text=lambda lang: NS(text="ודבר זה מפורש בהדלק' עושה מצוה ועסי' רס\"ג:"))
        self.assertTrue(lb._sa_note_opens_lemma("ט\"ז סק\"א) ועסי' רס\"ג כו' ר\"ל", 9, printed))
        self.assertTrue(lb._sa_lemma_word_matches("הדלק'", "הדלקה"))
        self.assertFalse(lb._sa_note_opens_lemma("ט\"ז סק\"א) דשם משמע", 9, printed))

    def test_two_letter_notes_with_a_hundred_twin_need_the_quotation(self):
        text = "וכמ\"ש בש\"ך סקי\"ג דלוה עני בשעת מכירה"
        anchor = "בש\"ך סקי\"ג"
        proving, holding = set(), set()
        with mock.patch.object(lb, 'quote_evidence', lambda tokens, ref, **_: NS(
                proves=ref.normal() in proving, score=3 if ref.normal() in proving | holding else 0)), \
                mock.patch.object(lb, '_qe_holds_run', lambda tokens, ref: ref.normal() in proving | holding):
            # 13 or 113 and nothing chooses: the printed 13 stands ("עש"ך סקי"ב" in Netivot on 46).
            self.assertEqual(find(text, anchor)[0].normal(), f'{SK_YD} 371:13')
            proving.add(f'{SK_YD} 371:113')
            self.assertEqual(find(text, anchor)[0].normal(), f'{SK_YD} 371:113')
            proving.clear()
            # The words hold a run of 113 and none of 13, short of proving it: 113 only as
            # the resolver read the letters (Avnei HaEfod, "סקל"ד" = Shakh CM 66:134).
            holding.add(f'{SK_YD} 371:113')
            self.assertEqual(find(text, anchor, resolver=f'{SK_YD} 371:113')[0].normal(), f'{SK_YD} 371:113')
            # Such words never overturn the resolver's reading, nor decide without one.
            self.assertEqual(find(text, anchor, resolver=f'{SK_YD} 371:13')[0].normal(), f'{SK_YD} 371:13')
            self.assertEqual(find(text, anchor)[0].normal(), f'{SK_YD} 371:13')
            holding.add(f'{SK_YD} 371:13')
            self.assertEqual(find(text, anchor, resolver=f'{SK_YD} 371:113')[0].normal(), f'{SK_YD} 371:13')
            holding.clear()
            # No note 114 in the siman: "סקי"ד" is 14.
            self.assertEqual(find("וכמ\"ש בש\"ך סקי\"ד דלוה", "בש\"ך סקי\"ד")[0].normal(), f'{SK_YD} 371:14')
            # A single letter stays as printed: "סק"ג" is 3.
        self.assertIsNotNone(find("וכמ\"ש בש\"ך ס\"ק ה' דלוה", "בש\"ך ס\"ק ה'"))

    def test_the_authorities_the_writer_says_the_note_brings_choose_it(self):
        # שו"ת מהרש"ם ב, 186: "מדברי בעה"ת והרמב"ן שהובאו בש"ך חו"מ סי' ס"ו סקי"ג": 66:113
        # brings both (Sefaria's text, abridged), 66:13 neither; no quotation decides it.
        sk_cm = 'Siftei Kohen on Shulchan Arukh, Choshen Mishpat'
        notes = {f'{sk_cm} 66:13': "כיון שלא כתב כו'. כלומר שלא כתב לו וגם לא אמר לו כן בע\"פ וכן מוכרח לפרש "
                                   "ל' תשוב' הרא\"ש בטור לקמן ס\"ס רמ\"ח ע\"ש וכ\"כ בסמ\"ע ס\"ק י\"ד",
                 f'{sk_cm} 66:113': "ואם היה הלוה עני בשעת מכירה כו' בתשובת מבי\"ט ... וכן משמע להדיא בבעה\"ת "
                                    "שער נ\"א חלק ו' ... שאלתי את פי הרמב\"ן ז\"ל וזה אשר השיב לי כו'"}
        EXISTING.update(notes)
        self.addCleanup(EXISTING.difference_update, notes)
        texts = dict(notes)
        mock.patch.object(NoteRef, 'text', lambda self, lang: NS(text=texts.get(self.value, "")),
                          create=True).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, 'quote_evidence', lambda tokens, ref, **_: NS(proves=False, score=0)).start()
        mock.patch.object(lb, '_qe_holds_run', lambda tokens, ref: False).start()
        anchor = "בש\"ך חו\"מ סי' ס\"ו סקי\"ג"
        tail = " שדעת הרמב\"ן דכיון שהי' בידו לחקור על הדבר אינו בכלל מקח טעות"
        text = "וגם יש לדין מדברי בעה\"ת והרמב\"ן שהובאו " + anchor + tail
        self.assertEqual(find(text, anchor)[0].normal(), f'{sk_cm} 66:113')
        # Without the writer's "שהובאו" nothing chooses: the printed 13 stands.
        plain = "וגם יש לדין מדברי בעה\"ת והרמב\"ן ועיין " + anchor + tail
        self.assertEqual(find(plain, anchor)[0].normal(), f'{sk_cm} 66:13')
        # One of the named authorities is in neither note, or both notes bring them: no choice.
        self.assertEqual(find(text.replace('בעה\"ת', 'הרשב\"א'), anchor)[0].normal(), f'{sk_cm} 66:13')
        texts[f'{sk_cm} 66:13'] += " ובבעה\"ת והרמב\"ן"
        self.assertEqual(find(text, anchor)[0].normal(), f'{sk_cm} 66:13')
        # The names in the printed note alone keep it.
        texts[f'{sk_cm} 66:113'] = "ואם היה הלוה עני בשעת מכירה כו'"
        self.assertEqual(find(text, anchor)[0].normal(), f'{sk_cm} 66:13')

    def test_short_words_confirm_the_resolvers_hundred_only_inside_the_citation(self):
        # Shakh CM 66:34 and 66:134, Sefaria's text (abridged); the real quotation matcher.
        sk_cm = 'Siftei Kohen on Shulchan Arukh, Choshen Mishpat'
        notes = {f'{sk_cm} 66:34': "אם הודה לוי שפרעו כו'. בבעה\"ת שער נ\"א ח\"א כתב ע\"ז וז\"ל ומסתברא דוקא "
                                   "דלא כתוב ביה נאמנות אבל אם יש בו נאמנות מוציא ממנו בעל כרחו ואין הודאת המלוה "
                                   "מועלת כלום",
                 f'{sk_cm} 66:134': "ולכן בעל שסילק כו' דוקא בשעת חופה וכן מיירי במהרי\"ק שם ... בכותב לה "
                                    "ועודה ארוסה א\"נ בכותב לה בשעת כניסה אבל אחר נישואי' לא מהני סילוק כו' "
                                    "ומ\"ש בשעת כניסה לחופה מיירי בעודה ארוסה"}
        EXISTING.update(notes)
        self.addCleanup(EXISTING.difference_update, notes)
        mock.patch.object(NoteRef, 'text', lambda self, lang: NS(text=notes.get(self.value, "")),
                          create=True).start()
        mock.patch.object(lb, 'quote_target_segments', lambda ref: [
            (ref.normal(), lb.hebrew_quote_words(notes.get(ref.normal(), "")))]).start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(lb._QE_TARGET_CACHE.clear)
        lb._QE_TARGET_CACHE.clear()
        low, high = f'{sk_cm} 66:34', f'{sk_cm} 66:134'
        anchor = "הש\"ך בח\"מ סי' ס\"ו סקל\"ד"
        # אבני האפוד על אה"ע: the sentence the citation closes is 66:134's, as the resolver read it.
        avnei = ("ה' ברית אבות גופיה כתב שם דשנו ברואה דמרן לריבותא נקטיה אפי' משעת כניסה לחופה שכבר "
                 "מקודשת והוי סמוך לנישואין ולא נימא דהוי כלאחר נישואין קמ\"ל וכן פירש " + anchor
                 + " ומ\"מ מידי פלוגתא ל\"ן")
        self.assertEqual(find(avnei, anchor, None, high)[0].normal(), high)
        self.assertEqual(find(avnei, anchor, None, low)[0].normal(), low)
        self.assertEqual(find(avnei, anchor, None)[0].normal(), low)
        # The words that continue the citation in its sentence count as well.
        own = "עיין " + anchor + " דבשעת כניסה לחופה מיירי"
        self.assertEqual(find(own, anchor, None, high)[0].normal(), high)
        # Not the writer's next sentence, nor his own voice in the same one.
        for text in ("עיין " + anchor + ".", "עיין " + anchor + ". ולענ\"ד בשעת חופה יש לדון אחרת.",
                     "עיין " + anchor + ": ובשעת כניסה לחופה יש לדון אחרת.",
                     "עיין " + anchor + " ולענ\"ד בשעת כניסה לחופה יש לדון אחרת.",
                     "(עיין " + anchor + ") ובשעת כניסה לחופה יש לדון אחרת."):
            for resolver in (high, low, None):
                with self.subTest(text=text, resolver=resolver):
                    self.assertEqual(find(text, anchor, None, resolver)[0].normal(), low)
        # Not even words that prove one note: the next sentence neither chooses 134 ...
        proving = "עיין " + anchor + ". ולענ\"ד ומ\"ש בשעת כניסה לחופה מיירי בעודה ארוסה."
        self.assertTrue(lb.quote_evidence(lb.quote_after_citation(proving, proving.index(anchor) + len(anchor)),
                                          NoteRef(high)).proves)
        self.assertEqual(find(proving, anchor, None, low)[0].normal(), low)
        # ... nor vetoes the citation's own sentence with 34's words.
        vetoing = avnei + ". ולענ\"ד ואין הודאת המלוה מועלת כלום."
        self.assertEqual(find(vetoing, anchor, None, high)[0].normal(), high)

    def test_the_code_itself_is_left_to_its_commentator_path(self):
        code = NoteRef(f'{SK_YD} 66:6')
        code.value, code.index = "Shulchan Arukh, Choshen Mishpat 25:106", NS(title="Shulchan Arukh, Choshen Mishpat")
        code.sections = code.toSections = [25, 106]
        self.assertIsNone(lb.hundred_note_misread(code, 'בחו"מ סי\' כ"ה סק"ו', NoteRef))

    def test_a_commentator_named_earlier_in_the_sentence(self):
        # "גם השערי תשובה (...) הביא ... והדר תבריה לגזיזיה (בסימן תקפ"ב (סק"ה)": the
        # resolver's commentator, from context, is the sentence's subject.
        wrong = NoteRef(f'{SK_YD} 66:6')
        wrong.value, wrong.sections, wrong.toSections = f'{SK_YD} 66:106', [66, 106], [66, 106]
        anchor = 'בסימן ס"ו (סק"ו'
        lead = 'גם הש"ך (סוף סימן רס"ח [סקי"ג]) הביא להלכה דברי החיד"א, והדר תבריה לגזיזיה ('
        self.assertIs(lb.hundred_note_misread(wrong, anchor, NoteRef, None, lead[-40:]), False)
        sentence = lb._sentence_before(lead + anchor, len(lead))
        self.assertEqual(lb.hundred_note_misread(wrong, anchor, NoteRef, None, lead[-40:], sentence=sentence).normal(),
                         f'{SK_YD} 66:6')
        # Another commentator or writing named after it, or a sentence's end, keeps it dropped.
        for other in ('גם הש"ך הביא דברי הט"ז להלכה ולמעשה, והדר תבריה לגזיזיה (',
                      'גם הש"ך הביא דברי הב"י להלכה ולמעשה, והדר תבריה לגזיזיה (',
                      'גם הש"ך הביא כך. ועוד יש לעיין בזה מאד מאד בכל מקום (', ):
            self.assertNotIn('ש"ך', other[-40:])
            sentence = lb._sentence_before(other + anchor, len(other))
            with self.subTest(other=other):
                self.assertIs(lb.hundred_note_misread(wrong, anchor, NoteRef, None, other[-40:], sentence=sentence),
                              False)

    def test_a_commentarys_own_note_and_the_peri_megadim(self):
        ST = "Sha'arei Teshuvah on Shulchan Arukh, Orach Chayim"
        MZ_YD, MZ_OC = "Peri Megadim on Yoreh De'ah, Mishbezot Zahav", "Peri Megadim on Orach Chayim, Mishbezot Zahav"
        added = {ST, MZ_YD, MZ_OC}
        notes = {f'{ST} 8:7', f'{MZ_YD} 43:9', f'{MZ_YD} 108:8'}
        KNOWN_TITLES.update(added)
        EXISTING.update(notes)
        self.addCleanup(KNOWN_TITLES.difference_update, added)
        self.addCleanup(EXISTING.difference_update, notes)

        def misread(normal, note):
            ref = NoteRef(normal)
            ref.value = normal.rsplit(':', 1)[0] + f':{note}'
            ref.sections = ref.toSections = [ref.sections[0], note]
            return ref
        # "לקמן סק"ז" in Sha'arei Teshuvah on 8: the resolver's own note of the source needs no name.
        own = source(ST, ("Shulchan Arukh, Orach Chayim",), 8)
        self.assertEqual(lb.hundred_note_misread(misread(f'{ST} 8:7', 107), 'לקמן סק"ז', NoteRef, own).normal(),
                         f'{ST} 8:7')
        # Another source's unnamed note stays dropped (a self-reference linked to another work).
        self.assertIs(lb.hundred_note_misread(misread(f'{ST} 8:7', 107), 'לקמן סק"ז', NoteRef, source(siman=8)),
                      False)
        # The Peri Megadim: named, its section the resolver's when the source rivals it not.
        self.assertEqual(lb.hundred_note_misread(misread(f'{MZ_YD} 43:9', 109), 'משבצות זהב סימן מ"ג סק"ט',
                                                 NoteRef).normal(), f'{MZ_YD} 43:9')
        rae_oc = source("Gilyon Maharsha on Shulchan Arukh, Orach Chayim", ("Shulchan Arukh, Orach Chayim",), 263)
        self.assertIs(lb.hundred_note_misread(misread(f'{MZ_YD} 108:8', 108), 'משבצות זהב סי\' ק"ח סק"ח',
                                              NoteRef, rae_oc), False)
        self.assertEqual(lb.hundred_note_misread(misread(f'{MZ_YD} 108:8', 108), 'משבצות זהב יו"ד סי\' ק"ח סק"ח',
                                                 NoteRef, rae_oc).normal(), f'{MZ_YD} 108:8')

    def test_a_note_misread_as_one_hundred_more(self):
        wrong = NoteRef(f'{SK_YD} 66:6')
        wrong.value, wrong.sections, wrong.toSections = f'{SK_YD} 66:106', [66, 106], [66, 106]
        fixed = lb.hundred_note_misread(wrong, 'בש"ך יו"ד סי\' ס"ו סק"ו', NoteRef)
        self.assertEqual(fixed.normal(), f'{SK_YD} 66:6')
        self.assertIsNone(lb.hundred_note_misread(wrong, 'בש"ך סי\' ס"ו ס"ק ק"ו', NoteRef))  # printed 106
        self.assertIsNone(lb.hundred_note_misread(NoteRef(f'{SK_YD} 66:6'), 'סק"ו', NoteRef))
        missing = NoteRef(f'{SK_YD} 66:6')
        missing.value, missing.sections, missing.toSections = f'{SK_YD} 66:107', [66, 107], [66, 107]
        self.assertIs(lb.hundred_note_misread(missing, 'סי\' ס"ו סק"ז', NoteRef), False)  # no note 7: dropped
        self.assertIs(lb.hundred_note_misread(wrong, 'הש"ך שם סק"ו', NoteRef), False)  # the siman is history's
        # Without a printed siman, only the source commentary's own siman places it.
        self.assertIs(lb.hundred_note_misread(wrong, 'עש"ך סק"ו', NoteRef, source(siman=67)), False)
        self.assertEqual(lb.hundred_note_misread(wrong, 'עש"ך סק"ו', NoteRef, source(siman=66)).normal(), f'{SK_YD} 66:6')
        # Only a named se'if-katan commentator: its section printed, the source's own, or
        # else the resolver's, unless the source comments on another section it covers.
        self.assertEqual(lb.hundred_note_misread(wrong, 'בש"ך סי\' ס"ו סק"ו', NoteRef).normal(), f'{SK_YD} 66:6')
        self.assertIs(lb.hundred_note_misread(wrong, 'סי\' ס"ו סק"ו', NoteRef, source(siman=66),
                                              'ועיין מה שכתבתי '), False)
        self.assertIs(lb.hundred_note_misread(wrong, 'בש"ך ובדרכי משה יו"ד סי\' ס"ו סק"ו', NoteRef), False)
        # Its section spelled out, or printed before the commentator, counts.
        self.assertEqual(lb.hundred_note_misread(wrong, 'בש"ך ליורה דעה סי\' ס"ו סק"ו', NoteRef).normal(), f'{SK_YD} 66:6')
        self.assertEqual(lb.hundred_note_misread(wrong, 'ביו"ד סי\' ס"ו בש"ך סק"ו', NoteRef).normal(), f'{SK_YD} 66:6')
        sma = source("Me'irat Einayim on Shulchan Arukh, Choshen Mishpat", ("Shulchan Arukh, Choshen Mishpat",), 25)
        self.assertEqual(lb.hundred_note_misread(wrong, 'ביו"ד סי\' ס"ו בש"ך סק"ו', NoteRef, sma).normal(),
                         f'{SK_YD} 66:6')
        for title in ("Beit Yosef, Choshen Mishpat", "Tur, Yoreh De'ah", "Teshuvot HaRivash"):
            other = NoteRef(f'{SK_YD} 66:6')
            other.value, other.index = f'{title} 66:106', NS(title=title)
            other.sections = other.toSections = [66, 106]
            self.assertIs(lb.hundred_note_misread(other, 'ב"י חו"מ סי\' ס"ו סק"ו', NoteRef), False, title)


    def test_an_unprinted_section_is_the_resolvers_unless_the_source_rivals_it(self):
        # "הש"ך סי' שי"ג סק"ב" in a responsum, "בש"ך סק"ב" after "מיו"ד סימן שפ"ח ס"ב וסימן ת"ב"
        # in the Mishnah Berurah (QA of removed links, cards 27 and 55).
        wrong = NoteRef(f'{SK_YD} 66:6')
        wrong.value, wrong.sections, wrong.toSections = f'{SK_YD} 66:106', [66, 106], [66, 106]
        responsum = NS(index=NS(title="Divrei Yissachar", base_text_titles=[]), index_node=None, sections=[3])
        mishnah_berurah = source("Mishnah Berurah", ("Shulchan Arukh, Orach Chayim",), 38)
        sma = source("Me'irat Einayim on Shulchan Arukh, Choshen Mishpat", ("Shulchan Arukh, Choshen Mishpat",), 25)
        for src in (None, responsum, mishnah_berurah):  # no Shakh on Orach Chayim: no rival reading
            self.assertEqual(lb.hundred_note_misread(wrong, 'הש"ך סי\' ס"ו סק"ו', NoteRef, src).normal(),
                             f'{SK_YD} 66:6', src)
        # The Shakh on Choshen Mishpat, the source's own section, is as good a reading.
        self.assertIs(lb.hundred_note_misread(wrong, 'הש"ך סי\' ס"ו סק"ו', NoteRef, sma), False)
        # The section printed just before the siman, with a "מ" prefix, settles it.
        self.assertEqual(lb.hundred_note_misread(wrong, 'וסימן ס"ו בש"ך סק"ו', NoteRef, sma,
                                                 'כדמוכח מיו"ד סימן שפ"ח ס"ב ').normal(), f'{SK_YD} 66:6')
        # The other guards stand: the writer's own words, another writing, "שם".
        self.assertIs(lb.hundred_note_misread(wrong, 'סי\' ס"ו סק"ו', NoteRef, None, 'ועיין מה שכתבתי '), False)
        self.assertIs(lb.hundred_note_misread(wrong, 'בש"ך ובב"י סי\' ס"ו סק"ו', NoteRef), False)
        self.assertIs(lb.hundred_note_misread(wrong, 'הש"ך שם סק"ו', NoteRef), False)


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
        mock.patch.object(lb, 'quote_evidence', lambda tokens, ref, **_: NS(proves=True)).start()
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
        # A bracketed source note inside the prose: the words after it are the writer's own.
        self.assertEqual(self.found(f"וכן הסכימו האחרונים ({anchor}) רוצה להוכיח דלא מועיל", anchor),
                         f'{TZ_YD} 371:3')
        # An unbracketed citation runs into the words of the note it cites: "וז"ל ..."
        self.assertEqual(self.found(f"וכמ\"ש {anchor} וז\"ל רוצה להוכיח דלא מועיל", anchor), f'{TZ_YD} 371:4')
        self.assertEqual(self.found(f"וכמ\"ש {anchor} רוצה להוכיח דלא מועיל", anchor), f'{TZ_YD} 371:4')
        # ... but the writer's own voice after it is no quotation (QA: מרכבת המשנה 9726).
        self.assertEqual(self.found(f"וכמ\"ש {anchor} והא ודאי רוצה להוכיח", anchor), f'{TZ_YD} 371:3')
        self.printed_holds = True  # the printed note holds a run of the words itself
        self.assertEqual(self.found(text, anchor), f'{TZ_YD} 371:3')
        self.printed_holds = False
        self.assertEqual(self.found(f"({anchor}). רוצה להוכיח דלא מועיל", anchor), f'{TZ_YD} 371:3')
        self.proven = f'{TZ_YD} 371:9'  # too far to be another edition's number
        self.assertEqual(self.found(text, anchor), f'{TZ_YD} 371:3')


class UnnamedHeadingNoteTest(unittest.TestCase):
    """"(שם ס"ק ו') <quotation>" opening a comment: the quotation names the writer."""

    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        self.addCleanup(mock.patch.stopall)
        self.proving = {f'{TZ_YD} 371:6'}
        self.holding = set()
        mock.patch.object(lb, '_qe_may_prove', lambda tokens: True).start()
        mock.patch.object(lb, 'quote_evidence', lambda tokens, ref, **_: NS(proves=ref.normal() in self.proving)).start()
        mock.patch.object(lb, '_qe_holds_run', lambda tokens, ref: ref.normal() in self.holding | self.proving).start()
        EXISTING.add(f'{SK_YD} 371:6')
        self.addCleanup(EXISTING.discard, f'{SK_YD} 371:6')

    def found(self, text, anchor, src=source()):
        start = text.index(anchor)
        return lb.sa_commentator_note_ref(text, start, start + len(anchor), src, NoteRef)

    def test_the_proven_writer_is_linked(self):
        text = "<b>(שם ס\"ק ו') וכן אח\"כ צ\"ל ואותו של צד החצר נעול כו'. </b>לחנם הגיה"
        ref, start, end = self.found(text, "שם ס\"ק ו'")
        self.assertEqual((ref.normal(), text[start:end]), (f'{TZ_YD} 371:6', "שם ס\"ק ו'"))
        self.proving = {f'{SK_YD} 371:6'}
        self.assertEqual(self.found(text, "שם ס\"ק ו'")[0].normal(), f'{SK_YD} 371:6')

    def test_unproven_or_shared_or_misplaced_abstains(self):
        text = "<b>(שם ס\"ק ו') וכן אח\"כ צ\"ל ואותו של צד החצר נעול כו'. </b>לחנם הגיה"
        self.holding = {f'{SK_YD} 371:6'}  # the other writer holds a run of the words too
        self.assertIsNone(self.found(text, "שם ס\"ק ו'"))
        self.holding = set()
        self.proving = set()
        self.assertIsNone(self.found(text, "שם ס\"ק ו'"))
        self.proving = {f'{TZ_YD} 371:6'}
        self.assertIsNone(self.found("ועיין (שם ס\"ק ו') וכן אח\"כ", "שם ס\"ק ו'"))  # not a comment's opening
        self.assertIsNone(self.found(text, "שם ס\"ק ו'", src=None))
        self.assertIsNone(self.found(text, "שם ס\"ק ו'", src=source(siman=None)))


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

    def test_a_heading_shem_with_its_writer_is_not_sefaria_history(self):
        text = "<b>(שם בט\"ז ס\"ק ו') וכן אח\"כ צ\"ל כו'. </b>לחנם הגיה"
        anchor = "שם בט\"ז ס\"ק ו'"
        failed = citation(text, anchor, [('IBID', 'שם'), ('NUMBERED', 'בט"ז'), ('NUMBERED', "ס\"ק ו'")], failed=True)
        self.assertEqual(self.run_rows([(0, text, 'ctx')], {text: NS(resolved_refs=[failed])}),
                         [(0, anchor, f'{TZ_YD} 371:6')])

    def test_an_untagged_comment_opening_is_read_from_the_text(self):
        # The model tags nothing in the reported line's opening brackets.
        text = "<b>(סימן שע\"א בט\"ז ס\"ק ג') רוצה להוכיח דלא מועיל כו'. </b>ולפע\"ד זה אינו"
        self.assertEqual(self.run_rows([(0, text, 'ctx')], {text: NS(resolved_refs=[])}),
                         [(0, "סימן שע\"א בט\"ז ס\"ק ג'", f'{TZ_YD} 371:3')])
        for other in ("<b>(סימן קי\"ב בט\"ז ס\"ק ג' הגה\"ה) ולפ\"ז</b>",  # more than the address
                      "ועיין (סימן שע\"א בט\"ז ס\"ק ג') רוצה",  # not a comment's opening
                      "<b>(סימן ט\"ז ס\"ק ג') רוצה</b>"):  # a numeral
            self.assertEqual(self.run_rows([(0, other, 'ctx')], {other: NS(resolved_refs=[])}), [], other)

    def test_a_tagged_opening_keeps_the_models_decision(self):
        text = "<b>(סימן שע\"א בט\"ז ס\"ק ג') רוצה</b>"
        at = text.index('סימן')
        found = lb.sa_comment_opening_note(text, [], source(), NoteRef)
        self.assertEqual((found[0].normal(), text[found[1]:found[2]]), (f'{TZ_YD} 371:3', "סימן שע\"א בט\"ז ס\"ק ג'"))
        # Any citation of the model inside the brackets: its own path decided.
        self.assertIsNone(lb.sa_comment_opening_note(text, [(at, at + 9)], source(), NoteRef))
        # A citation elsewhere in the line does not.
        self.assertIsNotNone(lb.sa_comment_opening_note(text, [(len(text) - 6, len(text) - 4)], source(), NoteRef))
        self.assertIsNone(lb.sa_comment_opening_note(text, [], None, NoteRef))

    def test_a_dropped_misreading_still_reaches_the_printed_note(self):
        sk_cm = 'Siftei Kohen on Shulchan Arukh, Choshen Mishpat'
        text = "ועיין ח\"מ סי' ל\"ט וש\"ך סק\"מ. וקשיא לי"
        wrong = NoteRef(f'{sk_cm} 39:40')
        wrong.value, wrong.sections, wrong.toSections = f'{sk_cm} 41:140', [41, 140], [41, 140]
        rr = citation(text, 'וש"ך סק"מ', [('NAMED', 'וש"ך'), ('NUMBERED', 'סק"מ')], [wrong])
        resolver = NS(_ibid_history=NS(last_refs=[]), reset_ibid_history=lambda: None)
        linker = NS(_ref_resolver=resolver, bulk_link=lambda texts, **_: [NS(resolved_refs=[rr])])
        records, _ = lb.process_book(linker, lb.BookKey('Dicta', 'שו"ת'), [(0, text, None)],
                                     lambda _: None, lambda: None, context_ref_factory=NoteRef)
        self.assertEqual([(text[r.start:r.end], r.target_ref) for r in records], [('וש"ך סק"מ', f'{sk_cm} 39:40')])
        # Without the printed siman nothing places it: the misreading is dropped.
        text = "וקשיא לי ועיין בש\"ך סק\"מ שם"
        rr = citation(text, 'בש"ך סק"מ', [('NAMED', 'בש"ך'), ('NUMBERED', 'סק"מ')], [wrong])
        linker = NS(_ref_resolver=resolver, bulk_link=lambda texts, **_: [NS(resolved_refs=[rr])])
        records, _ = lb.process_book(linker, lb.BookKey('Dicta', 'שו"ת'), [(0, text, None)],
                                     lambda _: None, lambda: None, context_ref_factory=NoteRef)
        self.assertEqual(records, [])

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
