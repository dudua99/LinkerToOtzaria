import ast
import collections
import json
from pathlib import Path
import re
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
import link_books as lb
from linker_artifact import LinkRecord, read_artifact, write_artifact


class ModuleNamesTest(unittest.TestCase):
    def test_no_module_level_name_is_defined_twice(self):
        # A second function of the same name silently replaces the first for every caller.
        for module in ('link_books.py', 'line_baseline.py'):
            tree = ast.parse((ROOT / 'src' / module).read_text(encoding='utf-8'))
            names = collections.Counter(
                name for node in tree.body
                for name in ([node.name] if isinstance(node, (ast.FunctionDef, ast.ClassDef)) else
                             [target.id for target in node.targets if isinstance(target, ast.Name)]
                             if isinstance(node, ast.Assign) else ()))
            self.assertEqual([name for name, count in names.items() if count > 1], [], module)


class MappingMetadataCacheTest(unittest.TestCase):
    @staticmethod
    def scan(books, quote):
        found = []
        for title, corpus in books:
            at = corpus.find(quote)
            if at >= 0:
                found.append(title)
                if corpus.find(quote, at + 1) >= 0:
                    found.append(title)
        return tuple(found)

    def test_quote_index_matches_full_scan_for_random_queries_and_boundaries(self):
        rng = random.Random(18)
        vocabulary = ('א', 'אב', 'ב', 'גד', '😀', 'ד\tה', 'ו\nז')
        books = tuple((f'Book {i}', ' ' + ' '.join(rng.choices(vocabulary, k=35)) + ' ')
                      for i in range(70))  # masks must not truncate after 32/64 books
        queries = ['', ' ', '  ', ' א', 'א ', ' א  אב ', ' ד\tה ', ' ו\nז ', ' 😀 ']
        for _ in range(1000):
            words = rng.choices(vocabulary + ('missing',), k=rng.randint(1, 8))
            queries.append(' ' + ' '.join(words) + ' ')
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=books):
            for quote in queries:
                self.assertEqual(lb._tanakh_quote_occurrences(quote), self.scan(books, quote), quote)

    def test_quote_index_only_filters_candidates_and_preserves_corpus_order(self):
        scanned = []

        class Counted(str):
            def find(self, *args):
                scanned.append(str(self))
                return super().find(*args)

        books = tuple((title, Counted(text)) for title, text in (
            ('Unrelated', ' ה ו ז ח '),
            ('Wrong order', ' ד ג ב א '),
            ('Repeated', ' א ב א ב א ב '),
            ('Single', ' א ב ')))
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=books):
            for i in range(lb._QUOTE_INDEX_MIN_QUERIES):
                lb._tanakh_quote_occurrences(f' warm{i} ')
            scanned.clear()
            self.assertEqual(lb._tanakh_quote_occurrences(' א ב '), ('Repeated', 'Repeated', 'Single'))
            self.assertNotIn(books[0][1], scanned)
            self.assertIn(books[1][1], scanned)  # presence alone cannot prove a phrase
            index = lb._QUOTE_WORD_BOOKS
            for i in range(5000):
                self.assertEqual(lb._tanakh_quote_occurrences(f' absent{i} '), ())
            self.assertIs(lb._QUOTE_WORD_BOOKS, index)
            self.assertEqual(set(index), {'א', 'ב', 'ג', 'ד', 'ה', 'ו', 'ז', 'ח'})

    def test_quote_index_is_invalidated_even_for_reordered_corpus(self):
        books = (('One', ' א ב '), ('Two', ' ג ד '))
        for corpus in (books, tuple(reversed(books)), (('Replacement', ' א ב '),), ()):
            with mock.patch.object(lb, '_tanakh_quote_books', return_value=corpus):
                for i in range(lb._QUOTE_INDEX_MIN_QUERIES):
                    lb._tanakh_quote_occurrences(f' warm{i} ')
                self.assertEqual(lb._tanakh_quote_occurrences(' א ב '), self.scan(corpus, ' א ב '))
                self.assertEqual(lb._tanakh_quote_occurrences(' ג ד '), self.scan(corpus, ' ג ד '))

    def test_regex_cache_is_equivalent_for_alias_quotes_markup_and_punctuation(self):
        aliases = ('גיטין', 'ב"ק', 'ב״ק', 'ברכות', 'אב.+', '<b>שַׁבָּת</b>')
        scopes = ['פרק שני דגיטין', 'במסכת ב"ק', 'ובברכות (ב א)', 'ברכותינו',
                  'אב.+ (ב א)', 'שבת', 'prefix', 'בב״ק', 'וּבַגיטין']
        names = '|'.join(re.escape(lb._plain_quotes(alias)) for alias in sorted(aliases, key=len, reverse=True))
        old_scope = re.compile(rf'(?<![א-ת])ו?[בדלמכ]?(?:מסכת\s+)?(?:{names})(?![א-ת])')
        for scope in scopes:
            self.assertEqual([m.span() for m in old_scope.finditer(scope)],
                             [m.span() for m in lb._tractate_scope_pattern(aliases).finditer(scope)])
        for alias in aliases:
            escaped = re.escape(lb._plain_quotes(alias))
            old_lead = [re.compile(rf'(.+?)\s+ד?(?:מסכת\s+)?{escaped}'),
                        re.compile(rf'ו?[במדל]?(?:מסכת\s+)?{escaped}\s+(.+)')]
            normalized = lb._NIQQUD_RE.sub('', lb._plain_quotes(lb._QUOTE_HTML_TAG_RE.sub(' ', alias)))
            proof = [re.compile(rf'(?<![א-ת])(?:ו?[במדל])?{re.escape(normalized)}(?![א-ת])'),
                     re.compile(rf'(?:ד|במסכת\s+){re.escape(normalized)}(?![א-ת])')]
            for text in scopes + [f'פרק שני ד{alias}', f'ב{alias} פרק שני']:
                for old, new in zip(old_lead, lb._chapter_lead_patterns(alias)):
                    self.assertEqual(old.fullmatch(text).groups() if old.fullmatch(text) else None,
                                     new.fullmatch(text).groups() if new.fullmatch(text) else None)
                for old, new, operation in zip(proof, lb._chapter_proof_patterns(alias), ('search', 'match')):
                    a, b = getattr(old, operation)(text), getattr(new, operation)(text)
                    self.assertEqual(a.span() if a else None, b.span() if b else None)

    def test_exact_quote_cache_preserves_overlap_duplicates_absence_and_corpus_changes(self):
        books = (('One', ' א ב ג ד א ב ג ד '), ('Two', ' ה ו ז ח '))
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=books):
            self.assertEqual(lb._tanakh_quote_occurrences(' א ב ג ד '), ('One', 'One'))
            self.assertEqual(lb._tanakh_quote_occurrences(' ה ו ז ח '), ('Two',))
            self.assertEqual(lb._tanakh_quote_occurrences(' absent '), ())
            self.assertEqual(lb._tanakh_quote_occurrences(' א ב ג ד '), ('One', 'One'))
            for i in range(4200):
                lb._tanakh_quote_occurrences(f' absent{i} ')
            self.assertEqual(len(lb._QUOTE_OCCURRENCE_CACHE), 4096)
            lb._tanakh_quote_occurrences('x' * 2049)
            self.assertEqual(len(lb._QUOTE_OCCURRENCE_CACHE), 4096)
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=(('Other', ' ה ו ז ח '),)):
            self.assertEqual(lb._tanakh_quote_occurrences(' ה ו ז ח '), ('Other',))
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=()):
            self.assertEqual(lb._tanakh_quote_occurrences(' ה ו ז ח '), ())

    def test_repeated_quote_does_not_rescan_the_corpus(self):
        scans = []

        class Counted(str):
            def find(self, *args):
                scans.append(args)
                return super().find(*args)

        books = (('One', Counted(' א ב ג ד ')),)
        with mock.patch.object(lb, '_tanakh_quote_books', return_value=books):
            first = lb._tanakh_quote_occurrences(' א ב ג ד ')
            count = len(scans)
            for _ in range(100):
                self.assertEqual(lb._tanakh_quote_occurrences(' א ב ג ד '), first)
            self.assertEqual(len(scans), count)
            self.assertIsNone(lb._QUOTE_WORD_BOOKS)


