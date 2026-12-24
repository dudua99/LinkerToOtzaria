"""Execute exact pinned Sefaria ASTs without Django/Mongo or the production corpus.

Run with SEFARIA_CPU_SOURCE=/path/to/patched/Sefaria-Project and optionally
SEFARIA_CPU_BASELINE=/path/to/production-patched/Sefaria-Project. The source is
external deliberately: these tests exercise the maintained patch applied to the
real pin, rather than a copied reimplementation which could silently diverge.
"""
import ast
import bisect
import collections
import copy
import functools
import os
from pathlib import Path
import random
import re
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

SOURCE = os.environ.get("SEFARIA_CPU_SOURCE")
BASELINE = os.environ.get("SEFARIA_CPU_BASELINE")
if os.environ.get("REQUIRE_CPU_UPSTREAM_TESTS") == "1" and not (SOURCE and BASELINE):
    raise RuntimeError("CPU upstream differential tests require both prepared source trees")
TEXT = "sefaria/model/text.py"
NODES = "sefaria/model/linker/referenceable_book_node.py"
RESOLVER = "sefaria/model/linker/ref_resolver.py"
LINKER = "sefaria/model/linker/linker.py"
NORMALIZATION = "sefaria/helper/normalization.py"


def extract(root, path, class_name, method=None, **globals_):
    tree = ast.parse((Path(root) / path).read_text())
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    if method:
        node = next(n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == method)
    node = copy.deepcopy(node)
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
        ast.alias(name="annotations")], level=0), node], type_ignores=[])
    namespace = dict(OrderedDict=collections.OrderedDict, defaultdict=collections.defaultdict,
                     Lock=threading.Lock, re=re, bisect_left=bisect.bisect_left,
                     remoteConfigCache=SimpleNamespace(get=lambda _key, default: default),
                     REF_CACHE_LIMIT_KEY="ref-limit", **globals_)
    exec(compile(ast.fix_missing_locations(module), str(Path(root) / path), "exec"), namespace)
    return namespace[method or class_name]


def ref_factory(root, limit=8, state_cache=None):
    meta = extract(root, TEXT, "RefCacheType", _state_ja_cache=(
        collections.OrderedDict() if state_cache is None else state_cache))

    class Ref(metaclass=meta):
        def __init__(self, tref=None, _obj=None):
            self.canonical = (_obj["normal"] if _obj else tref).split("|")[-1]
            self.index = SimpleNamespace(title=self.canonical.split(":")[0])

        def uid(self):
            return self.canonical

        def normal(self):
            return self.canonical

    Ref._tref_oref_cache_limit = limit
    return Ref


def passage_matcher(root, passages):
    cls = extract(root, NODES, "PassageMatcher", PassageSet=lambda _query: passages)
    return cls()


