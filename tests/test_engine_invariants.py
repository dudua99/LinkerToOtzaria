"""Properties every book must satisfy, checked on generated books.

Four reviews of PR #31 kept finding one kind of defect with one example each: the links
of a line depended on something they must not depend on (where a batch ends, which
line plan ran, what stands under another author's heading, a character outside the
BMP). A test per example closes that example only. Here random books are assembled
from every construction the history rules read, a fake resolver keeps Sefaria's
history (a titleless address is the previous citation's work, reset at each bulk call),
and the production path must satisfy, on each book:

- transport: the same links for every batch size, and after resuming from a checkpoint
  at every seam;
- incremental: after any one-line edit, the planned relink gives the full relink;
- causality: lines appended to a book change none of the links before them;
- offsets: a character outside the BMP moves spans by its width and changes no target;
- antecedent: a linked "שם" is in the work printed last before it, never in one that only
  a word spelling a portion's name, or a refuted reading, suggests;
- headings: what the engine itself dropped, restored or corrected above a heading may
  only withhold a link below it, never add one or choose its target.

LINKER_INVARIANT_BOOKS raises the number of generated books (default below), and
LINKER_INVARIANT_SEED moves them, so several processes can search different books.
"""
import contextlib
import os
import random
import re
import unittest
from unittest import mock

from test_recovery_evidence import NS, VERSES, QuoteFixtures, Verse, citation, lb  # sets the import path
import line_baseline as baseline
import test_bare_portion_name
import test_paren_daf_zparen as paren
from test_fused_daf_7720 import DafRef

BOOKS = int(os.environ.get("LINKER_INVARIANT_BOOKS", "400"))
SEED = int(os.environ.get("LINKER_INVARIANT_SEED", "0"))
BOOK = lb.BookKey("DictaToOtzaria", "ספר")
VAYECHI = "Genesis 47:28-50:26"
TRACTATES = {"כתובות": "Ketubot", "יבמות": "Yevamot", "שבת": "Shabbat"}
LETTERS = {"ה": 5, "ו": 6, "ז": 7, "נ": 50}


def portion():
    return test_bare_portion_name.PortionIbidBatchTest.portion("Genesis", (47, 28), (50, 26), VAYECHI)


def ref_factory(text):
    if text == VAYECHI:
        return portion()
    title = text.rsplit(" ", 1)[0]
    if title in ("Genesis", "Leviticus", "Exodus", "Numbers", "Deuteronomy"):
        try:
            return Verse(text)
        except ValueError as error:
            raise paren.InputError(text) from error
    return paren.sefaria_daf(text)


