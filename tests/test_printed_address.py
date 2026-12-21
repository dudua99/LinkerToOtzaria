"""The shared pass over brackets that hold nothing but complete printed addresses."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import link_books as lb


class _Ref:
    def __init__(self, name):
        self.name = name
        self.index = type("Index", (), {"title": name.rsplit(" ", 1)[0]})()

    def normal(self):
        return self.name


def _letters(bracket, pos, prev):
    """A toy family: "אב 3" -> Ref("אב 3"); a bare number continues the previous book."""
    import re
    match = re.compile(r"(?:(?P<book>[א-ת]{2}) )?(?P<n>\d+)").match(bracket.text, pos, bracket.close)
    if match is None or not (match["book"] or prev):
        return
    book = match["book"] or prev[1]
    yield match.end(), ("toy", book, match["n"]), lambda: _Ref(f"{book} {match['n']}")


class PrintedAddressCoreTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, "_PA_FAMILIES", (_letters,)).start()

    def cites(self, text, taken=(), rejected=()):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.printed_address_citations(
            text, taken, _Ref, rejected=rejected)]

    def test_view_offsets(self):
        text = "א<b>ב</b>&nbsp;ג׳׳ד <br>\u05d4\u05b8ו״ז''ח־ט"
        view, at = lb._pa_view(text)
        self.assertEqual(view, 'אב ג"ד  הו"ז"ח-ט')
        self.assertEqual(len(view), len(at))
        for i, char in enumerate(view):
            if "א" <= char <= "ת":
                self.assertEqual(text[at[i]], char)

    def test_brackets_innermost_balanced(self):
        text = "א) (ב (ג) ד) [ה (ו] ז)"
        self.assertEqual([text[a:b + 1] for a, b in lb._pa_brackets(text)], ["(ג)"])

    def test_whole_bracket_must_parse(self):
        self.assertEqual(self.cites("טקסט (אב 3)"), [("אב 3", "אב 3")])
        self.assertEqual(self.cites("טקסט [עיין <b>אב 3</b>, 4; גד 5 ועוד]"),
                         [("אב 3", "אב 3"), ("4", "אב 4"), ("גד 5", "גד 5")])
        for text in ("(אב 3 בדה\"ס)", "(בדה\"ס אב 3)", "(אב 3, הערה)", "אב 3", "(אב 3", "אב 3)", "()", "( )", "(;)"):
            self.assertEqual(self.cites(text), [], text)

    def test_a_space_joins_only_where_the_family_allows_it_and_the_book_changes(self):
        self.assertEqual(self.cites("(אב 3 גד 5)"), [])
        with mock.patch.object(lb, "_PA_SPACED_LISTS", frozenset({"toy"})):
            self.assertEqual(self.cites("(אב 3 גד 5)"), [("אב 3", "אב 3"), ("גד 5", "גד 5")])
            for text in ("(אב 3 5)", "(אב 3 אב 5)", "(אב 3 הערה)"):
                self.assertEqual(self.cites(text), [], text)

    def test_lead_words_drop_a_glued_note_number(self):
        text = "וכתב הטומאה12ובתוספתא {ותוס' (אב 3)"
        bracket = lb._PrintedBracket(text, text.index("("), len(text) - 1, text, text.index("("), len(text) - 1,
                                     _Ref, None, "", None)
        self.assertEqual(bracket.lead_words[-2:], ["ובתוספתא", "ותוס'"])
        self.assertIsNone(bracket.tagged)

    def test_taken_and_rejected(self):
        text = "(אב 3, גד 5)"
        self.assertEqual(self.cites(text, taken=[(1, 3)]), [("גד 5", "גד 5")])
        self.assertEqual(self.cites(text, rejected=[(1, 5)]), [("גד 5", "גד 5")])
        self.assertEqual(self.cites(text, rejected=[(1, 3)]), [("אב 3", "אב 3"), ("גד 5", "גד 5")])

    def test_two_families_that_disagree_cancel(self):
        def other(bracket, pos, prev):
            for end, key, resolve in _letters(bracket, pos, prev):
                yield end, ("other", *key[1:]), lambda resolve=resolve: _Ref("אחר " + resolve().name)
        with mock.patch.object(lb, "_PA_FAMILIES", (_letters, other)):
            self.assertEqual(self.cites("(אב 3)"), [])
        with mock.patch.object(lb, "_PA_FAMILIES", (_letters, _letters)):
            self.assertEqual(self.cites("(אב 3)"), [("אב 3", "אב 3")])

    def test_odd_input_never_raises(self):
        for text in ("(" * 3000, ")" * 3000, "[(" * 1500 + ")]" * 1500, "(<b", "(&", "((((אב 3))))", "\U0001F600(אב 3)",
                     "(אב\r\n3)", "(''״׳)", "", "(" + "אב 3, " * 400 + ")"):
            lb.printed_address_citations(text, (), _Ref)


if __name__ == "__main__":
    unittest.main()
