"""A chapter phrase before a parenthesized Bavli address (Otzaria/otzaria#7372).

"וקשה דבהמוכר בית (ב"ב דף סו.)": the NER joins a chapter name Sefaria spells otherwise
("המוכר את הבית") to the explicit address; the parenthesis stands on its own once the
lead is shown to be only a place in that same tractate.
"""
import os
import sys
import types
import unittest
from unittest import mock

sys.modules.setdefault("resource", types.SimpleNamespace(
    getrusage=lambda *_: types.SimpleNamespace(ru_maxrss=0), RUSAGE_SELF=0,
    getrlimit=lambda *_: (0, 0), setrlimit=lambda *_: None, RLIMIT_AS=0, RLIM_INFINITY=-1,
))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import link_books  # noqa: E402

_SEDER = {"Bava Batra": "Seder Nezikin", "Bava Metzia": "Seder Nezikin", "Zevachim": "Seder Kodashim",
          "Sanhedrin": "Seder Nezikin", "Shabbat": "Seder Moed", "Berakhot": "Seder Zeraim",
          "Kiddushin": "Seder Nashim", "Bava Kamma": "Seder Nezikin"}


def _index(title):
    return types.SimpleNamespace(title=title, categories=["Talmud", "Bavli", _SEDER[title]],
                                 dependence=None, base_text_titles=None)


class _Daf:
    """A Bavli Ref stand-in over amud numbers (2a = 3, 2b = 4, ...)."""

    def __init__(self, text):
        self.text = text
        title, _, pages = text.rpartition(" ")
        self.index = _index(title)
        first, _, last = pages.partition("-")
        self.pages = (self.amud(first), self.amud(last or first))
        if "-" not in text and not first[-1] in "ab":
            self.pages = (self.amud(first + "a"), self.amud(first + "b"))
        self.sections = [self.pages[0]]  # as Sefaria: 2a is section 3
        self.toSections = [self.pages[1]]

    @staticmethod
    def amud(daf):
        return int(daf[:-1]) * 2 - (1 if daf.endswith("a") else 0) if daf[-1] in "ab" else int(daf) * 2 - 1

    def is_range(self):
        return self.pages[0] != self.pages[1]

    def is_empty(self):
        return False

    def is_talmud(self):
        return True

    def normal(self):
        return self.text

    def overlaps(self, other):
        return (self.index.title == other.index.title
                and self.pages[0] <= other.pages[1] and other.pages[0] <= self.pages[1])


def _chapter(whole, *names, ordinal=None):
    spelled = set()
    for name in names:
        spelled.update({name, f"פרק {name}", f"פ' {name}", f"ר\"פ {name}", f"ס\"פ {name}", f"בבלי פרק {name}"})
    if ordinal:
        spelled.update({f"פ\"{ordinal}", f"רפ\"{ordinal}", f"ספ\"{ordinal}"})
    return _Daf(whole), frozenset(spelled)


