"""A book's links must not depend on how it is cut into transport batches.

PR #31 review (Otzaria/LinkerToOtzaria): the guards over a dropped bare portion word
and a restored "שם" history kept their state per process_batch call, the heading guard
waited for <hN> rows that transport_batches never sends, an address printed on a line
between the restore and the "שם" did not stop the history, and "(ל"ג א' וב')" crashed
the daf-list reader. Every scenario below runs the production path (process_book or
the checkpoint state) and compares it with the same book in one piece.
"""
import os
import re
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]

import link_books as lb  # noqa: E402
import test_bare_portion_name  # noqa: E402
import test_folded_daf_addresses  # noqa: E402
from test_recovery_evidence import QuoteFixtures, Verse, citation  # noqa: E402

NS = types.SimpleNamespace
BOOK = lb.BookKey("Sefaria", "ספר")
VAYECHI = "Genesis 47:28-50:26"


def vayechi():
    return test_bare_portion_name.PortionIbidBatchTest.portion("Genesis", (47, 28), (50, 26), VAYECHI)


def ref_factory(normal):
    return vayechi() if normal == VAYECHI else Verse(normal)


def portion_book():
    """An explicit verse, a line opened by a dropped portion word, then a bare "(שם)"."""
    lines = ["וירא ישראל את בני יוסף (בראשית מח ח)", "ויחי - ענין אחר לגמרי בזה",
             "ועוד דבר אחר בזה (שם)"]
    docs = [
        [citation(lines[0], "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                  [Verse("Genesis 48:8")])],
        [citation(lines[1], "ויחי", [("NAMED", "ויחי")], [vayechi()])],
        [citation(lines[2], "שם", [("IBID", "שם")], [Verse("Genesis 48:8")])],
    ]
    return lines, docs


def heading_book():
    """An explicit verse, a heading (never sent to the NER), a dropped portion word, "(שם)"."""
    lines = ["וירא ישראל את בני יוסף (בראשית מח ח)", "<h4>ילקוט ראובני</h4>",
             "דבר אחר בזה (ויחי)", "ועוד דבר אחר בזה (שם)"]
    docs = [
        [citation(lines[0], "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                  [Verse("Genesis 48:8")])],
        [],
        [citation(lines[2], "ויחי", [("NAMED", "ויחי")], [vayechi()])],
        [citation(lines[3], "שם", [("IBID", "שם")], [Verse("Genesis 48:8")])],
    ]
    return lines, docs


def unplaced_book(same_line):
    """A history restored over "(לך) [לי]", then "(ק"ד ע"ב)" no citation placed, then "(שם שם יג)"."""
    first = "וירא ישראל את בני יוסף (בראשית מח ח) ואמר (לך) [לי]"
    gap = 'דתנן התם (ק"ד ע"ב) חלצה'
    last = "ועוד בזה (שם שם יג)"
    lines = [" ".join((first, gap, last))] if same_line else [first, gap, last]
    explicit = citation(lines[0], "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                        [Verse("Genesis 48:8")])
    word = citation(lines[0], "לך", [("NAMED", "לך")], [Verse("Genesis 48:12")])
    ibid = citation(lines[-1], "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                    [Verse("Genesis 48:13")])
    docs = [[explicit, word, ibid]] if same_line else [[explicit, word], [], [ibid]]
    return lines, docs


def numbered_ibid(text):
    return citation(text, "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                    [Verse("Genesis 48:13")])


def portion_then_heading_book():
    """A portion word dropped BEFORE a heading, then "(שם שם יג)" under the heading (PR #31 review 2)."""
    lines, docs = portion_book()
    lines[2:] = ["<h4>מחבר אחר</h4>", "ועוד בזה (שם שם יג)"]
    docs[2:] = [[], [numbered_ibid(lines[3])]]
    return lines, docs


def emendation_after_heading_book(heading=True):
    """An emendation "(לך) [לי]" AFTER a heading restores the history from before it."""
    lines = ["וירא ישראל את בני יוסף (בראשית מח ח)",
             "<h4>מחבר אחר</h4>" if heading else "ועוד דברים", "ואמר (לך) [לי]", "ועוד בזה (שם שם יג)"]
    docs = [
        [citation(lines[0], "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                  [Verse("Genesis 48:8")])],
        [],
        [citation(lines[2], "לך", [("NAMED", "לך")], [Verse("Genesis 48:12")])],
        [numbered_ibid(lines[3])],
    ]
    return lines, docs


def history_after_heading_book():
    """The heading comes first: the verse, the emendation and the "שם" are one author's."""
    lines = ["<h4>מחבר אחר</h4>", "וירא ישראל את בני יוסף (בראשית מח ח)", "ואמר (לך) [לי]",
             "ועוד בזה (שם שם יג)"]
    docs = [
        [],
        [citation(lines[1], "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                  [Verse("Genesis 48:8")])],
        [citation(lines[2], "לך", [("NAMED", "לך")], [Verse("Genesis 48:12")])],
        [numbered_ibid(lines[3])],
    ]
    return lines, docs


def plain_heading_book(recurring=True):
    """"משנה תורה:" under an anthology whose tagged "משנה תורה" heading recurs (PR #31 review 3)."""
    lines, docs = portion_then_heading_book()
    lines[2] = "משנה תורה:"
    prefix = ["<h4>משנה תורה</h4>", "דברים", "<h4>משנה תורה</h4>", "דברים אחרים",
              "<h4>משנה תורה</h4>" if recurring else "<h4>מחבר שלישי</h4>", "<h4>ילקוט ראובני</h4>"]
    return prefix + lines, [[] for _ in prefix] + docs


class BatchBoundaryStateTest(QuoteFixtures, unittest.TestCase):
    def setUp(self):
        super().setUp()
        mock.patch.object(lb, "clause_names_elsewhere", return_value=False).start()
        mock.patch.object(lb, "_bp_portion_text", return_value="").start()
        # Sefaria's private resolver history is not what these tests exercise.
        mock.patch.object(lb.IbidContext, "resolve", lambda self, linker, invoke: invoke()).start()

    @staticmethod
    def linker(lines, docs):
        by_text = {text: NS(resolved_refs=refs) for text, refs in zip(lines, docs)}
        return NS(bulk_link=lambda texts, **kw: [by_text[t] for t in texts])

    def book(self, lines, docs, batch_lines):
        rows = [(i, text, None) for i, text in enumerate(lines)]
        with mock.patch.object(lb, "BATCH_LINES", batch_lines):
            records, _ = lb.process_book(self.linker(lines, docs), BOOK, rows, print, lambda: None,
                                         context_ref_factory=ref_factory)
        return [(r.line_index, r.target_ref) for r in records]

    def test_every_batch_cut_links_a_book_like_one_batch(self):
        for make in (portion_book, heading_book, lambda: unplaced_book(False), portion_then_heading_book,
                     emendation_after_heading_book, plain_heading_book):
            lines, docs = make()
            whole = self.book(lines, docs, 100)
            self.assertEqual(whole[1:], [], lines)
            self.assertEqual(whole[0][1], "Genesis 48:8", lines)
            for size in range(1, len(lines)):
                self.assertEqual(self.book(lines, docs, size), whole, (lines, size))

    def test_a_heading_the_ner_never_sees_still_ends_the_history(self):
        lines, docs = heading_book()
        rows = [(i, text, None) for i, text in enumerate(lines)]
        sent = [row for _, batch in lb.transport_batches(rows) for row in batch]
        self.assertNotIn(1, [li for li, _, _ in sent])  # the heading is not transported
        self.assertEqual(lb.heading_line_indices(rows), [1])
        self.assertEqual(self.book(lines, docs, 100), [(0, "Genesis 48:8")])

    def test_no_restored_history_reaches_back_across_a_heading(self):
        # Whatever restores it (a portion word dropped before the heading, an emendation
        # after it), the history from before an author heading ends there.
        self.assertEqual(self.book(*portion_then_heading_book(), 100), [(0, "Genesis 48:8")])
        self.assertEqual(self.book(*emendation_after_heading_book(), 100), [(0, "Genesis 48:8")])
        # Controls: without the heading, and with the heading before the whole run,
        # the emendation stays transparent and the "שם" continues the verse.
        self.assertEqual(self.book(*emendation_after_heading_book(heading=False), 100),
                         [(0, "Genesis 48:8"), (3, "Genesis 48:13")])
        lines, docs = history_after_heading_book()
        for size in (100, 1, 2, 3):
            self.assertEqual(self.book(lines, docs, size), [(1, "Genesis 48:8"), (3, "Genesis 48:13")], size)

    def test_a_plain_heading_line_the_labels_read_is_a_boundary_too(self):
        # "משנה תורה:" names the source of the lines under it once its tagged heading
        # recurs: one reading of the book gives that label and the history boundary.
        lines, docs = plain_heading_book()
        rows = [(i, text, None) for i, text in enumerate(lines)]
        self.assertEqual(lb.recurring_heading_labels(rows)[9], "משנה תורה")
        self.assertIn(8, lb.heading_line_indices(rows))
        for size in (100, 1, 2, 3):
            self.assertEqual(self.book(lines, docs, size), [(6, "Genesis 48:8")], size)
        # Its tagged spelling is the same boundary.
        lines[8] = "<h4>משנה תורה</h4>"
        self.assertEqual(self.book(lines, docs, 100), [(6, "Genesis 48:8")])
        # Control: where the tagged heading does not recur, the plain line labels
        # nothing and bounds nothing; the dropped portion word's history continues.
        lines, docs = plain_heading_book(recurring=False)
        rows = [(i, text, None) for i, text in enumerate(lines)]
        self.assertNotIn(9, lb.recurring_heading_labels(rows))
        self.assertNotIn(8, lb.heading_line_indices(rows))
        self.assertEqual(self.book(lines, docs, 100), [(6, "Genesis 48:8"), (9, "Genesis 48:13")])

    def test_an_address_on_a_line_between_stops_the_history_as_on_the_same_line(self):
        self.assertEqual(self.book(*unplaced_book(True), 100), [(0, "Genesis 48:8")])
        self.assertEqual(self.book(*unplaced_book(False), 100), [(0, "Genesis 48:8")])

    def test_the_state_survives_a_recycle_through_its_checkpoint(self):
        """Batch 1 resumed from batch 0's serialized state links as an unbroken run."""
        for make in (portion_book, lambda: unplaced_book(False), portion_then_heading_book,
                     emendation_after_heading_book, history_after_heading_book, plain_heading_book):
            lines, docs = make()
            rows = [(i, text, None) for i, text in enumerate(lines)]
            linker = self.linker(lines, docs)
            headings = lb.heading_line_indices(rows)
            for cut in range(1, len(rows)):
                first = lb.IbidContext()
                head = lb.process_batch(linker, BOOK, rows[:cut], print, context_ref_factory=ref_factory,
                                        ibid_context=first, heading_lines=headings)[0]
                state = first.state(BOOK, 0, rows[:cut], "d" * 64)
                resumed = lb.IbidContext()
                resumed.restore_state(state, ref_factory, BOOK, 0, rows[:cut], "d" * 64)
                for field in ("lemma_dropped", "history_restored", "history_stopped"):
                    self.assertEqual(getattr(resumed, field), getattr(first, field), field)
                self.assertEqual(resumed.portion_context is None, first.portion_context is None)
                tail = lb.process_batch(linker, BOOK, rows[cut:], print, context_ref_factory=ref_factory,
                                        ibid_context=resumed, heading_lines=headings)[0]
                self.assertEqual([(r.line_index, r.target_ref) for r in head + tail],
                                 self.book(lines, docs, 100), (lines, cut))

    def test_a_malformed_portion_state_is_refused(self):
        rows = [(0, "שורה", None)]
        context = lb.IbidContext()
        context.portion_context = (vayechi(), "ויחי", ("ענין",), 0)
        context.history_restored = (0, 4)
        state = context.state(BOOK, 0, rows, "d" * 64)
        restored = lb.IbidContext()
        restored.restore_state(state, ref_factory, BOOK, 0, rows, "d" * 64)
        self.assertEqual(restored.portion_context[1:], ("ויחי", ("ענין",), 0))
        self.assertEqual(restored.portion_context[0].normal(), VAYECHI)
        self.assertEqual(restored.history_restored, (0, 4))
        for broken in ({**state, "lemma_dropped": 1}, {**state, "history_stopped": None},
                       {**state, "portion_context": {"ref": VAYECHI}},
                       {**state, "portion_context": {**state["portion_context"], "line": -1}},
                       {**state, "history_restored": [0]}, {**state, "history_restored": [0, "4"]},
                       {k: v for k, v in state.items() if k != "portion_context"},
                       {**state, "schema": 5}):
            with self.assertRaises(RuntimeError):
                lb.IbidContext().restore_state(broken, ref_factory, BOOK, 0, rows, "d" * 64)


    def test_a_second_non_citation_does_not_revive_a_stopped_history(self):
        first = "וירא ישראל את בני יוסף (בראשית מח ח) ואמר (לך) [לי]"
        gap = 'דתנן התם (ק"ד ע"ב) חלצה ואמר (לך) [לי]'
        last = "ועוד בזה (שם שם יג)"
        lines = [first, gap, last]
        docs = [[citation(first, "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                          [Verse("Genesis 48:8")]),
                 citation(first, "לך", [("NAMED", "לך")], [Verse("Genesis 48:12")])],
                [citation(gap, "לך", [("NAMED", "לך")], [Verse("Genesis 48:12")])],
                [citation(last, "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                          [Verse("Genesis 48:13")])]]
        self.assertEqual(self.book(lines, docs, 100), [(0, "Genesis 48:8")])
        # The same text on one line: the second "(לך)" comes after the address.
        whole = " ".join(lines)
        second = whole.index("לך", whole.index("חלצה"))
        revived = citation(whole, "לך", [("NAMED", "לך")], [Verse("Genesis 48:12")])
        revived.raw_entity.span.range = (second, second + 2)
        same = [[citation(whole, "בראשית מח ח", [("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", "ח")],
                          [Verse("Genesis 48:8")]),
                 citation(whole, "לך", [("NAMED", "לך")], [Verse("Genesis 48:12")]), revived,
                 citation(whole, "שם שם יג", [("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", "יג")],
                          [Verse("Genesis 48:13")])]]
        one = [whole]
        self.assertEqual(self.book(one, same, 100), [(0, "Genesis 48:8")])


class IncrementalProbeTest(unittest.TestCase):
    """A context probe may not reuse lines past an added heading or unplaced address."""

    @staticmethod
    def delta(old_lines, new_lines, flags):
        import line_baseline as lbl
        old_full = [(i, t, None) for i, t in enumerate(old_lines)]
        old_flags = [flags[i] or lbl.moves_ibid_context(t) for i, t in enumerate(old_lines)]
        seams = lbl.ibid_seam_counts(old_full, old_flags, lb.transport_seams(old_full))
        return lbl.compute_line_delta(
            lbl.line_fingerprints(old_full), [(i, t, None) for i, t in enumerate(new_lines)],
            old_entities=dict(enumerate(old_flags)), old_book_context=True, old_ibid_seams=seams,
            batch_seams=lb.transport_seams)

    def test_an_added_or_dropped_context_line_relinks_the_whole_book(self):
        first, gap, last = unplaced_book(False)[0]
        heads = heading_book()[0]
        for old, new, flags in (([first, last], [first, gap, last], {0: True, 1: True}),
                                ([first, gap, last], [first, last], {0: True, 1: False, 2: True}),
                                ([heads[0], heads[2], heads[3]], heads, {0: True, 1: True, 2: True}),
                                (heads, [heads[0], heads[2], heads[3]], {0: True, 1: False, 2: True, 3: True})):
            delta = self.delta(old, new, flags)
            self.assertIsNone(delta.context_ranges, new)
            self.assertEqual(delta.reuse, (), new)

    def test_an_added_or_dropped_plain_heading_line_relinks_the_whole_book(self):
        import line_baseline as lbl
        lines = plain_heading_book()[0]
        self.assertTrue(lbl.moves_ibid_context("משנה תורה:"))
        without = lines[:8] + lines[9:]
        for old, new, entities in ((without, lines, (6, 7, 8)), (lines, without, (6, 7, 9))):
            delta = self.delta(old, new, {i: i in entities for i in range(len(old))})
            self.assertIsNone(delta.context_ranges, new)
            self.assertEqual(delta.reuse, (), new)

    def test_a_plain_added_line_still_probes(self):
        first, _gap, last = unplaced_book(False)[0]
        delta = self.delta([first, last], [first, "סתם שורה בלי כלום", last], {0: True, 1: True})
        self.assertIsNotNone(delta.context_ranges)

    def test_the_flag_covers_every_unplaced_address_the_engine_reads(self):
        import line_baseline as lbl
        for text in ('דתנן התם (ק"ד ע"ב) חלצה', "(קט״ו:)", "(דף י ע׳ א)", "<h2>פרק</h2>",
                     "(ק<small>\u05b4</small>\u05b4ד ע\"ב)"):
            if lb._BP_UNPLACED_DAF_RE.search(lb._fp_plain(text)) or lb.is_heading_line(text):
                self.assertTrue(lbl.moves_ibid_context(text), text)
        # An address read from the text, "שם" too, is what the next "שם" goes on from.
        for text in ("ועוד בזה (שם שם יג)", "כדאיתא [ברכות ה ע\"א]"):
            self.assertTrue(lbl.moves_ibid_context(text), text)
        # So is a page printed onto its "ד" (fused_daf_citations), with no bracket at all.
        for text in ('וכן מבואר בסוטה דל"ג ע"ב דבר', 'עי\' פסחים דקי״א ע״ב', 'בסוטה <b>דל"ג</b>', 'בסוטה <b>ד</b>ל"ג'):
            self.assertTrue(lbl.moves_ibid_context(text), text)
        for text in ("ועוד בזה שם שם יג", "ועוד דבר דוד דאמר"):
            self.assertFalse(lbl.moves_ibid_context(text), text)


    def test_every_printed_daf_moves_the_context(self):
        # The tractate printed at a daf is the work printed last for a later "שם", whether or
        # not the model tagged it, so a line plan must see it come and go.
        import line_baseline as lbl
        letters = "אבגדהוזחטיכלמנסעפצק"
        numerals = [n for n in ([a for a in letters] + [f'{a}"{b}' for a in letters for b in letters]
                                + [f'ק{a}"{b}' for a in letters for b in letters])
                    if lb._is_canonical_numeral(re.sub("[^א-ת]", "", n))]
        self.assertGreater(len(numerals), 150)
        seen = 0
        for numeral in numerals:
            for opened, closed in ("()", "[]"):
                for page in ("", "דף ", "ד' "):
                    for amud in ("", ".", ":", ' ע"א', ', ע"ב', ", א", " ב'", ' סע"ב'):
                        for tail in ("", "</small>", " "):
                            text = f"בברכות {opened}{page}{numeral}{amud}{tail}{closed} וכו'"
                            if lb._PAREN_DAF_PREFILTER_RE.search(lb._HTML_TAG_RE.sub("", text)):
                                match = lb._PAREN_DAF_BRACKET_RE.search(lb._HTML_TAG_RE.sub("", text))
                                if match and lb._paren_daf_address(match) is not None:
                                    seen += 1
                                    self.assertTrue(lbl.moves_ibid_context(text), text)
            if '"' in numeral and lb._numeral(numeral.replace('"', "")) >= 11:
                self.assertTrue(lbl.moves_ibid_context(f"כדאיתא ביבמות ד{numeral} הכי"), numeral)
        self.assertGreater(seen, 1000)

class BothAmudimTest(unittest.TestCase):
    def test_both_amudim_with_a_geresh_do_not_crash(self):
        fixture = test_folded_daf_addresses.FoldedDafAddressTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        for amudim in ("א' וב'", "א׳ וב׳", "ב' וא'", 'ע"א וע"ב', "א וב", "א' וב"):
            text = f'עיין זבחים (ל"ג {amudim})'
            first, second = amudim.split(" ")
            parts = [("NAMED", "זבחים"), ("NUMBERED", 'ל"ג'), ("NUMBERED", first), ("NUMBERED", second)]
            records = fixture.records(text, text[5:-1], parts, ["Zevachim 33a"])
            self.assertIsInstance(records, list, amudim)

    def test_the_amud_letter_is_read_through_its_geresh(self):
        members = lb.printed_daf_members("(ל\"ג א' וב')")[0]
        self.assertEqual(len(members), 1)
        self.assertTrue(members[0]["both"])


class Utf16OffsetTest(unittest.TestCase):
    def test_a_long_line_past_a_non_bmp_char_converts_in_linear_time(self):
        import time
        fixture = __import__("test_paren_daf_zparen").ParenDafTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        ner = [('דף ה\' ע"א', [("NUMBERED", 'דף ה\' ע"א')], ["Yevamot 5a"])]
        timings = []
        for prefix in ("", "\U0001F600 "):
            text = prefix + 'והכי אמרינן ובכתובות (דף ה\' ע"א) הכי ' + "דבר " * 6000
            started = time.perf_counter()
            linked = fixture.links(text, ner=ner)
            timings.append(time.perf_counter() - started)
            self.assertEqual(linked[:1], [('ובכתובות (דף ה\' ע"א)', "Ketubot 5a")])
        # Quadratic, the non-BMP line took ~100x the plain one; allow generous noise.
        self.assertLess(timings[1], 10 * timings[0] + 0.5)


    def test_many_records_past_a_non_bmp_char_convert_in_linear_time(self):
        import time
        fixture = __import__("test_paren_daf_zparen").ParenDafTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        timings = []
        for prefix in ("", "\U0001F600 "):
            text = prefix + "כדאמרינן בברכות (דף נא.) טרוקו גלי. " * 800
            started = time.perf_counter()
            linked = fixture.links(text)
            timings.append(time.perf_counter() - started)
            self.assertEqual(len(linked), 800)
        self.assertLess(timings[1], 3 * timings[0] + 0.2)

if __name__ == "__main__":
    unittest.main()
