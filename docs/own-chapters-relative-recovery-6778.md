# Construct own-chapter citations: PR #25 / issue #6778

`בפירקין דלעיל (דף כא.)` supplies a printed address in the source's
tractate, but does not by itself identify the cited work. Direction,
availability, candidate work and attribution still constrain recovery.

The independent review corrections are deliberately local to this construct
locator; `בפירקין לעיל` and ordinary relative addresses retain their rules.

- An immediately attached retrospective self-explanation, including
  `פירשתי דלא ...` and `פרישית לה`, identifies the commentary. The new
  ownership proof checks the entire visible clause against foreign works
  before upgrading the target. Coordinated, comparative, subordinate,
  prospective and sentence-separated predicates do not supply this proof.
- The library's Tosafot Zevachim 66a text, `בסוף פירקין דלעיל (דף סה:)
  פירשתי דלא ידעינן מנא ליה עיכובא בעולה`, targets Tosafot 65b under
  controlled NER inputs. The 36a `לכל הלשונות שפי' בפירקין דלעיל
  (דף כט.)` does not invent a Gemara target, regardless of whether the
  locator was tagged NAMED or RELATIVE.
- Coordination alone cannot erase an earlier author or tractate. A reset
  requires a new discussion predicate after the locator and validates the
  complete prefix (bounded to 64 words). Only a coordinated, known tractate
  immediately governing a completed discussion can be left behind, as in
  `ובגיטין פליגי ... ובפרקין דלעיל (...) איפליגו`. A second work, an
  unknown book or a writing predicate still vetoes the new recovery.
- The `למ"ד` discourse exception is local to this construct, with known
  commentary aliases still authoritative. Existing ordinary relative
  citations do not acquire this exception.
- A correct existing Gemara segment or own-commentary segment retains its
  precision. The printed daf never supplies a commentary segment number.
  Without independent self-ownership proof, an existing commentary at the
  printed address follows its legacy validation; the new address recovery
  cannot replace its work with Gemara.

`tests/test_own_chapters_attribution.py` exercises process_batch using the
repository's controlled NER/Ref fixtures: library examples, existing and
failed candidates, alternative NER classifications, long scope, availability,
HTML, niqqud, UTF-16 offsets and boundaries. The fixture disables the upstream
chapter-led retry because it does not implement RawRef cloning. Existing
chapter/relative/attribution suites cover those paths separately. CI's pinned
Sefaria CPU differential tests are also required in local qualification.

The local differential matrix compared 2,800 controlled cases per engine
against main `dc0c2ba`: two commentary sources, five locator forms, seven
prefixes, four suffixes, five candidate states and two NER classifications.
All existing emitted targets were retained, and both nonconstruct forms had
identical output. The 420 changes were additions on construct locators.
This is a bounded synthetic scope check, not a corpus recall measurement.

These checks are not a full-corpus replay or live-model qualification. They
do not re-establish the original PR's corpus counts. No published link payload
is changed by merging source code: a **full relink and library import** remain
required. The fingerprint review records the combined engine after PR #24;
the published baseline must not be adopted as output-neutral.

## v44 follow-up: the reported Reshimot Shiurim line, brackets, KSK, NER misses

**Root cause of the original example** (Reshimot Shiurim on Yevamot, line
1315, quoting Rashi). The live NER tags `ובפרקין דלעיל (דף יז:` as
NAMED+NUMBERED (resolution failed) and the address recovers Yevamot 17b, but
`relative_clause_is_clear` vetoed it: the clause starts after the coordinated
`ובמס' נדרים (דף עד.)` and reads `פליגי בה ... להפרת נדרים ... אין זיקה`, and
the bare noun `נדרים` (annulment of *vows*) was taken for a second tractate.
The earlier claim that the example passes used `ובגיטין ...` without that
noun. Fix: inside a completed discussion governed by a coordinated tractate
(in the clause, or immediately before the parenthesized address that closed
it), a bare, ungoverned repetition of THAT tractate's name is subject matter.
Prefixed/governed forms (`בנדרים`, `מס' נדרים`, `עיין נדרים`), other
tractates, writers, and the clause's last word still veto
(`tests/test_own_chapters_coordinated_topic.py`). Library scope: 13 non-KSK
lines carry a coordinated `ו...פרקין דלעיל/דלקמן` locator; in a 246-line live
diff only the reported line (and its perturbations) changed.

**Square brackets (Sefaria only).** `לקמן [דף נג.]` / `[לעיל דף ה.]` are
rewritten character-for-character to parentheses before analysis, so every
parenthesis guard applies unchanged and offsets/hash are the original's.
Only complete relative daf addresses with a canonical daf numeral are
touched (not `[ע"א]`, `[שם]`, `[ריש ע"א]`, `[סוף ע"ב]`, `[ד"כ ע"א]` = דף כ,
`[ד"ה ...]`, or a daf without amud). Live sweep of all 751 such sites in 694
Sefaria lines: +97 links, 0 removed or changed, no ibid spill-over. Every new
link was read against the target text: 97/97 right work and tractate, 92/97
exact amud. The 5 are addresses misprinted in the source itself; by policy a
misprinted bracketed address (~5%) links as printed, exactly like a
misprinted parenthesized one. Chavruta (placed, ToratEmet) would gain 162 but
scored 49/60 — its brackets often cite its own notes or another commentator —
so non-Sefaria books, like KSK, keep their brackets.

**KSK stays excluded.** A 115-occurrence stratified sample read against the
Bavli: 83.5% exact amud, 89.6% right tractate; ~1,100 occurrences sit under
sub-headings of rishonim quoted from another tractate (and identical passages
are copied into several tractates' volumes, e.g. `ובפירקין דלעיל [קי"ח ע"ב]`
in Bechorot = Yevamot 118b).

**No NER-miss fallback.** Among sampled uncovered `לעיל/לקמן (דף X)` sites in
positioned books, the NER tagged the address in 80/80 (Sefaria) and 49/50
(placed) cases; the gap is guard/ownership decisions, not untagged text.