_CHAPTERS = {
    "Bava Batra": (_chapter("Bava Batra 28a-60b", "חזקת הבתים", ordinal="ג"),
                   _chapter("Bava Batra 61a-73a", "המוכר את הבית", "הבית", ordinal="ד"),
                   _chapter("Bava Batra 73a-91b", "המוכר את הספינה", "הספינה", ordinal="ה")),
    "Bava Metzia": (_chapter("Bava Metzia 44a-60b", "הזהב", ordinal="ד"),
                    _chapter("Bava Metzia 75b-83a", "השוכר את האומנין", ordinal="ו"),
                    _chapter("Bava Metzia 103a-116a", "המקבל שדה מחבירו", ordinal="ט")),
    "Zevachim": (_chapter("Zevachim 36b-47a", "בית שמאי", ordinal="ד"),),
    "Sanhedrin": (_chapter("Sanhedrin 49b-68a", "ארבע מיתות", "ד' מיתות", ordinal="ז"),
                  _chapter("Sanhedrin 23a-31b", "זה בורר", ordinal="ג")),
    "Shabbat": (_chapter("Shabbat 107a-111b", "שמונה שרצים", ordinal="יד"),
                _chapter("Shabbat 96a-102a", "הזורק", ordinal="יא")),
    "Berakhot": (_chapter("Berakhot 2a-13a", "מאימתי", ordinal="א") + (),),
    "Kiddushin": (_chapter("Kiddushin 2a-41a", "האשה נקנית", ordinal="א"),),
    "Bava Kamma": (_chapter("Bava Kamma 36a-46a", "שור שנגח ד' וה'", "ארבעה וחמשה", ordinal="ד"),
                   _chapter("Bava Kamma 46a-55a", "שור שנגח את הפרה", "הפרה", ordinal="ה")),
}
# Berakhot's first chapter is "פ"ק" too.
_CHAPTERS["Berakhot"] = ((_CHAPTERS["Berakhot"][0][0], _CHAPTERS["Berakhot"][0][1] | {'פ"ק'}),)
_KIDDUSHIN_1 = _CHAPTERS["Kiddushin"][0]
_CHAPTERS["Kiddushin"] = ((_KIDDUSHIN_1[0], _KIDDUSHIN_1[1] | {'פ"ק'}),)
_ALIASES = {"Bava Batra": ("ב\"ב", "בבא בתרא"), "Bava Metzia": ("ב\"מ", "בבא מציעא"), "Zevachim": ("זבחים",),
            "Sanhedrin": ("סנהדרין",), "Shabbat": ("שבת",), "Berakhot": ("ברכות",),
            "Kiddushin": ("קידושין", "קדושין"), "Bava Kamma": ("ב\"ק", "בבא קמא")}


def _phrase(lead, target):
    books = tuple((title, _ALIASES[title], chapters) for title, chapters in _CHAPTERS.items())
    with mock.patch.object(link_books, "_bavli_chapter_books", lambda: books), \
            mock.patch.object(link_books, "_book_chapters", lambda title: _CHAPTERS.get(title, ())):
        found = link_books.chapter_phrase_chapters(lead, _Daf(target))
    return None if found is None else [c.normal() for c in found]