@unittest.skipUnless(SOURCE, "set SEFARIA_CPU_SOURCE to the patched pinned upstream")
class RefCacheDifferentialTest(unittest.TestCase):
    def assert_bounded(self, ref):
        primary = ref._raw_cache()
        reverse = ref._RefCacheType__index_tref_map
        owners = ref._RefCacheType__cache_key_index
        self.assertEqual(set(primary), set(owners))
        self.assertEqual(sum(map(len, reverse.values())), len(primary))
        self.assertEqual(ref.cache_secondary_size(), ref.cache_size())
        self.assertLessEqual(ref.cache_size(), ref._tref_oref_cache_limit)
        for title, keys in reverse.items():
            self.assertTrue(keys)
            for key in keys:
                self.assertEqual(primary[key].index.title, title)
                self.assertEqual(owners[key], title)

    def test_alias_hit_object_uid_overwrite_and_index_removal(self):
        ref = ref_factory(SOURCE)
        first = ref("A:1")
        self.assertIs(ref("alias|A:1"), first)
        self.assertIs(ref(_obj={"normal": "A:1"}), first)
        self.assertIs(ref("alias|A:1"), first)
        other = ref("B:1")
        ref._set_cache_key("alias|A:1", other)
        ref.remove_index_from_cache("A")
        self.assertEqual(set(ref._raw_cache()), {"B:1", "alias|A:1"})
        self.assert_bounded(ref)
        ref.remove_index_from_cache("B")
        self.assertEqual(ref.cache_size(), 0)
        self.assert_bounded(ref)

    def test_eviction_churn_bounds_every_secondary_reference(self):
        ref = ref_factory(SOURCE, 4)
        for i in range(20_000):
            ref(f"alias|Book:{i % 8}")
            if i % 251 == 0:
                self.assert_bounded(ref)
        self.assert_bounded(ref)
        ref.clear_cache()
        self.assert_bounded(ref)
        self.assertEqual(ref._RefCacheType__index_tref_map, {})

    @unittest.skipUnless(BASELINE, "set SEFARIA_CPU_BASELINE for old/new comparison")
    def test_generated_accesses_have_identical_resolved_values_and_lru_order(self):
        old, new = ref_factory(BASELINE), ref_factory(SOURCE)
        rng = random.Random(1802)
        for _ in range(4000):
            normal = f"Book{rng.randrange(4)}:{rng.randrange(8)}"
            if rng.randrange(3):
                value = f"alias{rng.randrange(4)}|{normal}"
                self.assertEqual(old(value).uid(), new(value).uid())
            else:
                self.assertEqual(old(_obj={"normal": normal}).uid(),
                                 new(_obj={"normal": normal}).uid())
            self.assertEqual(list(old._raw_cache()), list(new._raw_cache()))
            self.assert_bounded(new)

    def test_index_invalidation_removes_all_live_aliases_after_uid_cache_hits(self):
        ref = ref_factory(SOURCE, 12)
        first = ref("A:1")
        for i in range(8):
            self.assertIs(ref(f"alias{i}|A:1"), first)
        ref("B:1")
        ref.remove_index_from_cache("A")
        self.assertEqual(set(ref._raw_cache()), {"B:1"})
        self.assertIsNot(ref("A:1"), first)
        self.assert_bounded(ref)


@unittest.skipUnless(SOURCE and BASELINE, "set both patched upstream paths")
class PassageDifferentialTest(unittest.TestCase):
    def test_ranges_punctuation_prefix_collisions_duplicates_and_fallbacks(self):
        rng = random.Random(1801)
        titles = ["Book", "Book Extra", "Book (Complex)", "Book.+", "אב גד", "Other"]
        passages = []
        for i in range(300):
            title = rng.choice(titles)
            refs = [f"{title} {rng.randrange(1, 12)}:{rng.randrange(1, 8)}" for _ in range(3)]
            passages.append(SimpleNamespace(ref_list=refs, ordinal=i))
        old, new = passage_matcher(BASELINE, passages), passage_matcher(SOURCE, passages)
        for title in titles:
            for chapter in range(1, 13):
                patterns = [rf"^{re.escape(title)}( {chapter}:.*| {chapter + 1}:2$)",
                            rf"^{re.escape(title)}( {chapter}:1$)|Other",
                            rf"^{re.escape(title)}( [0-9]+:1$)",
                            rf"^{re.escape(title)}((?: {chapter}:1$))",
                            rf"{re.escape(title)} {chapter}:"]
                for pattern in patterns:
                    ref = SimpleNamespace(book=title, regex=lambda pattern=pattern: pattern)
                    self.assertEqual(old.get_passages(ref), new.get_passages(ref), pattern)
        self.assertFalse(new._has_book_prefix("^Book(.*)|Other", "Book"))
        self.assertFalse(new._has_book_prefix("^Book([)])", "Book"))
        self.assertFalse(new._has_book_prefix("^Book(.*)", None))

    def test_candidate_scan_preserves_order_and_skips_unrelated_books(self):
        passages = [SimpleNamespace(ref_list=[f"Title{i:04d} 1:1"], ordinal=i)
                    for i in range(2000)]
        passages += [SimpleNamespace(ref_list=["Title0100 1:1", "Title0100 1:2"], ordinal=2001)]
        old, new = passage_matcher(BASELINE, passages), passage_matcher(SOURCE, passages)
        ref = SimpleNamespace(book="Title0100", regex=lambda: r"^Title0100( 1:.*)")
        self.assertEqual(old.get_passages(ref), new.get_passages(ref))
        self.assertEqual([p.ordinal for p in new.get_passages(ref)], [100, 2001, 2001])
        original = re.compile
        scanned = []

        def instrument(pattern):
            compiled = original(pattern)
            return SimpleNamespace(search=lambda value: (scanned.append(value), compiled.search(value))[1])

        fresh = passage_matcher(SOURCE, passages)  # a repeated question scans nothing
        with mock.patch.object(re, "compile", instrument):
            fresh.get_passages(ref)
        self.assertEqual(len(scanned), 2)