class SimulatedLinker:
    """Recognizes the constructions below and reads titleless ones from the last reference."""

    def __init__(self):
        outer = self
        self.last = []

        class History:
            @property
            def last_refs(self):
                return tuple(outer.last)

            @last_refs.setter
            def last_refs(self, ref):
                outer.last = (outer.last + [ref])[-3:]

        self._ref_resolver = NS(_ibid_history=History(), reset_ibid_history=self.reset)

    def reset(self):
        self.last = []

    PATTERN = re.compile(
        r"""בראשית\ מח\ (?P<verse>[א-ת]{1,2})
          |ויקרא\ טו\ (?P<levit>[א-ת]{1,2})
          |(?P<named>כתובות|יבמות|שבת)\ (?P<ndaf>[הוזנ])'\ ע"(?P<nside>[אב])
          |(?P<rashi>רש"י\ שם)
          |שם\ (?P<sdaf>[הוזנ])'\ ע"(?P<sside>[אב])
          |שם\ ע"(?P<side>[אב])
          |שם\ שם\ (?P<sverse>[א-ת]{1,2})
          |שם\ (?P<schapter>מח)\ (?P<cverse>[א-ת]{1,2})
          |(?P<shem>(?<=\()שם(?=\))|(?<=ועיין\ )שם)
          |דף\ (?P<daf>[הוזנ])'\ ע"(?P<dside>[אב])
          |(?P<portion>(?<![א-ת])ויחי)
          |(?P<old>(?<=\()לך(?=\)\ \[))""", re.X)

    def bulk_link(self, texts, **_kwargs):
        self._ref_resolver.reset_ibid_history()
        return [NS(resolved_refs=self.read(text)) for text in texts]

    def read(self, text):
        found = []
        for match in self.PATTERN.finditer(text):
            parts, target = self.interpret(match)
            try:
                refs = [ref_factory(target)] if target else []
            except (ValueError, paren.InputError):
                refs = []
            # citation() finds its anchor from the left: offset it past earlier copies.
            built = citation(" " * match.start() + text[match.start():], match.group(0), parts, refs, failed=not refs)
            span = built.raw_entity.span
            built.raw_entity.span = type(span)(text, *span.range)
            found.append(built)
            if refs:
                self._ref_resolver._ibid_history.last_refs = refs[0]
            else:
                self._ref_resolver.reset_ibid_history()  # as Sefaria after a failure
        return found

    def interpret(self, match):
        g, last = match.groupdict(), (self.last[-1] if self.last else None)
        title = last.index.title if last is not None else None
        base = title.replace("Rashi on ", "") if title else None
        amud = lambda daf, side: f"{LETTERS[daf]}{'a' if side == 'א' else 'b'}"  # noqa: E731
        bavli = base in TRACTATES.values()
        if g["verse"]:
            return ([("NAMED", "בראשית"), ("NUMBERED", "מח"), ("NUMBERED", g["verse"])],
                    f"Genesis 48:{lb._numeral(g['verse'])}")
        if g["levit"]:
            return ([("NAMED", "ויקרא"), ("NUMBERED", "טו"), ("NUMBERED", g["levit"])],
                    f"Leviticus 15:{lb._numeral(g['levit'])}")
        if g["named"]:
            return ([("NAMED", g["named"]), ("NUMBERED", f"{g['ndaf']}' ע\"{g['nside']}")],
                    f"{TRACTATES[g['named']]} {amud(g['ndaf'], g['nside'])}")
        if g["rashi"]:
            return ([("NAMED", 'רש"י'), ("IBID", "שם")],
                    f"Rashi on {last.normal().replace('Rashi on ', '')}" if bavli else None)
        if g["sdaf"]:
            return ([("IBID", "שם"), ("NUMBERED", f"{g['sdaf']}' ע\"{g['sside']}")],
                    f"{base} {amud(g['sdaf'], g['sside'])}" if bavli else None)
        if g["side"]:
            daf = re.search(r"(\d+)", last.normal()) if bavli else None
            return ([("IBID", "שם"), ("NUMBERED", f'ע"{g["side"]}')],
                    f"{base} {daf[1]}{'a' if g['side'] == 'א' else 'b'}" if daf else None)
        if g["sverse"]:
            return ([("IBID", "שם"), ("IBID", "שם"), ("NUMBERED", g["sverse"])],
                    f"Genesis 48:{lb._numeral(g['sverse'])}" if title == "Genesis" else None)
        if g["schapter"]:
            return ([("IBID", "שם"), ("NUMBERED", "מח"), ("NUMBERED", g["cverse"])],
                    f"{title} 48:{lb._numeral(g['cverse'])}" if title == "Genesis" else None)
        if g["shem"]:
            # Sefaria reads a "שם" after a range as the range's first verse.
            return [("IBID", "שם")], (None if last is None else "Genesis 47:28" if last.normal() == VAYECHI
                                      else last.normal())
        if g["daf"]:
            return ([("NUMBERED", f"דף {g['daf']}' ע\"{g['dside']}")],
                    f"{base} {amud(g['daf'], g['dside'])}" if bavli else None)
        if g["portion"]:
            return [("NAMED", "ויחי")], VAYECHI
        return [("NAMED", "לך")], "Genesis 48:12"


# Every construction whose reading depends on, or moves, the citation history.
PIECES = (
    "וירא ישראל את בני יוסף (בראשית מח ח)", "כתיב (בראשית מח יב)", "ועוד בזה (שם שם יג)",
    "ועוד דבר אחר בזה (שם)", "ועיין שם", 'ועיין שם ע"ב', "ועוד שם (שם ו' ע\"א)", 'ופירש רש"י שם',
    "ואם יטהר (ויקרא טו יט)", "ועוד בזה (שם מח יג)", "ויחי - ועוד נאמר בזה (שם מח ח)", "ויחי - ענין אחר לגמרי בזה", "דבר אחר בזה (ויחי)", "ואמר (לך) [לי]",
    "והכי אמרינן ובכתובות (דף ה' ע\"א) הכי", "והכי אמרינן ביבמות (דף ו' ע\"ב) הכי",
    "איתא בשבת (דף ז' ע\"א) הכי", "איתא במס' שבת (דף ה' ע\"ב) הכי", "כדאיתא ביבמות דל\"ג ע\"ב והכי", "כדאיתא בכתובות [ל\"ג ב'] הכי",
    "ופירש רש\"י בכתובות (דף נ' ע\"א) והר\"ש",
    "כדאיתא (כתובות ו' ע\"א)", "כדאיתא (יבמות ז' ע\"ב)",
    "ועוד אמרו בזה (דף ו' ע\"א)", "והתם (דף ז' ע\"ב)", "ועוד אמרו (דף נ' ע\"א)",
    'דתנן התם (ק"ד ע"ב) חלצה', 'עיין בזה (ל"ג א\' וב\')', "דברים בעלמא", "ועוד יש לומר בזה",
)
TITLELESS = tuple(piece for piece in PIECES if re.search(r"שם|\(דף|התם", piece) and "ובכתובות" not in piece
                  and "ביבמות" not in piece and "בשבת" not in piece)