class ChapterPhraseTest(unittest.TestCase):
    def test_the_reported_lead_names_the_chapter_of_its_address(self):
        self.assertEqual(_phrase("דבהמוכר בית ", "Bava Batra 66a"), ["Bava Batra 61a-73a"])

    def test_printed_variants_of_a_chapter_name(self):
        for lead, target, chapter in [
            ("בהמקבל ", "Bava Metzia 110b", "Bava Metzia 103a-116a"),         # a truncation
            ("דפ' האומנין ", "Bava Metzia 79a", "Bava Metzia 75b-83a"),       # its last word, a "ד" prefix
            ("ודפ' האומנים ", "Bava Metzia 79a", "Bava Metzia 75b-83a"),      # ם for ן
            ("בזבחים פ' ב\"ש ", "Zevachim 45b", "Zevachim 36b-47a"),          # the tractate, initials
            ("בפרק ד' מיתות ", "Sanhedrin 56a", "Sanhedrin 49b-68a"),
            ("בפ' ח' שרצים ", "Shabbat 109a", "Shabbat 107a-111b"),           # a numeral for a number word
            ("בגמרא בפ' המוכר ", "Bava Batra 66a", "Bava Batra 61a-73a"),     # a genre word
            ("בפ\"ק דברכות ", "Berakhot 5a", "Berakhot 2a-13a"),               # an ordinal and its tractate
            ("ובקדושין פ\"ק ", "Kiddushin 39b", "Kiddushin 2a-41a"),
            ("<b>בפרק</b> שור שנגח ", "Bava Kamma 40b", "Bava Kamma 36a-46a"),
            ("בורר ", "Sanhedrin 29b", "Sanhedrin 23a-31b"),                    # the NER cut "זה"
        ]:
            with self.subTest(lead=lead):
                self.assertEqual(_phrase(lead, target), [chapter])

    def test_an_unknown_name_after_a_chapter_word_does_not_block_the_address(self):
        self.assertEqual(_phrase("בגמרא בפ' יו\"ט ", "Bava Batra 66a"), [])
        self.assertEqual(_phrase("בפרק השותפין ", "Bava Batra 8a"), [])

    def test_a_named_chapter_that_misses_the_address_contradicts_it(self):
        for lead, target in [("דבהמוכר בית ", "Bava Batra 30a"), ("בפ' ב\"ש ", "Zevachim 50a"),
                             ("בפ\"ק דברכות ", "Berakhot 20a"), ("בפרק ד' מיתות ", "Sanhedrin 40a"),
                             ("בפרק הספינה ", "Bava Batra 66a")]:
            with self.subTest(lead=lead):
                self.assertIsNone(_phrase(lead, target))

    def test_another_tractate_in_the_lead_is_rejected(self):
        for lead, target in [("בשבת פ' הזורק ", "Bava Batra 66a"), ("בפ\"ק דשבת ", "Berakhot 5a"),
                             ("בפרק הזהב ", "Shabbat 98a"), ("במס' שבת בפ' המוכר ", "Bava Batra 66a")]:
            with self.subTest(lead=lead):
                self.assertIsNone(_phrase(lead, target))

    def test_a_writer_a_work_or_an_ibid_is_never_a_chapter(self):
        for lead in ("והרמב\"ן בפרק המוכר ", "ברש\"י פ' המוכר את הבית ", "בתוס' פ' המוכר ",
                     "שם בפרק המוכר ", "בירושלמי פ' המוכר ", "בפ' המוכר ברש\"י ", "בפרק חזקת בתוספות ",
                     "בספר הישר בפרק המוכר ", "ובנמוקי יוסף בפרק המוכר "):
            with self.subTest(lead=lead):
                self.assertIsNone(_phrase(lead, "Bava Batra 66a"))

    def test_a_bare_word_must_be_one_of_the_tractates_chapters(self):
        for lead in ("ומבוארים ", "בית ", "ביבמות ", "ב\"ב ", "גמרא ", "את "):
            with self.subTest(lead=lead):
                self.assertIsNone(_phrase(lead, "Bava Batra 66a"))

    def test_a_number_names_a_chapter_only_through_sefarias_ordinals(self):
        self.assertIsNone(_phrase("בפרק ד' ", "Sanhedrin 56a"))
        self.assertIsNone(_phrase("פרק ב ", "Bava Batra 66a"))
        self.assertEqual(_phrase("בפ\"ד ", "Bava Batra 66a"), ["Bava Batra 61a-73a"])
        self.assertIsNone(_phrase("בפ\"ה ", "Bava Batra 66a"))

    def test_only_a_bavli_daf_is_read(self):
        ref = _Daf("Bava Batra 66a")
        ref.index = types.SimpleNamespace(title="Rashbam on Bava Batra", dependence="Commentary",
                                          categories=["Talmud", "Bavli", "Rishonim on Talmud"],
                                          base_text_titles=["Bava Batra"])
        self.assertIsNone(link_books.chapter_phrase_chapters("בפרק המוכר ", ref))
        self.assertIsNone(_phrase("דבהמוכר בית ", "Bava Batra 61a-73a"))
        self.assertIsNone(_phrase("דבהמוכר בית ", "Bava Batra 66b-67a"))

    def test_a_whole_daf_is_one_address(self):
        self.assertEqual(_phrase("דבהמוכר בית ", "Bava Batra 66"), ["Bava Batra 61a-73a"])


class _Span:
    def __init__(self, start, end, text=""):
        self.range = (start, end)
        self.text = text