@unittest.skipUnless(SOURCE, "set SEFARIA_CPU_SOURCE to the patched pinned upstream")
class PassageCacheTest(unittest.TestCase):
    def test_a_repeated_segment_is_not_scanned_again_and_cannot_be_changed_by_a_caller(self):
        passage = SimpleNamespace(ref_list=["Berakhot 2a:1", "Berakhot 2a:2"])
        matcher = passage_matcher(SOURCE, [passage])
        ref = SimpleNamespace(book="Berakhot", regex=mock.Mock(return_value="^Berakhot( 2a:1$)"))
        first = matcher.get_passages(ref)
        self.assertEqual(first, [passage])
        first.clear()
        matcher._by_segment.clear()  # a second scan would find nothing
        self.assertEqual(matcher.get_passages(ref), [passage])
        other = SimpleNamespace(book="Berakhot", regex=lambda: "^Berakhot( 9a:1$)")
        self.assertEqual(matcher.get_passages(other), [])

    def test_large_results_and_patterns_are_returned_without_being_retained(self):
        passage = SimpleNamespace(ref_list=["Book 1:1"])
        matcher = passage_matcher(SOURCE, [passage] * 1025)
        ref = SimpleNamespace(book="Book", regex=lambda: "^Book( 1:1$)")
        self.assertEqual(matcher.get_passages(ref), [passage] * 1025)
        self.assertEqual(matcher._found, {})
        long_pattern = SimpleNamespace(book="Book", regex=lambda: "^Book( " + "x" * 1024 + ")")
        self.assertEqual(matcher.get_passages(long_pattern), [])
        self.assertEqual(matcher._found, {})

    def test_entry_limit_also_covers_negative_results(self):
        matcher = passage_matcher(SOURCE, [])
        for i in range(8200):
            ref = SimpleNamespace(book="Book", regex=lambda i=i: f"^Book( {i}:1$)")
            self.assertEqual(matcher.get_passages(ref), [])
            self.assertLessEqual(len(matcher._found), 8192)


