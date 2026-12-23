import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))

from line_baseline import (  # noqa: E402
    build_line_baseline,
    compute_line_delta,
    indices_from_ranges,
    line_fingerprint,
    line_fingerprints,
    placed_by_daf_headings,
    plan_changed_books,
    requires_book_context,
    validate_baseline_identity,
)
from linker_artifact import (  # noqa: E402
    BookKey,
    LinkRecord,
    book_key_to_relpath,
    content_hash,
    read_artifact,
    write_artifact,
)
import link_books  # noqa: E402


def snapshot(path, rows):
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE lines_snapshot("
        "source_name TEXT, canonical_he_title TEXT, line_index INTEGER, content TEXT, context_ref TEXT)"
    )
    connection.executemany("INSERT INTO lines_snapshot VALUES(?,?,?,?,?)", [
        (*row, row[1]) for row in rows
    ])
    connection.commit()
    connection.close()


# Every book is contextual (requires_book_context): its lines are reused only by a
# context probe, which needs the prior pass's NER-entity flags and transport seams.
def no_entities(_book, rows):
    return [False] * len(rows), []


def no_seams(_rows):
    return []


class LineBaselineTest(unittest.TestCase):
    BOOK = BookKey("Source", "ספר")

    def test_delta_reuses_stable_and_moved_identical_lines(self):
        old = [
            (0, line_fingerprint("א", "ספר")),
            (1, line_fingerprint("ב", "ספר")),
            (2, line_fingerprint("ג", "ספר")),
        ]
        current = [(0, "א", "ספר"), (1, "חדש", "ספר"), (2, "ג", "ספר"), (3, "ב", "ספר")]
        # Without the prior pass's flags nothing is reused; with them (no entity line),
        # a context probe reuses the stable and the moved lines.
        self.assertEqual(compute_line_delta(old, current).reuse, ())
        delta = compute_line_delta(old, current, old_entities={0: False, 1: False, 2: False},
                                   old_book_context=True, old_ibid_seams=[], batch_seams=no_seams)
        self.assertEqual(delta.reuse, ((0, 0), (2, 2), (1, 3)))
        self.assertEqual(indices_from_ranges(delta.ner_ranges), {1})
        self.assertEqual(delta.reused_line_count + delta.ner_line_count, len(current))

    def test_identical_relative_text_at_new_context_is_not_reused(self):
        old = [(4, line_fingerprint("ראה לקמן", "ברכות א, א"))]
        delta = compute_line_delta(old, [(4, "ראה לקמן", "ברכות ב, א")])
        self.assertEqual(delta.reuse, ())
        self.assertEqual(indices_from_ranges(delta.ner_ranges), {4})

    def test_ibid_book_is_relinked_as_a_whole_context(self):
        old = [
            (0, line_fingerprint("בראשית ל א", "ספר")),
            (1, line_fingerprint("שם שם יד", "ספר")),
        ]
        delta = compute_line_delta(old, [
            (0, "בראשית ל ב", "ספר"),
            (1, "שם שם יד", "ספר"),
        ])
        self.assertEqual(delta.reuse, ())
        self.assertEqual(indices_from_ranges(delta.ner_ranges), {0, 1})

    def test_release_baseline_identity_and_per_book_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / "artifacts").mkdir()
            old_snapshot = repo / "old.db"
            snapshot(old_snapshot, [
                ("Source", "ספר", 0, "א"),
                ("Source", "ספר", 1, "ב"),
                ("Source", "ספר", 2, "ג"),
            ])
            artifact = repo / book_key_to_relpath(self.BOOK)
            write_artifact(artifact, [
                LinkRecord(
                    self.BOOK, 0, 0, 1, "Genesis 1:1",
                    source_hash=content_hash("א"),
                )
            ])
            baseline_hashes = {("Source", "ספר"): "1" * 16}
            build_line_baseline(
                str(old_snapshot),
                str(repo / "line-baseline"),
                current_hashes=baseline_hashes,
                snapshot_sha256="2" * 64,
                engine_fingerprint="engine-v1",
                artifacts_root=str(repo / "artifacts"),
                book_state=no_entities,
            )
            self.assertTrue(validate_baseline_identity(
                str(repo / "line-baseline"),
                snapshot_sha256="2" * 64,
                engine_fingerprint="engine-v1",
                book_count=1,
            ))
            new_snapshot = repo / "new.db"
            snapshot(new_snapshot, [
                ("Source", "ספר", 0, "א"),
                ("Source", "ספר", 1, "חדש"),
                ("Source", "ספר", 2, "ג"),
            ])
            plans, reused, ner = plan_changed_books(
                str(new_snapshot),
                [self.BOOK],
                baseline_root=str(repo / "line-baseline"),
                baseline_hashes=baseline_hashes,
                baseline_identity_valid=True,
                batch_seams=no_seams,
            )
            delta = plans[("Source", "ספר")]
            self.assertEqual((reused, ner), (2, 1))
            self.assertIsNotNone(delta.prior_artifact_sha256)

            # A bad committed book hash disables only this optimisation; correctness
            # falls back to NER for every current line.
            plans, reused, ner = plan_changed_books(
                str(new_snapshot),
                [self.BOOK],
                baseline_root=str(repo / "line-baseline"),
                baseline_hashes={("Source", "ספר"): "f" * 16},
                baseline_identity_valid=True,
                batch_seams=no_seams,
            )
            self.assertEqual((reused, ner), (0, 3))

    def test_a_line_whose_heading_label_changes_is_not_reused(self):
        """A third "<h4>רש"י</h4>" below a line makes it Rashi's words (and removing one
        unmakes them): the line is re-resolved like a clean run of the book, both ways."""
        cited = 'פקדו - לשון פקידה, כמו ותפקדנו לבקרים. (שמ"א יד יז)'
        two = ["<h4>רש\"י</h4>", cited, "<h4>רד\"ק</h4>", "א", "<h4>רש\"י</h4>", "ב"]
        three = two + ["<h4>רש\"י</h4>", "ג"]
        for ibid in (False, True):
            tail = ["ושם (שם טו)"] if ibid else []
            for labelled in (True, False):
                old_lines, new_lines = three + tail, two + ["<h4>מלבי\"ם</h4>", "ג"] + tail
                if not labelled:
                    old_lines, new_lines = new_lines, old_lines
                with self.subTest(ibid=ibid, labelled=labelled):
                    with tempfile.TemporaryDirectory() as temporary:
                        repo = Path(temporary)
                        (repo / "artifacts").mkdir()
                        old_snapshot, new_snapshot = repo / "old.db", repo / "new.db"
                        snapshot(old_snapshot, [("Source", "ספר", i, text) for i, text in enumerate(old_lines)])
                        snapshot(new_snapshot, [("Source", "ספר", i, text) for i, text in enumerate(new_lines)])
                        hashes = {("Source", "ספר"): "1" * 16}
                        build_line_baseline(
                            str(old_snapshot), str(repo / "line-baseline"), current_hashes=hashes,
                            snapshot_sha256="2" * 64, engine_fingerprint="engine-v1",
                            artifacts_root=str(repo / "artifacts"),
                            book_state=lambda _book, rows: (["(" in text for _i, text, _c in rows], []),
                        )
                        plans, _reused, _ner = plan_changed_books(
                            str(new_snapshot), [self.BOOK], baseline_root=str(repo / "line-baseline"),
                            baseline_hashes=hashes, baseline_identity_valid=True,
                            batch_seams=lambda rows: [],
                        )
                        delta = plans[("Source", "ספר")]
                        # With or without "שם" (every book is contextual), a re-resolved
                        # entity line sends the whole book back, as the context probe requires.
                        self.assertEqual(delta.reuse, ())
                        self.assertNotIn(1, {new for _old, new in delta.reuse})
                        self.assertIn(1, indices_from_ranges(delta.ner_ranges))
        # A line whose label stays the same keeps its reuse.
        old = list(zip(range(8), three, [""] * 8))
        delta = compute_line_delta(
            line_fingerprints(old), [(i, text, "") for i, text in enumerate(three[:5] + ["ד"] + three[6:])],
            old_entities={i: i == 1 for i in range(8)}, old_book_context=True, old_ibid_seams=[],
            batch_seams=no_seams)
        self.assertIn((1, 1), delta.reuse)

    def test_a_pointed_ibid_makes_the_book_contextual(self):
        """The recognizer reads "וְשָׁם (שָׁם ב)" as "שם": a citation inserted before it changes
        its antecedent, so the plan may not plainly reuse it, from a baseline the new
        gate wrote (a context probe) or one an older gate wrote (the whole book)."""
        import line_baseline

        # Every book is contextual now; the "שם"-token gate before it read no pointing.
        for text in ("שָׁם", "וְשָׁם", "מִשָּׁם־הָלַךְ", "וּמִשָּׁ֣ם", "(שָׁם ב)", "שְׁמָם", "(דף ו' ע\"א)"):
            with self.subTest(text=text):
                self.assertTrue(requires_book_context([(0, text, "")]))
        self.assertFalse(requires_book_context([]))
        old_lines = ["(בראשית א א)", "א", "וְשָׁם (שָׁם ב)"]
        # Without a bracket only the NER can tell that it cites; with one it is never probed
        # (moves_ibid_context, test_batch_boundary_state).
        new_lines = [old_lines[0], "שמות ג ד", *old_lines[1:]]

        def old_gate(rows):  # the gate before pointing was read
            return any(re.search(r"(?<![א-ת])ו?[בכלמש]?שם(?![א-ת])", content or "") for _i, content, _c in rows)

        for stored_by_old_gate in (False, True):
            with self.subTest(stored_by_old_gate=stored_by_old_gate), tempfile.TemporaryDirectory() as temporary:
                repo = Path(temporary)
                (repo / "artifacts").mkdir()
                old_snapshot, new_snapshot = repo / "old.db", repo / "new.db"
                snapshot(old_snapshot, [("Source", "ספר", i, text) for i, text in enumerate(old_lines)])
                snapshot(new_snapshot, [("Source", "ספר", i, text) for i, text in enumerate(new_lines)])
                hashes = {("Source", "ספר"): "1" * 16}
                with mock.patch.object(line_baseline, "requires_book_context",
                                       old_gate if stored_by_old_gate else requires_book_context):
                    build_line_baseline(
                        str(old_snapshot), str(repo / "line-baseline"), current_hashes=hashes,
                        snapshot_sha256="2" * 64, engine_fingerprint="engine-v1",
                        artifacts_root=str(repo / "artifacts"),
                        book_state=lambda _book, rows: (["(" in text for _i, text, _c in rows], []),
                    )
                plans, _reused, _ner = plan_changed_books(
                    str(new_snapshot), [self.BOOK], baseline_root=str(repo / "line-baseline"),
                    baseline_hashes=hashes, baseline_identity_valid=True,
                    batch_seams=lambda rows: [],
                )
                delta = plans[("Source", "ספר")]
                if stored_by_old_gate:
                    self.assertEqual(delta.reuse, ())  # the book's context was never recorded
                else:
                    # A probe: the producer escalates it to the whole book, for line 1 has an entity.
                    self.assertEqual(delta.context_ranges, ((0, 4),))

    def test_book_placed_by_daf_headings_is_never_reused_by_line(self):
        # Deleting "דף ג:" leaves the citation line unchanged but unplaced.
        key = ("DictaToOtzaria", "חידושים על גיטין")
        book = BookKey(*key)
        self.assertTrue(placed_by_daf_headings(book))
        self.assertFalse(placed_by_daf_headings(BookKey("Sefaria", "רש\"י על גיטין")))
        self.assertFalse(placed_by_daf_headings(self.BOOK))
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / "artifacts").mkdir()
            old_snapshot = repo / "old.db"
            snapshot(old_snapshot, [
                (*key, 0, "<h2>דף ג:</h2>"), (*key, 1, "(לקמן ד.)"), (*key, 2, "ג")])
            baseline_hashes = {key: "1" * 16}
            build_line_baseline(
                str(old_snapshot), str(repo / "line-baseline"),
                current_hashes=baseline_hashes, snapshot_sha256="2" * 64,
                engine_fingerprint="engine-v1", artifacts_root=str(repo / "artifacts"),
            )
            new_snapshot = repo / "new.db"
            snapshot(new_snapshot, [
                (*key, 0, "<h2>פרק ב</h2>"), (*key, 1, "(לקמן ד.)"), (*key, 2, "ג")])
            plans, reused, ner = plan_changed_books(
                str(new_snapshot), [book], baseline_root=str(repo / "line-baseline"),
                baseline_hashes=baseline_hashes, baseline_identity_valid=True,
            )
            self.assertEqual((reused, ner), (0, 3))
            self.assertEqual(plans[key].reuse, ())

    def test_daf_heading_gate_only_covers_bavli_commentaries(self):
        for title in ["חידושים על גיטין", "חידושים על בבא מציעא",
                      "חידושים על ראש השנה", "הערות על חברותא על נדה"]:
            with self.subTest(title=title):
                self.assertTrue(placed_by_daf_headings(BookKey("MoreBooks", title)))

    def test_books_outside_daf_heading_recovery_keep_line_reuse(self):
        for key in [
            ("KSK", "קובץ שיטות קמאי על גיטין"),
            ("MoreBooks", "דור המלקטים על אורח חיים"),
            ("MoreBooks", "חידושים על בראשית"),
            ("MoreBooks", "חידושים על רי\"ף גיטין"),
            ("DictaToOtzaria", "גליוני השס על ירושלמי בבא קמא"),
        ]:
            with self.subTest(book=key), tempfile.TemporaryDirectory() as temporary:
                book = BookKey(*key)
                self.assertFalse(placed_by_daf_headings(book))
                repo = Path(temporary)
                (repo / "artifacts").mkdir()
                old_snapshot = repo / "old.db"
                snapshot(old_snapshot, [(*key, 0, "א"), (*key, 1, "ב"), (*key, 2, "ג")])
                baseline_hashes = {key: "1" * 16}
                build_line_baseline(
                    str(old_snapshot), str(repo / "line-baseline"),
                    current_hashes=baseline_hashes, snapshot_sha256="2" * 64,
                    engine_fingerprint="engine-v1", artifacts_root=str(repo / "artifacts"),
                    book_state=no_entities,
                )
                new_snapshot = repo / "new.db"
                snapshot(new_snapshot, [(*key, 0, "א"), (*key, 1, "חדש"), (*key, 2, "ג")])
                plans, reused, ner = plan_changed_books(
                    str(new_snapshot), [book], baseline_root=str(repo / "line-baseline"),
                    baseline_hashes=baseline_hashes, baseline_identity_valid=True,
                    batch_seams=no_seams,
                )
                self.assertEqual((reused, ner), (2, 1))
                self.assertEqual(plans[key].reuse, ((0, 0), (2, 2)))

    def test_checkpointed_merge_rewrites_only_unmatched_line(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact = root / book_key_to_relpath(self.BOOK)
            old_records = [
                LinkRecord(
                    self.BOOK, 0, 0, 1, "Genesis 1:1",
                    source_hash=content_hash("א"),
                ),
                LinkRecord(
                    self.BOOK, 2, 0, 1, "Exodus 1:1",
                    source_hash=content_hash("ג"),
                ),
            ]
            write_artifact(artifact, old_records)
            original = link_books.process_batch
            original_batch_lines = link_books.BATCH_LINES

            def fake_process(_linker, book, batch, _log, **_kwargs):
                self.assertEqual(batch, [(1, "חדש", "ספר")])
                return [
                    LinkRecord(
                        book, 1, 0, 2, "Numbers 1:1",
                        source_hash=content_hash("חדש"),
                    )
                ], 1

            link_books.process_batch = fake_process
            link_books.BATCH_LINES = 1
            try:
                count, _ = link_books.process_book_checkpointed(
                    object(),
                    self.BOOK,
                    [(0, "א", "ספר"), (1, "חדש", "ספר"), (2, "ג", "ספר")],
                    lambda _message: None,
                    lambda: None,
                    str(root / "checkpoints"),
                    str(artifact),
                    lambda *_args: None,
                    ner_indices={1},
                    reuse=((0, 0), (2, 2)),
                )
            finally:
                link_books.process_batch = original
                link_books.BATCH_LINES = original_batch_lines
            self.assertEqual(count, 3)
            self.assertEqual(
                sorted(path.name for path in (root / "checkpoints").iterdir()),
                ["000000000001.jsonl"],
            )
            records = list(read_artifact(artifact))
            self.assertEqual(
                [(record.line_index, record.target_ref) for record in records],
                [
                    (0, "Genesis 1:1"),
                    (1, "Numbers 1:1"),
                    (2, "Exodus 1:1"),
                ],
            )


if __name__ == "__main__":
    unittest.main()