class HistoricalScheduleTest(unittest.TestCase):
    def setUp(self):
        self.books = [lb.BookKey('s', 'small'), lb.BookKey('s', 'large')]
        self.counts = {('s', 'small'): 2, ('s', 'large'): 10}
        self.hashes = {key: 'a' * 16 for key in self.counts}
        self.row = dict(source_name='s', canonical_he_title='small', source_book_hash='a' * 16,
                        engine_fingerprint='e', line_count=2, worker_wall_seconds=100, complete=True)

    def read(self, rows):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'costs.json'
            path.write_text(json.dumps({'book_costs': rows}))
            return lb.verified_book_costs(path, self.counts, self.hashes, 'e')

    def test_exact_completed_history_orders_expensive_short_book_first(self):
        other = {**self.row, 'canonical_he_title': 'large', 'line_count': 10, 'worker_wall_seconds': 10}
        costs = self.read([self.row, other])
        self.assertEqual(lb.largest_books_first(self.books, self.counts, costs), self.books)
        self.assertEqual(lb.largest_books_first(self.books, self.counts), list(reversed(self.books)))

    def test_partial_retry_stale_and_nonfinite_costs_cannot_influence_schedule(self):
        changes = [{'complete': False}, {'complete': 1}, {'engine_fingerprint': 'other'},
                   {'source_book_hash': 'b' * 16}, {'line_count': 4}, {'line_count': True},
                   {'worker_wall_seconds': float('nan')}, {'worker_wall_seconds': float('inf')},
                   {'worker_wall_seconds': -1}, {'worker_wall_seconds': True}]
        for change in changes:
            self.assertEqual(self.read([{**self.row, **change}]), {}, change)
        self.assertEqual(self.read([self.row, self.row]), {})

    def test_invalid_history_is_optional_and_fallback_is_deterministic(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'costs.json'
            for value in ('{', '[]', '{"book_costs":{}}'):
                path.write_text(value)
                self.assertEqual(lb.verified_book_costs(path, self.counts, self.hashes, 'e'), {})
            path.unlink()
            self.assertEqual(lb.verified_book_costs(path, self.counts, self.hashes, 'e'), {})
        self.assertEqual(lb.verified_book_costs(None, self.counts, self.hashes, 'e'), {})


class StreamingArtifactMergeTest(unittest.TestCase):
    def test_final_bytes_equal_full_global_stable_sort_including_duplicates_and_reuse(self):
        book = lb.BookKey('s', 'b')
        key = lambda record: (record.line_index, record.start, record.end, record.target_ref)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paths, original = [], []
            for index in range(0, 40, 2):
                records = [LinkRecord(book, index, start, start + 1, title)
                           for start, title in ((5, 'B 1'), (1, 'C 1'), (1, 'A 1'), (1, 'A 1'))]
                path = str(root / f'{index}.jsonl')
                write_artifact(path, records)
                paths.append(path)
                original.extend(records)
            empty = str(root / 'empty.jsonl')
            write_artifact(empty, [])
            paths.insert(4, empty)
            reused = [LinkRecord(book, index, 0, 1, 'D 1') for index in range(39, 0, -2)]
            old, new = str(root / 'old.jsonl'), str(root / 'new.jsonl')
            write_artifact(old, sorted(reused + original, key=key))
            write_artifact(new, lb.merged_book_records(paths, reused))
            self.assertEqual(Path(old).read_bytes(), Path(new).read_bytes())

    def test_merge_loads_only_the_current_shard(self):
        book = lb.BookKey('s', 'b')
        reads = []

        def read(path):
            reads.append(path)
            yield LinkRecord(book, path, 0, 1, 'A 1')

        with mock.patch('linker_artifact.read_artifact', read):
            records = lb.merged_book_records(range(1000), [])
            self.assertEqual(next(records).line_index, 0)
            self.assertEqual(reads, [0])
            self.assertEqual(next(records).line_index, 1)
            self.assertEqual(reads, [0, 1])

    def test_overlapping_partitions_fail_before_atomic_output_replacement(self):
        book = lb.BookKey('s', 'b')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paths = [str(root / 'first.jsonl'), str(root / 'second.jsonl')]
            for path in paths:
                write_artifact(path, [LinkRecord(book, 1, 0, 1, 'A 1')])
            output = str(root / 'out.jsonl')
            old = [LinkRecord(book, 0, 0, 1, 'Original 1')]
            write_artifact(output, old)
            with self.assertRaisesRegex(RuntimeError, 'disjoint'):
                write_artifact(output, lb.merged_book_records(paths, []))
            self.assertEqual(list(read_artifact(output)), old)


class CitationOnlyBuilderTest(unittest.TestCase):
    def test_keeps_citation_and_category_components_without_person_topic_builder(self):
        library = SimpleNamespace(
            _build_named_entity_recognizer=mock.Mock(return_value='ner'),
            _build_ref_resolver=mock.Mock(return_value='refs'),
            _build_category_resolver=mock.Mock(return_value='categories'),
            get_linker=mock.Mock(side_effect=AssertionError('loads unused person resolver')))
        constructor = mock.Mock(side_effect=lambda *values: values)
        with mock.patch.dict(sys.modules, {'sefaria.model.linker.linker': SimpleNamespace(Linker=constructor)}):
            components = lb.build_citation_linker(library)
        self.assertEqual((components[0], components[1], components[3]), ('ner', 'refs', 'categories'))
        for builder in (library._build_named_entity_recognizer, library._build_ref_resolver,
                        library._build_category_resolver):
            builder.assert_called_once_with('he')
        library.get_linker.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, 'citation-only'):
            components[2].bulk_resolve([])

    def test_stateful_suffix_reuse_and_cooperative_batches_are_explicitly_rejected(self):
        lines = [(0, 'שם', None), (1, 'שם', None)]
        with tempfile.TemporaryDirectory() as temp:
            args = (None, lb.BookKey('s', 'b'), lines, lambda _: None, lambda: None,
                    temp, str(Path(temp) / 'out'), lambda *_: None)
            for kwargs, message in (({'reuse': [(0, 0)], 'ner_indices': [1]}, 'cannot reuse'),
                                    ({'ner_indices': [1]}, 'whole book'),
                                    ({'cooperative': True}, 'cooperatively')):
                with self.assertRaisesRegex(RuntimeError, message):
                    lb.process_book_checkpointed(*args, ibid_context=lb.IbidContext(), **kwargs)