@unittest.skipUnless(SOURCE and BASELINE, "set both patched upstream paths")
class ExistenceDifferentialTest(unittest.TestCase):
    def test_same_condition_for_zero_one_many_and_empty_document(self):
        for lang in (None, "he", "en"):
            for count in (0, 1, 100_000):
                with self.subTest(lang=lang, count=count):
                    collection = SimpleNamespace(
                        count_documents=mock.Mock(return_value=count),
                        find_one=mock.Mock(return_value={} if count else None))
                    functions = [extract(root, TEXT, "Ref", "is_empty",
                                         db=SimpleNamespace(texts=collection))
                                 for root in (BASELINE, SOURCE)]
                    query = {"title": "A", "language": lang, "chapter.1": {"$ne": ""}}
                    ref = SimpleNamespace(index_node=SimpleNamespace(is_virtual=False),
                                          condition_query=mock.Mock(return_value=query))
                    self.assertEqual(functions[0](ref, lang), functions[1](ref, lang))
                    collection.count_documents.assert_called_once_with(query)
                    collection.find_one.assert_called_once_with(query, {"_id": 1})

    def test_vstate_branch_stays_authoritative_and_db_errors_propagate(self):
        for root in (BASELINE, SOURCE):
            collection = SimpleNamespace(count_documents=mock.Mock(side_effect=RuntimeError("db")),
                                         find_one=mock.Mock(side_effect=RuntimeError("db")))
            function = extract(root, TEXT, "Ref", "is_empty", db=SimpleNamespace(texts=collection))
            state = SimpleNamespace(subarray_with_ref=lambda _ref: SimpleNamespace(is_empty=lambda: True))
            ref = SimpleNamespace(index_node=SimpleNamespace(is_virtual=False),
                                  get_state_ja=lambda **_kwargs: state, condition_query=lambda _lang: {})
            self.assertTrue(function(ref, vstate=object()))
            collection.count_documents.assert_not_called()
            collection.find_one.assert_not_called()
            ref.index_node.is_virtual = True
            with self.assertRaisesRegex(RuntimeError, "db"):
                function(ref, vstate=object())


@unittest.skipUnless(SOURCE and BASELINE, "set both patched upstream paths")
class TermCacheDifferentialTest(unittest.TestCase):
    def test_duplicate_order_prefixes_mutation_and_bounds(self):
        named, other = object(), object()
        term = SimpleNamespace(slug="a", get_titles=lambda _lang: ["אב", "אב"])
        calls = []

        def matches(text, lang, matches_map):
            calls.append((text, lang))
            return list(matches_map.get(text.lstrip("ו"), []))

        classes = [extract(root, RESOLVER, "TermMatcher", RefPartType=SimpleNamespace(NAMED=named))
                   for root in (BASELINE, SOURCE)]
        old, new = [cls("he", [term]) for cls in classes]
        with mock.patch.dict(sys.modules, {"sefaria.utils.hebrew": SimpleNamespace(get_matches_with_prefixes=matches)}):
            for text in ("אב", "ואב", "missing", "אב", "ואב"):
                part = SimpleNamespace(type=named, text=text)
                self.assertEqual(old.match_term(part), new.match_term(part))
            part = SimpleNamespace(type=named, text="אב")
            new.match_term(part).clear()
            self.assertEqual(new.match_term(part), [term, term])
            self.assertEqual(new.match_term(SimpleNamespace(type=other, text="אב")), [])
            for i in range(5000):
                new.match_term(SimpleNamespace(type=named, text=f"unknown{i}"))
            self.assertEqual(new.term_match_cache_info()["size"], 4096)
            size = new.term_match_cache_info()["size"]
            new.match_term(SimpleNamespace(type=named, text="א" * 300))
            self.assertEqual(new.term_match_cache_info()["size"], size)
            new.lang = "en"
            new.match_term(part)
            self.assertEqual(calls[-1], ("אב", "en"))

    def test_large_fanout_is_resolved_without_caching_or_truncation(self):
        named = object()
        terms = [SimpleNamespace(slug=str(i), get_titles=lambda _lang: ["אב"]) for i in range(1100)]
        cls = extract(SOURCE, RESOLVER, "TermMatcher", RefPartType=SimpleNamespace(NAMED=named))
        matcher = cls("he", terms)
        lookup = lambda text, lang, matches_map: list(matches_map[text])
        with mock.patch.dict(sys.modules, {"sefaria.utils.hebrew": SimpleNamespace(get_matches_with_prefixes=lookup)}):
            result = matcher.match_term(SimpleNamespace(type=named, text="אב"))
        self.assertEqual(result, terms)
        self.assertEqual(matcher.term_match_cache_info()["size"], 0)