HEADINGS = ("<h4>מחבר אחר</h4>", "<h4>משנה תורה</h4>", "<h3>ילקוט ראובני</h3>", "משנה תורה:")


def random_text(rng):
    """One to three constructions; titleless ones often, since they are what history decides."""
    return " ".join(rng.choice(TITLELESS if rng.random() < 0.4 else PIECES)
                    for _ in range(rng.choice((1, 1, 1, 2, 3))))


def random_line(rng):
    return rng.choice(HEADINGS) if rng.random() < 0.15 else random_text(rng)


def random_book(rng):
    lines = [random_line(rng) for _ in range(rng.randint(2, 9))]
    if rng.random() < 0.3:  # makes a plain "משנה תורה:" line a heading
        lines[:0] = ["<h4>משנה תורה</h4>", "דברים"] * 3
    return lines


def rows(lines):
    return [(index, text, None) for index, text in enumerate(lines)]


class EngineInvariantsTest(QuoteFixtures, unittest.TestCase):
    def setUp(self):
        paren.ParenDafTest.setUp(self)
        QuoteFixtures.setUp(self)
        mock.patch.object(lb, "clause_names_elsewhere", return_value=False).start()
        # Half of the verses are quoted by the generated lines, so "(שם)" past headings is both kept and withheld.
        mock.patch.object(lb, "_tanakh_ref_words", side_effect=lambda normal: (
            ("ועוד", "דבר", "אחר", "בזה") if int(re.findall(r"\d+", normal)[-1]) % 2 else ())).start()
        mock.patch.object(lb, "_bp_portion_text", side_effect=lambda normal: lb.bare_portion_words(
            "ויחי יעקב בארץ מצרים" if normal.startswith("Genesis 47:28") else VERSES.get(normal, ""))).start()
        mock.patch.object(lb, "_index_he_aliases", side_effect=lambda title: frozenset(
            name for name, known in TRACTATES.items() if known == title)).start()
        mock.patch.object(lb, "_prefix_stripped_names", side_effect=lambda name: (name[1:],)).start()
        # These compare a quotation with the chapter's text, which the fake chapters lack.
        mock.patch.object(lb, "paren_daf_misnumbered", return_value=False).start()

    @staticmethod
    def fail_log(message):
        raise AssertionError(message)

    def link(self, lines, size=100):
        with mock.patch.object(lb, "BATCH_LINES", size):
            records = lb.process_book(SimulatedLinker(), BOOK, rows(lines), self.fail_log, lambda: None,
                                      context_ref_factory=ref_factory)[0]
        return [(r.line_index, r.start, r.end, r.target_ref) for r in records]

    def resumed(self, lines, size):
        """The book in batches, each run by a new worker from the previous one's checkpoint."""
        book, state, links = rows(lines), None, []
        labels, headings = baseline.recurring_heading_labels(book), lb.heading_line_indices(book)
        previous = None
        with mock.patch.object(lb, "BATCH_LINES", size):
            for start, batch in lb.transport_batches(book):
                context = lb.IbidContext()
                if state is not None:
                    context.restore_state(state, ref_factory, BOOK, *previous, "s")
                records = lb.process_batch(SimulatedLinker(), BOOK, batch, self.fail_log, batch_start=start,
                                           context_ref_factory=ref_factory, ibid_context=context,
                                           heading_labels=labels, heading_lines=headings)[0]
                links += [(r.line_index, r.start, r.end, r.target_ref) for r in records]
                previous = (start, batch)
                state = context.state(BOOK, start, batch, "s")
        return links

    @staticmethod
    def flags(lines):
        """The NER producer's per-line flag, as next_book_state stores it."""
        return {i: bool(SimulatedLinker.PATTERN.search(text)) and not lb.is_heading_line(text)
                or baseline.moves_ibid_context(text) for i, text in enumerate(lines)}

    def relinked(self, old, new, size):
        """The links the incremental plan gives ``new``, reusing those of ``old``."""
        old_rows, new_rows, flags = rows(old), rows(new), self.flags(old)
        with mock.patch.object(lb, "BATCH_LINES", size):
            seams = baseline.ibid_seam_counts(old_rows, list(flags.values()), lb.transport_seams(old_rows))
            delta = baseline.compute_line_delta(
                baseline.line_fingerprints(old_rows), new_rows, prior_artifact_sha256="a" * 64, old_entities=flags,
                old_book_context=baseline.requires_book_context(old_rows), old_ibid_seams=seams,
                batch_seams=lb.transport_seams)
        sent = baseline.indices_from_ranges(delta.ner_ranges)
        if not delta.reuse or delta.context_ranges is not None and any(
                SimulatedLinker.PATTERN.search(new[i]) for i in sent):
            return self.link(new, size), False  # the whole book, or a probe that escalated to it
        moved = dict(delta.reuse)
        links = [(moved[line], *rest) for line, *rest in self.link(old, size) if line in moved]
        with mock.patch.object(lb, "BATCH_LINES", size):
            labels, headings = baseline.recurring_heading_labels(new_rows), lb.heading_line_indices(new_rows)
            for start, batch in lb.transport_batches(new_rows, sent):
                links += [(r.line_index, r.start, r.end, r.target_ref) for r in lb.process_batch(
                    SimulatedLinker(), BOOK, batch, self.fail_log, batch_start=start,
                    context_ref_factory=ref_factory, heading_labels=labels, heading_lines=headings)[0]]
        return sorted(links), True

    @contextlib.contextmanager
    def generated(self, seed):
        rng = random.Random(seed)
        lines = random_book(rng)
        with self.subTest(seed=seed, book=lines):
            yield rng, lines

    def test_batches_and_checkpoints_do_not_change_a_link(self):
        linked = 0
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (_rng, lines):
                whole = self.link(lines)
                linked += len(whole)
                for size in (1, 2, 3):
                    self.assertEqual(self.link(lines, size), whole, size)
                    self.assertEqual(self.resumed(lines, size), whole, size)
        self.assertGreater(linked, BOOKS)  # the books do exercise the engine

    def test_an_incremental_relink_equals_the_full_one(self):
        reused = 0
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (rng, lines):
                for _ in range(4):
                    at, edited = rng.randrange(len(lines)), list(lines)
                    kind = rng.choice(("replace", "insert", "delete", "neutral"))
                    if kind == "insert":
                        edited.insert(at, random_line(rng))
                    elif kind == "delete" and len(lines) > 1:
                        del edited[at]
                    elif kind == "neutral":
                        edited.insert(at, "הערה חדשה בלי מראה מקום")
                    else:
                        edited[at] = random_line(rng)
                    size = rng.choice((1, 2, 3, 100))
                    links, probe = self.relinked(lines, edited, size)
                    reused += probe
                    self.assertEqual(sorted(links), sorted(self.link(edited, size)), (kind, at, size, edited))
        self.assertGreater(reused, 0)  # some edits do take the reuse path

    def test_later_lines_do_not_change_earlier_links(self):
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (rng, lines):
                before = self.link(lines)
                # A heading may make an earlier plain "<work>:" line a heading: not appended here.
                longer = lines + [random_text(rng) for _ in range(2)]
                self.assertEqual([r for r in self.link(longer) if r[0] < len(lines)], before)

    PRINTED = re.compile(r'בראשית|ויקרא|דף|יבמות דל"ג|כתובות \[ל"ג|' + "|".join(TRACTATES))

    def test_a_linked_shem_is_in_the_work_printed_last(self):
        # A bare "(דף ו' ע"א)" prints no work and keeps Sefaria's reading; a "שם" after it continues that.
        # Nor does a "שם" follow "ביבמות דל"ג" or "בכתובות [ל"ג ב']", which the model did not tag: in the library the "שם"
        # after such an aside goes back to the main citation (docs/linker-issues-v44.md).
        works = {"בראשית": "Genesis", "ויקרא": "Leviticus", "דף": None, 'יבמות דל"ג': None,
                 'כתובות [ל"ג': None, **TRACTATES}
        checked = 0
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (_rng, lines):
                for line, start, end, target in self.link(lines):
                    if not re.search("(?<![א-ת])שם(?![א-ת])", lines[line][start:end]):
                        continue
                    # The words a line explains prove its "(שם מח ח)" (line_lemma_ref): as good as printed.
                    if lines[line].startswith(VERSES["Genesis 48:8"][:22]) and lines[line][start:end] == "שם מח ח":
                        self.assertEqual(target, "Genesis 48:8")
                        continue
                    before = "\n".join(
                        text.replace("(שם מח ח)", "(בראשית מח ח)") if text.startswith(VERSES["Genesis 48:8"][:22]) else text
                        for text in [*lines[:line], lines[line][:start]])
                    printed = [works[m[0]] for m in self.PRINTED.finditer(
                        re.sub(f"({'|'.join(TRACTATES)}) \\(דף", r"\1 ", before))]
                    if not printed or printed[-1] is None:
                        continue  # "ויחי - ... (שם מח ח)" with nothing before it: the portion's book
                    self.assertEqual(printed[-1:], [target.replace("Rashi on ", "").rsplit(" ", 1)[0]],
                                     (line, start, target))
                    checked += 1
        self.assertGreater(checked, 0)

    def test_books_the_search_once_found(self):
        ketubot, yevamot = "כדאיתא (כתובות ו' ע\"א)", "והכי אמרינן ביבמות (דף ו' ע\"ב) הכי"
        heading, rashi = "<h4>מחבר אחר</h4>", 'ופירש רש"י שם'
        for lines, expected in (
            # Sefaria read "(דף ו' ע"ב)" in Ketubot. Below the heading "רש"י שם" is neither the
            # refuted Ketubot's nor a continuation of the corrected record.
            ([ketubot, yevamot, heading, rashi], ["Ketubot 6a", "Yevamot 6b"]),
            ([ketubot, yevamot, rashi], ["Ketubot 6a", "Yevamot 6b", "Rashi on Yevamot 6b"]),
            # An unread "רש"י שם" prints no work: Yevamot is still the one printed last, so the
            # portion's name does not make "(שם מח ח)" Genesis.
            ([yevamot, heading, rashi, "ויחי - ועוד נאמר בזה (שם מח ח)"], ["Yevamot 6b"]),
            # A printed tractate that is linked to nothing (a writer's, below; one under another
            # work's section heading) is still the one printed last, and still refutes Sefaria's.
            (["וירא ישראל את בני יוסף (בראשית מח ח)", 'ופירש הר"ן ביבמות (דף ו\' ע"ב) הכי',
              "ויחי - ועוד נאמר בזה (שם מח ח)"], ["Genesis 48:8"]),
            # "והכי אמרינן" after the writer is the Gemara again.
            (["וירא ישראל את בני יוסף (בראשית מח ח)", rashi + " " + yevamot,
              "ויחי - ועוד נאמר בזה (שם מח ח)"], ["Genesis 48:8", "Yevamot 6b"]),
            (["<h4>משנה תורה</h4>"] * 3 + ["כדאיתא (יבמות ז' ע\"ב) איתא בשבת (דף ז' ע\"א) הכי",
                                          "<h3>ילקוט ראובני</h3>", rashi], []),
        ):
            with self.subTest(lines=lines):
                self.assertEqual([row[3] for row in self.link(lines)], expected)

    def test_the_engines_own_history_never_makes_a_link_below_a_heading(self):
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (rng, lines):
                below = [random_text(rng) for _ in range(2)]
                book = rows(lines + [rng.choice(HEADINGS[:3])] + below)
                labels, headings = baseline.recurring_heading_labels(book), lb.heading_line_indices(book)
                results = []
                for forget in (False, True):
                    linker, context = SimulatedLinker(), lb.IbidContext()
                    for part in (book[:len(lines)], book[len(lines) + 1:]):
                        part = [row for row in part if not lb.is_heading_line(row[1])]
                        if not part:
                            continue
                        records = lb.process_batch(linker, BOOK, part, self.fail_log, batch_start=part[0][0],
                                                   context_ref_factory=ref_factory, ibid_context=context,
                                                   heading_labels=labels, heading_lines=headings)[0]
                        if forget:  # keep Sefaria's history, forget only the engine's own state
                            context.lemma_dropped, context.portion_context = False, None
                            context.history_restored, context.history_stopped = False, False
                            context.printed_correction = None
                    results.append({(r.line_index, r.start, r.end, r.target_ref) for r in records})
                self.assertLessEqual(results[0], results[1])

    def test_a_character_outside_the_bmp_only_moves_offsets(self):
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (_rng, lines):
                shifted = [text if lb.is_heading_line(text) or text == "משנה תורה:" else "𝕏 " + text for text in lines]
                width = [3 if a != b else 0 for a, b in zip(lines, shifted)]
                plain = [text if a == text else "x " + a for a, text in zip(lines, shifted)]
                expected = [(i, s + (1 if width[i] else 0), e + (1 if width[i] else 0), t)
                            for i, s, e, t in self.link(plain)]
                self.assertEqual(self.link(shifted), expected)


if __name__ == "__main__":
    unittest.main()