class _Part:
    def __init__(self, type_name, start, end, text):
        self.type = types.SimpleNamespace(name=type_name)
        self.span = _Span(start, end)
        self.text = text

    def realign_to_new_raw_ref(self, _old, _new):
        return self


class ReportedLineTest(unittest.TestCase):
    """The reported Tosafot on Eruvin 31a sentence, linked by process_batch."""

    SENTENCE = "וקשה דבהמוכר בית (ב\"ב דף סו.) אומר שאני פשוטי כלי עץ"

    def records(self, content, lead_outside=False, target="Bava Batra 66a", daf="סו."):
        start = content.index("דבהמוכר")
        end = content.index(daf) + len(daf)
        text = content[start:end]
        parts = []
        cursor = 0
        for kind, part in (("NAMED", "דבהמוכר בית"), ("NAMED", "ב\"ב"), ("NUMBERED", "דף " + daf)):
            at = text.index(part, cursor)
            parts.append(_Part(kind, at, at + len(part), part))
            cursor = at + len(part)
        first = parts[1].span.range[0]
        raw = types.SimpleNamespace(span=_Span(start, end, text), raw_ref_parts=parts, lang="he",
                                    subspan=lambda _parts: _Span(start + first, end))
        rr = types.SimpleNamespace(resolution_failed=True, raw_entity=raw)
        resolved = types.SimpleNamespace(is_ambiguous=False, ref=_Daf(target), context_type=None)
        linker = types.SimpleNamespace(
            _ref_resolver=types.SimpleNamespace(resolve_raw_ref=lambda *_: resolved),
            bulk_link=lambda *_a, **_k: [types.SimpleNamespace(resolved_refs=[rr])])
        ref_part = types.ModuleType("sefaria.model.linker.ref_part")
        ref_part.RawRef = lambda *args: args
        books = tuple((title, _ALIASES[title], chapters) for title, chapters in _CHAPTERS.items())
        with mock.patch.dict(sys.modules, {"sefaria": types.ModuleType("sefaria"),
                                           "sefaria.model": types.ModuleType("sefaria.model"),
                                           "sefaria.model.linker": types.ModuleType("sefaria.model.linker"),
                                           "sefaria.model.linker.ref_part": ref_part}), \
                mock.patch.multiple(link_books, _bavli_chapter_books=lambda: books,
                                    _book_chapters=lambda title: _CHAPTERS.get(title, ()),
                                    lead_names_other_works=lambda *_a, **_k: lead_outside,
                                    chapter_led_citation=lambda *_a, **_k: None):
            records = link_books.process_batch(linker, link_books.BookKey("Sefaria", "תוספות על עירובין"),
                                               [(0, content, None)], lambda _line: None,
                                               context_ref_factory=_Daf)[0]
        return [(r.target_ref, content[r.start:r.end]) for r in records]

    def test_the_address_is_linked(self):
        self.assertEqual(self.records(self.SENTENCE), [("Bava Batra 66a", "ב\"ב דף סו.")])

    def test_an_unrelated_sentence_before_or_after_changes_nothing(self):
        for content in ("ועוד יש לומר דבר אחר בזה. " + self.SENTENCE,
                        self.SENTENCE + " ועוד יש לומר דבר אחר בזה.",
                        "ועוד. " + self.SENTENCE + " ושם."):
            with self.subTest(content=content):
                self.assertEqual(self.records(content), [("Bava Batra 66a", "ב\"ב דף סו.")])

    def test_a_contradicting_address_is_not_linked(self):
        content = self.SENTENCE.replace("סו.", "ל.")
        self.assertEqual(self.records(content, target="Bava Batra 30a", daf="ל."), [])

    def test_a_lead_already_accepted_keeps_its_link(self):
        self.assertEqual(self.records(self.SENTENCE, lead_outside=True), [("Bava Batra 66a", "ב\"ב דף סו.")])


if __name__ == "__main__":
    unittest.main()