def normalizers(root):
    """The pinned normalizer classes, run on the standard library's ``re``."""
    tree = ast.parse((Path(root) / NORMALIZATION).read_text(encoding="utf-8"))
    names = ("AbstractNormalizer", "FootnoteNormalizer", "RegexNormalizer", "ReplaceNormalizer",
             "TableReplaceNormalizer", "NormalizerComposer")
    module = ast.Module(body=[n for n in tree.body if isinstance(n, ast.ClassDef) and n.name in names],
                        type_ignores=[])
    namespace = dict(re=re, reduce=functools.reduce, bisect_right=bisect.bisect_right,
                     List=list, Dict=dict)
    exec(compile(module, str(Path(root) / NORMALIZATION), "exec"), namespace)
    return SimpleNamespace(**{name: namespace[name] for name in names})


def composed(classes):
    step = classes.RegexNormalizer
    return classes.NormalizerComposer(steps=[
        classes.TableReplaceNormalizer({"”": '"', "\u00ad": ""}), step(r"\s*<[^>]+>\s*", " "),
        step("[\u0591-\u05bd\u05bf-\u05c5\u05c7]+", ""), step(r"\([^)]+\)", " "),
        classes.ReplaceNormalizer("\u05be", " "), step(r"\s+", " ")])


@unittest.skipUnless(SOURCE and BASELINE, "set both patched upstream paths")
class NormalizationDifferentialTest(unittest.TestCase):
    def test_nested_composers_footnotes_and_expanding_replacements_match(self):
        composers = []
        for root in (BASELINE, SOURCE):
            c = normalizers(root)
            nested = c.NormalizerComposer(steps=[c.ReplaceNormalizer("x", "longer"),
                                                c.RegexNormalizer(r"\s+", " ")])
            composers.append(c.NormalizerComposer(steps=[c.FootnoteNormalizer(""), nested,
                                                         c.RegexNormalizer(r"<[^>]+>", "")]))
        old, new = composers
        footnote = '<sup class="footnote-marker">1</sup><i class="footnote">note <i>nested</i></i>'
        for text in ("", "x", "xx  y", "א" + footnote + "x ב", footnote * 3,
                     "x <b>א</b> " + footnote + "  x"):
            with self.subTest(text=text):
                self.assertEqual(old.find_text_to_remove(text), new.find_text_to_remove(text))
                self.assertEqual(old.get_mapping_after_normalization(text),
                                 new.get_mapping_after_normalization(text))

    def test_removal_ranges_and_offsets_are_unchanged(self):
        old, new = [composed(normalizers(root)) for root in (BASELINE, SOURCE)]
        pieces = ("שם", " ", "  ", "<b>", "</b>", "(דף ב)", "(", ")", "\u05b8", "\u05be", "”",
                  "\u00ad", "ברכות", "\n", "")
        choose = random.Random(3)
        texts = ["", "ברכות", " <i></i> "] + [
            "".join(choose.choice(pieces) for _ in range(choose.randrange(1, 30))) for _ in range(3000)]
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(old.find_text_to_remove(text), new.find_text_to_remove(text))
                self.assertEqual(old.get_mapping_after_normalization(text),
                                 new.get_mapping_after_normalization(text))

    def test_each_step_searches_its_text_once(self):
        classes = normalizers(SOURCE)
        steps = [classes.RegexNormalizer("x", ""), classes.RegexNormalizer("y", "")]
        composer = classes.NormalizerComposer(steps=steps)
        with mock.patch.object(steps[0], "find_text_to_remove", wraps=steps[0].find_text_to_remove) as first, \
                mock.patch.object(steps[1], "find_text_to_remove", wraps=steps[1].find_text_to_remove) as last:
            composer.find_text_to_remove("abc")
        # once for its ranges, once inside the first step's own normalize(); none for the mapping
        self.assertEqual(last.call_count, 1)
        self.assertLessEqual(first.call_count, 2)

    def test_a_line_without_entities_is_not_normalized_again(self):
        for root in (BASELINE, SOURCE):
            normalizer = SimpleNamespace(
                get_mapping_after_normalization=mock.Mock(return_value=({}, set())),
                norm_to_unnorm_indices_with_mapping=mock.Mock(return_value=[]))
            tree = ast.parse((Path(root) / LINKER).read_text(encoding="utf-8"))
            node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                        and n.name == "_map_normal_output_to_original_input")
            node.returns = None
            for argument in node.args.args:
                argument.annotation = None
            namespace = dict(NEDoc=mock.Mock(), RawRef=type(None))
            exec(compile(ast.Module(body=[node], type_ignores=[]), LINKER, "exec"), namespace)
            self.assertIsNone(namespace[node.name](normalizer, "טקסט", []))
            self.assertEqual(normalizer.get_mapping_after_normalization.call_count, int(root == BASELINE))