class TextReadingCacheTest(unittest.TestCase):
    """What the mapping stage keeps between questions is a pure reading of text: it equals a plain computation."""

    WORDS = ('לא', 'אין', 'שנים', 'עשר', 'עשרים', 'וארבעה', 'נימא', 'משתבחין', 'הסכין', 'והמזוזה', 'א', 'דתנן', 'מבואה')

    def test_quote_target_keys_match_a_word_by_word_index(self):
        rng = random.Random(5)
        for _ in range(300):
            segments = [(f'Page:{k}', tuple(rng.choices(self.WORDS, k=rng.randint(0, 9)))) for k in range(rng.randint(1, 6))]
            target = lb._QuoteTarget(segments)
            places, seg_of, negations = {}, [], set()
            for k, (_, words) in enumerate(segments):
                for word in lb._qe_merge_numerals(words):
                    for form in lb._qe_target_forms(word):
                        places.setdefault(form, set()).add(len(seg_of))
                    if word in lb._QE_NEGATIONS:
                        negations.add(len(seg_of))
                    seg_of.append(k)
            self.assertEqual((target.seg_of, target.size, target.negations), (seg_of, len(seg_of), negations))
            forms = [*places, 'missing']
            for asked in ([form] for form in forms):
                self.assertEqual(target.places(asked), sorted(places.get(asked[0], ())))
            self.assertEqual(target.places(forms), list(range(len(seg_of))))

    def test_a_run_of_tanakh_is_found_where_a_scan_finds_it(self):
        rng = random.Random(8)
        index = lb._skeleton_index_from({
            title: [(f'{title} 1:{verse}', ' '.join(rng.choices('אב גד אבג ד הו'.split(), k=rng.randint(1, 6))))
                    for verse in range(1, 40)] for title in ('Genesis', 'Exodus')})
        words = index.corpus.split()
        runs = ['', '  ', 'אב', ' אב', ' אב  גד ', ' | ', ' זר ', ' אב זר ']
        for _ in range(500):
            at = rng.randrange(len(words))
            runs.append(f" {' '.join(words[at:at + rng.randint(1, 4)])} ")
            runs.append(f" {' '.join(rng.choices(words, k=rng.randint(1, 3)))} ")
        for run in runs:
            starts = [at for at in range(len(index.corpus)) if index.corpus.startswith(run, at)] if run else []
            with self.subTest(run=run):
                self.assertEqual(index.holds(run), run in index.corpus)
                if run:
                    self.assertEqual(list(index._places(run)), starts)
                    self.assertEqual([index.occurrences(run, limit) for limit in (0, 3)],
                                     [min(len(starts), limit + 1) for limit in (0, 3)])

    def test_only_a_vocalized_object_pronoun_is_respelled(self):
        for text, words in (('אֹתָם', ('אותם',)), ('אַתֶּם', ('אתם',)), ('וְאֹתוֹ אֹתוֹ', ('ואתו', 'אותו')), ('אֹתוֹתֵיכֶם', ('אתותיכם',)),
                            ('<b>א</b>ֹתָהּ', ('א', 'תה')), ('אֹ֖תָהּ־אֹתָן', ('אותה', 'אותן')), ('אהל אֹהֶל', ('אהל', 'אהל'))):
            with self.subTest(text=text):
                self.assertEqual(lb.hebrew_quote_words(text), words)

    def test_line_view_keeps_every_offset(self):
        rng = random.Random(6)
        pieces = ('א', 'ב ', '<b>', '</b>', '<br>', '&nbsp;', '&quot;', "''", '\u05b8', '\u200f', '\u05be', '😀', '(', ')', '<', '&')
        for _ in range(300):
            content = ''.join(rng.choices(pieces, k=rng.randint(0, 25)))
            text, at = lb._pa_view(content)
            self.assertEqual(len(text), len(at))
            self.assertEqual(at, sorted(at))
            for mark, offset in zip(text, at):
                if 'א' <= mark <= 'ת' or mark in '()😀':
                    self.assertEqual(content[offset], mark)

    def test_a_long_run_of_spaces_is_read_once(self):
        # Neighbouring optional spaces must not share a run between them: that is cubic in its length.
        spaces = ' ' * 20_000
        self.assertIsNone(lb._PA_CAPTION_AFTER_RE.match(spaces + '!'))
        self.assertIsNone(lb._PAGE_LEAD_RE.fullmatch(spaces + '!'))
        for text in (' ד"ה וכי', ' , ( ד"ה וכי', '[סוף תוד"ה וכי', ', בד"ה וכי'):
            self.assertIsNotNone(lb._PA_CAPTION_AFTER_RE.match(text), text)
        for text in ('', ' , ', ' בפרק קמא ', ", גמ'"):
            self.assertIsNotNone(lb._PAGE_LEAD_RE.fullmatch(text), text)

    def test_a_caller_cannot_change_what_the_next_one_reads(self):
        content = 'כמו שכתבו התוספות בברכות (ד ע"א) ד"ה וכי'
        start = content.index('בברכות')
        for read in (lambda: lb.clause_before(content, start), lambda: lb._attribution_tokens(content),
                     lambda: lb._attribution_scope(content[:start])):
            first = read()
            kept = list(first)
            first.clear()
            self.assertEqual(read(), kept)
        after, native_after = lb.citation_postfix_words(content, start, start + 6)
        kept = list(after), list(native_after)
        after.clear()
        native_after.clear()
        self.assertEqual(lb.citation_postfix_words(content, start, start + 6), kept)


if __name__ == '__main__':
    unittest.main()