@unittest.skipUnless(SOURCE, "set SEFARIA_CPU_SOURCE to the patched pinned upstream")
class StateArrayCacheTest(unittest.TestCase):
    def test_ref_cache_clear_and_index_invalidation_expire_state_arrays(self):
        cache = collections.OrderedDict([
            (("A", (), "all"), object()), (("A", ("part",), "he"), object()),
            (("B", (), "en"), object())])
        ref = ref_factory(SOURCE, state_cache=cache)
        ref.remove_index_from_cache("A")  # state can outlive every cached Ref alias
        self.assertEqual(list(cache), [("B", (), "en")])
        ref.clear_cache()
        self.assertEqual(cache, {})

    def test_one_database_load_per_node_and_language_within_a_bound(self):
        cache = collections.OrderedDict()
        function = extract(SOURCE, TEXT, "Ref", "get_state_ja", _state_ja_cache=cache,
                           STATE_JA_CACHE_LIMIT=3)
        loads = []

        def ref(title, address, virtual=False):
            node = SimpleNamespace(is_virtual=virtual, version_address=lambda: list(address))

            def state_node(hint):
                loads.append((title, tuple(address), hint[0][0]))
                return SimpleNamespace(ja=lambda lang: [title, address, lang])

            return SimpleNamespace(index=SimpleNamespace(title=title), index_node=node,
                                   get_state_node=state_node)

        self.assertEqual(function(ref("A", ["x"])), ["A", ["x"], "all"])
        self.assertIs(function(ref("A", ["x"])), function(ref("A", ["x"])))
        self.assertEqual(len(loads), 1)
        for other in (ref("A", ["y"]), ref("B", ["x"])):
            function(other)
        function(ref("A", ["x"]), "he")
        self.assertEqual((len(loads), len(cache)), (4, 3))
        function(ref("A", ["x"]))  # the oldest entry was dropped
        self.assertEqual(len(loads), 5)
        self.assertIsNone(function(ref("C", [], virtual=True)))
        given = SimpleNamespace(state_node=lambda _node: SimpleNamespace(ja=lambda _lang: "given"))
        self.assertEqual(function(ref("A", ["x"]), vstate=given), "given")
        self.assertEqual(len(loads), 5)


@unittest.skipUnless(SOURCE, "set SEFARIA_CPU_SOURCE to the patched pinned upstream")
class SuffixProofBoundaryTest(unittest.TestCase):
    def test_equal_last_refs_do_not_prove_equal_title_history(self):
        history = extract(SOURCE, RESOLVER, "IbidHistory")
        left, right = history(), history()
        old = SimpleNamespace(index=SimpleNamespace(title="Old"), normal=lambda: "Old 1")
        recent = [SimpleNamespace(index=SimpleNamespace(title="Recent"), normal=lambda i=i: f"Recent {i}")
                  for i in range(3)]
        left.last_refs = old
        for ref in recent:
            left.last_refs = right.last_refs = ref
        self.assertEqual(left.last_refs, right.last_refs)
        self.assertIs(left.get_ref_by_title("Old"), old)
        self.assertIsNone(right.get_ref_by_title("Old"))


if __name__ == "__main__":
    unittest.main()
