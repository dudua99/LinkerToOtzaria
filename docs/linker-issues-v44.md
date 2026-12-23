# v44 linker issues: engine fixes and validation

Issues labelled `linker` against seforim.db v44 (#7720, #7643, #7642,
#7631, #7372, #6778; #7617 is fixed in SeforimLibrary) were traced to
general engine causes, and the same causes were then searched for across
the whole library. Every fix is a rule in `src/link_books.py` (headings in
`src/line_baseline.py`); no target is hand-edited. Precision comes before
recall: when the evidence is not decisive, a rule keeps the production
result or emits nothing instead of guessing.

## Rules

### Fused daf addresses, #7720 (`tests/test_fused_daf_7720.py`)
- `fused_daf_sites` / `fused_daf_citations`: a tractate followed by a daf
  numeral fused to its `ד` (`ביבמות דל"ג`, `ביבמות דל"ג ע"ב`) that NER
  does not tag is rebuilt from the text. An address with an explicit
  `דף` is not rebuilt; it may only open a list.
- The record is emitted after the line's NER citations, never overlaps
  one, never enters the ibid history, and passes the section-heading
  check (`heading_work_contradicts`).
- Abstains on: a writer or another work in the clause, `ד"ה` or a writer
  after the address, numerals that are usually words (`ס"ד`, `מ"ד` …)
  without a quotation verb or a printed amud; `ל"ד` only before what
  `לא דמי` compares (`גם בשבת דל"ד למוקצה`, `כלל`, `מידי`), since after
  a tractate it is usually daf 34 (`דיבמות דל"ד`, `בנדרים דל"ד`) (after a place word such as
  `במסכת`, these clause openers still need the amud, unless a quotation
  verb precedes the place word: `כמבואר בש"ס נדה דל"ד`), a repeated phrase, Yerushalmi
  column marks (`ע"ג`/`ע"ד`, optionally after `ס`/`ר`), a numbered
  chapter that does not contain the daf, and a daf outside the tractate.

### Relative commentary addresses, #7643 (`tests/test_relative_commentary_7643.py`)
- `relative_commentary_citation`: `תוס' / רש"י לקמן / לעיל <daf><amud>
  (ד"ה X)` in a tractate's commentary (Sefaria, or a book placed by its
  daf headings) resolves to that commentary on the same tractate. The
  amud must be printed (`.`, `:`, `ע"א`).
- Narrowed to the dibbur hamatchil through `_dh_segment_matches`; when
  the heading is not found at all, the link is the amud (`עב:` →
  Tosafot on Shabbat 72b).
- No link when the heading is found only on a neighbouring amud, or when
  the quoted words are not on the printed amud but open a heading
  elsewhere in the commentary (a misprinted daf). Glosses and
  self-references, an open quotation of another writer, and another
  tractate or work in the clause abstain. The ibid history is not
  touched.

### Bare portion names, #7631 (`tests/test_bare_portion_name.py`)
- `bare_portion_name_misread`: a single word that spells a portion's
  name (`וישב`, `צו`, `ויבא` …) is not the whole portion unless the text
  proves it: a portion marker word before it, a place inside the same
  parenthesis, a quoted verse of that portion next to it
  (`_bp_quoted_verse`), or a line or bold heading that is the name alone
  (or with its special Shabbat / new month). A numeral-valued name
  (`נח`, `צו`) alone counts only in bold. A name of three letters or more
  that a verse is announced from (`שנאמר (משפטים) כי תצא אש וגו'`,
  `כתיב בתורה (נשא)`) needs no further proof; a two-letter one is also a
  word or a chapter number (`שנאמר (נח) הלא פרוס`, Isaiah 58) and does.
- `parenthesized_emendation`: in `(old) [new]` the parenthesized word is
  the reading the editor rejects, never a citation.
- When a portion word is dropped, the ibid history it replaced is
  restored (`history_before`), stopping at a heading `<hN>` and at a bare
  daf address that was never placed (`_BP_UNPLACED_DAF_RE`). A history
  that began before the last heading is never restored past it, whether
  the portion word or emendation came before the heading or after it
  (`_history_crosses_heading`).
- `portion_ibid_ref`: a `(שם …)` that prints numbers, after a dropped
  portion word, continues the book of that portion only when that book is
  also the work printed last before it (`printed_work`: the last citation
  that printed its own title, or a tractate printed at a daf bracket,
  linked or not). When another work, or one no citation could read, was
  printed last, Sefaria's reading in the portion's book is not linked: only
  the word that is no citation suggested it (`(מלכים א יז א) ... וירא -
  ... (שם יט ג)`). When a heading lies between that print and the `שם`,
  no printed work is known, and Sefaria's reading is linked only if its
  verse holds the portion word itself. In both cases the words the line
  explains outweigh what was printed before it: when the line opens with
  distinctive words of the very verse the `שם` prints (`line_lemma_ref`:
  `יעקב שלם - ... (שם לג יח)` is Genesis 33:18, not Exodus 33:18; `וירא ה'
  כי שנואה לאה - ... (שם כט לא)` below a heading), it is linked. Sefaria's reading is kept only when it is one
  verse inside the portion and the address prints its chapter or the
  verse holds the lemma; a lemma of several words must be in the verse
  even then. After a dropped multi-word lemma, `lemma_ibid_agrees`
  requires an ibid that inherits the chapter (`(שם שם ה)`) to reach the
  lemma's verse (an ibid that prints its chapter passes); a citation that
  names its work is never that ibid, however many lines later it comes;
  the check does not apply when the `שם` reaches the work printed last and
  that is not the portion's book (`(שמואל ב יב א) ... (שם שם כה)`); and a
  bare `(שם)` is skipped after a dropped lemma at the start of a line, and
  wherever Sefaria reads it as the first verse of the dropped portion
  (nobody printed that verse). Verse comparisons use the
  qeri (the ketiv is removed).

### Shulchan Arukh commentator notes, #7642 (`tests/test_sa_commentator_note.py`)
- `sa_commentator_note_ref`: the Taz or the Shakh with a siman and a
  se'if katan (`(סימן שע"א בט"ז ס"ק ג')`, `הש"ך חו"מ סימן כה סק"א`,
  `סי' קכ"ג בט"ז סוף ס"ק ה'`) resolves to that note; without a writer
  (`_sa_unnamed_heading_note`) only the Taz or Shakh of the source's own
  siman, only when the reference opens the note and the quotation after
  it proves exactly one of them (the other holding no run of its words).
  A two-letter note with a 100+X twin (`סקי"ג`) is 100+X when the
  citation's own words prove it, or when the writer names the authorities
  the note brings (`מדברי בעה"ת והרמב"ן שהובאו בש"ך חו"מ סי' ס"ו סקי"ג`:
  66:113 cites both, 66:13 neither; `_sa_brought_authorities`). Words
  short of proof only confirm the resolver's own reading: 100+X when the
  resolver read 100+X and the words hold a run of it and none of X
  (`משעת כניסה לחופה ... וכן פירש הש"ך בח"מ סי' ס"ו סקל"ד` in Avnei
  HaEfod is Shakh CM 66:134). The citation's own words are the sentence it
  closes and the words that continue it in the same sentence
  (`_sa_note_own_words`), never the writer's next sentence or his own
  voice (`סקל"ד. ולענ"ד ...`), to prove or to veto. Otherwise the printed
  X stands (`עש"ך סקי"ב` in Netivot on 46 is 46:12).
- `sa_comment_opening_note`: a comment that opens with its note's bracket
  alone, untagged by the model.
- `hundred_note_misread`: a one-letter `סק"X` that the resolver read as
  100+X is rewritten only for a whitelisted se'if-katan commentator
  (`_SK_COMMENTATORS`, among them the Magen Avraham) named in or just
  before the citation, or earlier in the same sentence with no other
  commentator or writing named after it (`גם השערי תשובה (...) ... והדר
  תבריה לגזיזיה (בסימן תקפ"ב (סק"ה)`), or the source commentary itself
  (`לקמן סק"ז` in Sha'arei Teshuvah); the Peri Megadim's Mishbezot Zahav
  counts, its Orach Chayim / Yoreh De'ah section printed or not rivalled
  by the source's; other writings (Tur, Beit Yosef, Bach, Perisha,
  Derisha, Darkhei Moshe, the writer's own earlier words) never. Without a printed siman
  only the source commentary's own siman places it. When the Shulchan
  Arukh section is not printed (`הש"ך סי' שי"ג סק"ב`), the resolver's
  section stands, unless the source is a commentary on another section
  that the same commentator also covers (`_SK_COMMENTATORS` lists each
  commentator's sections: the Shakh only Yoreh De'ah and Choshen
  Mishpat).
- `_sa_note_quoted_neighbour`: a quotation in the same sentence can move
  the link to a se'if katan at most two notes away, never across the
  author's own voice. `quote_match(anchored="lemma")` is used when the
  reference opens the note.

### Coordinated topics and bracketed relatives, #6778 (`tests/test_own_chapters_coordinated_topic.py`, `tests/test_bracketed_relative_6778.py`)
- `coordinated_discussion_tractates` / `drop_coordinated_topic_mentions`:
  a bare mention of a coordinated tractate inside its completed discussion
  (`להפרת נדרים` after `ובמס' נדרים (דף עד.) פליגי`) is the topic, so it
  does not disqualify the tractate's own relative address (רשימות
  שיעורים → Yevamot 17b).
- `bracketed_relative_as_parenthesized`: an editor's `[לעיל דף …]` is read
  exactly like the parenthesized form; only the two bracket characters
  are replaced, so offsets and every guard are unchanged. Sefaria books
  only; KSK stays excluded. See
  `docs/own-chapters-relative-recovery-6778.md`.

### Chapter names before a bracketed address, #7372 (`tests/test_chapter_phrase_7372.py`)
- `chapter_phrase_chapters` inside `parenthesized_address`: when NER joins
  a chapter phrase to a bracketed address (`דבהמוכר בית (ב"ב דף סו.)` →
  Bava Batra 66a), the address is read alone if the named chapter
  contains it. An unknown short name after a chapter word (`פרק`, `ריש`
  …) does not block it unless it belongs to another tractate.
- Abstains on: another tractate in the lead, a writer, work or `שם`, a
  writer just outside the citation, `ד"ה`, the Rif's pages, and a lone
  acronym. A list continued by `וד-` follows its head: a writer there
  blocks it, a genre word (`גמרא`, `סוגיין`) does not.

### Misread daf lists and Mishnah addresses (`tests/test_folded_daf_addresses.py`)
- `mishnah_daf_misread`: `(ב"ק ד' מ"א)` is Bava Kamma daf 41, not
  Mishnah 4:1 (`ד'` there means `דף`). A Mishnah word, a Mishnah-only
  tractate, or Tamid's Mishnah chapters before its Bavli keep the Mishnah;
  a daf past the tractate drops the misreading.
- `folded_daf_list` / `split_folded_daf_list`: `זבחים (י"א א', י"ג ב')`
  resolved to 17b; it is split into one citation per printed amud. A
  target the address prints stays as is; a list that cannot be split
  safely is dropped. A bracket opened after the first member is a note,
  not a member (`בבא קמא לו ב [דף יח א מדפי הרי"ף]`). One word read as a
  number before the tractate (`כ"ז בב"ב דף ע"ו א'`, "כל זה", folded into
  89a) is left out: the citation is rebuilt from the name (76a), and the
  next `שם` has its antecedent. So is a chapter's name before the
  bracket (`בפרק חלק (סנהדרין קב ב)`, read as 90b), when that chapter
  holds every printed amud.

### Misread relatives and section headings (`tests/test_misread_relative_parts.py`)
- `avodah_zarah_misread_relative`: `ע"ז` typed as a RELATIVE part is the
  tractate. Needs brackets, `דף` or an amud mark; not after a code or a
  Rambam commentator or under a Yerushalmi / Rambam / Tosefta heading; a
  Mishnah reading needs a Mishnah word.
- `non_directional_relative_ref`: a failed citation whose RELATIVE part
  says nothing of direction (`ע"פ`, `ז"ל` …) is read without it, when a
  title follows the word and the rest resolves alone, unambiguously and
  outside the current book. When that reading is a Rashi / Tosafot amud
  and the citation's own `ד"ה` follows the address
  (`להדיא ברש"י בבא מציעא (ק"ב, א) ד"ה קרי כאן`), the DH pass narrows the
  same link to the segment.
- `heading_work_contradicts`: under a recurring section heading of
  another work (Yerushalmi, Mishneh Torah, Tosefta), a Bavli / Mishnah /
  Tosefta target of the wrong work is dropped, on every path that emits
  records (NER, fused daf, comment opening, daf-only brackets). A
  tractate the heading's work lacks keeps its link, as does a
  cross-reference (`ראה`, `עיין`) in the bracket.
  `recurring_heading_labels` (`src/line_baseline.py`) also treats a plain
  `<work>:` line as a heading for five works (`_PLAIN_SECTION_WORKS`)
  when that work's tagged heading recurs at least three times.

### Daf-only brackets (`tests/test_paren_daf_zparen.py`)
- `paren_daf_sites` / `paren_daf_citations`: a tractate printed before a
  bracket that holds only a daf (`בברכות (דף נא.)`, `בחולין (ד' ק"א)`).
  `paren_chapter_daf_sites`: a chapter name unique in the whole Bavli
  (`בפרק מפנין (דף קכ"ח)`); a chapter phrase before the tractate
  (`בספ"ק דברכות (דף ה.)`) must contain the daf. Never a writer, another
  work (`clause_names_a_work`), a self-reference, another tractate, a
  Rif-paged source, or words an NER citation owns. In a Yerushalmi
  commentary only with a Bavli cue in the clause (`בבבלי`, `ש"ס דילן`);
  in a Mishnah commentary a comma form without `דף`, `ד'` or an amud mark
  (`(ו, ב)`) is left alone.
  The record stays out of the ibid history.
- `paren_daf_misnumbered`: no link when the quoted words sit elsewhere in
  the chapter but not on the printed daf or its neighbours.
- `printed_bracket_sites` / `printed_tractate_decision`: an existing
  record inside `<tractate> (<daf>)` that points to another work usually
  comes from NER reading only the bracket and Sefaria completing the
  tractate from context. It moves to the printed tractate when
  `paren_daf_citations` accepts the site (a tractate name that is also a
  common word needs a quotation), stays when the quoted words are in the
  old target, and is dropped otherwise. The quotation runs to the next
  printed site or resolved citation. The decision is made as the record is
  emitted, before it becomes the `שם` antecedent: a moved record is the
  antecedent in the printed tractate, and a dropped one is no antecedent.
  After a move, the correction governs later citations while the
  corrected record is their antecedent and no heading (tagged, or a plain
  `<work>:` line) lies between them (`printed_correction_live`). It reaches
  a citation Sefaria read in the refuted tractate, or in a commentary on
  it, that points back to the antecedent: a `שם` (`(שם ו' ע"א)`, `רש"י
  שם`, `בגמרא שם`), or a bare address right after `שם`/`התם` (`והתם [נ"ב
  ע"ב]`). Its address is what the citation prints, completed from the
  corrected antecedent, never a number Sefaria completed from the refuted
  history (`printed_correction_ref`, `printed_daf_side`): `שם` alone is
  the antecedent, `שם ע"ב` its daf at amud b, `שם ו' ע"א` daf 6a. A
  chapter (`פ"ב`), an ambiguous `ד' ע"ב`, or an address the printed
  tractate lacks gives no link; a chapter of the refuted tractate (`שם
  בפרק החולץ`) keeps Sefaria's reading. A bare daf with no such word keeps
  Sefaria's reading, judged by its own quotation like any untitled address
  (`quote_sibling_ref`): the printed tractate having that daf is no
  evidence (`דהתנן [ל"ט ע"ב] לא ילעוס חטין` is Pesachim 39b inside a
  Menachot correction). A tractate printed at the citation itself, or the
  refuted tractate's name printed again, governs instead.
- A refuted reading is never continued, corrected or not: when the printed
  tractate is not linked (it may be the day, `בשבת`; a section heading or a
  writer owns it; it lacks the address), and below a heading, the state is
  "refuted, nothing in its place", and a `שם` or `רש"י שם` that Sefaria
  reads in the refuted tractate is not linked until another citation, unless
  its own quotation proves another tractate at the printed address
  (`quote_sibling_ref`; תשובות מהר"ם 974, `(שם ט"ז ע"א) בהדי זה חומר בשבועות
  מבנדרים` is Nedarim 16a), which the next `שם` then continues. This
  is decided where the citation is read, before any rule can drop it.
- An address in a bracket right after a writer (`בפני יהושע בכתובות (דף
  ז.)`, `ובהפלאה בכתובות (דף ז.)`) is the writer's page, not the Gemara's,
  unless the Gemara is named after him (`קושית החתם סופר הנ"ל בהא דחולין
  (דף ק' ע"ב)`, `הלכות בית הבחירה ... בגמ' דידן בפסחים (דף ס"ו ע"ב)`).
- The state crosses batches and checkpoints (`printed_correction`,
  `printed_work`, `IBID_STATE_SCHEMA` 8).
- A tractate name that can only be the tractate (after `מס'` / `מסכת`, a
  chapter's own name, or a name that is no common word) governs its
  bracket without a quotation; `בשבת` alone still needs one.
- `neutral_parenthesized_address`: a word that names no work before a
  complete bracketed address (`בפסוק (דברים ז, יב)`, `במדרש [שמו"ר א,
  כז]`), each word fitting only its own kind of work; it runs last, after
  every other recovery path.

### Bavli daf or Mishnah (`tests/test_v44_bavli_mishnah.py`)
- `quoted_bavli_reading`: `(ברכות ו, ב)` is both Berakhot 6b and Mishnah
  Berakhot 6:2, and the resolver gave up. It is read as the daf only when
  there are exactly these two candidates, the address is a plain
  name + numbers (no `שם`, relative or chapter form), no Mishnah /
  Yerushalmi / Tosefta / Bartenura cue is in the clause, the source is not
  built on the Mishnah, the Yerushalmi or the Tosefta, no writer owns the
  address, the Mishnah does not hold the quoted words, and one of these
  proves the daf: the quotation after the address, a run of three or
  more content words just before it, or an amud mark on a lone daf
  numeral (vetoed by three quoted content words the daf lacks). The daf
  then passes every ordinary Bavli guard.

### Review fixes (PR #31)
- Book-wide state now crosses batch seams: the portion context (with the
  line it was set on), the dropped-lemma flag and the restored-history
  guard (where it was restored, and whether an unplaced daf address has
  since stopped it) are carried in `IbidContext` and its checkpoint
  sidecar (`IBID_STATE_SCHEMA` 6, validated field by field on restore).
  The output no longer depends on where a batch ends.
- Headings come from the whole book (`heading_line_indices`, passed as
  `heading_lines`): headings are not NER-eligible, so a batch never held
  them and the "a heading closes the portion context" guard never fired.
- A re-restored history is checked against the text since the last
  restore, in the same line or in later lines.
- Second review: the heading stop covers every restored history, not only
  a portion word after the heading: a portion word dropped before the
  heading, and an emendation `(לך) [לי]` after it, no longer let a `שם`
  under the heading reach the citation before it.
- Third review: the printed-tractate decision corrects the `שם` history
  (see Daf-only brackets above), not only the record; the 13/113 choice
  reads the words after the note only in its own sentence; and one
  reading of the book's headings (`_source_headings`) gives both the
  source labels and the history boundaries, so a plain `משנה תורה:` line
  that the labels read as a heading closes the restored history too, and
  the context probe flags such lines.
- Fourth review: every book carries ibid context (`requires_book_context`
  is true for any book). Sefaria reads every citation that prints no title
  from its history, not only a `שם` (a bare `(דף ו' ע"א)` is the previous
  citation's tractate), and so does the printed-tractate correction; the
  old `שם`-token gate let a transport seam or a line plan change such a
  link. It left out 445 of 8,372 books (27,157 of 8,068,680 lines); those
  books are now resolved with their history across batches, are never
  split between workers, and are reused line by line only through the
  context probe. The printed-tractate correction stops at a heading, needs
  a back-reference for a bare daf, and builds its address from the
  printed parts (see Daf-only brackets above).
- Own review before the fourth push. Instead of fixing the reported
  examples one by one, the rules the reviews kept coming back to were
  written as properties and checked on random books
  (`tests/test_engine_invariants.py`): the output does not depend on batch
  size or on a checkpoint; later lines never change earlier links; an
  incremental relink equals the full one; a linked `שם` is in the work
  printed last; the engine's own history never links below a heading; and a
  character outside the BMP only moves offsets. Their common root was that
  the tractate or work a line prints was recorded only when a link was
  emitted, so every early exit lost it. It is now recorded where the
  citation is read. Two independent adversarial reviews of the whole branch
  found the remaining cases (each has a test).
- Incremental relink: a line that is a heading, or prints a daf in any
  bracket or fused to its `ד` (`moves_ibid_context`), is flagged as moving
  the ibid context, and adding or removing one forces the book's context
  probe to fail (full book), as an added citation already did.
- `printed_daf_members` read the last character of the last character
  (`token[-1]...[-1]`), not of the token.
- UTF-16 offsets in lines with characters outside the BMP are read from
  one prefix table, not re-counted per span (a 16K-character line: 2.8 s
  to 0.07 s).

## Validation

- Unit and `process_batch` tests for every rule (see the test files
  above).
- Blind QA by independent reviewers against the target text, per family,
  on stratified samples of added, removed and re-targeted links.
- Full library run (8,372 books) on an isolated runner, compared with the
  published release (`engine_src=20e38687fefd629a`). The baseline was
  re-run on every changed book and was identical to the published output
  (noise floor 0).

Final engine (`engine_src=763a8f96e1bc12a5`) against the published release, whole
library: every book was linked by the fourth review's engine (8,372 books,
0 failed), and the 303 books its last two corrections can reach were linked
again with the final one (see "Fourth review" below).

| change | links |
|---|---|
| added | 83,304 |
| removed | 7,016 |
| re-targeted (same span) | 452 |
| re-spanned (added / removed) | 1,314 / 1,035 |

Blind QA, in two rounds:

1. An earlier candidate, run on 1,422 books: 562 cards, no wrong link
   added. 23 removals lost a good link; the final engine restores 20 of
   them (each case re-checked on the probe), and the other 3 are the
   one-letter `סק"X` notes listed under "Not fixed". On those same 1,422
   books the final engine differs from that candidate by 47 changes: 45
   added links and one re-span. Nothing is removed.
2. The pre-review engine (`engine_src=5ac2c19caabca2dd`), on the
   remaining 6,950 books: 230 stratified cards.

| kind | verdicts |
|---|---|
| added (80) | 75 correct, 4 follow a misprint in the book, 1 right siman but Sefaria numbers the Taz's se'if katan differently from the print |
| removed (90) | 88 correct (most are bare portion names, section numbers and bracketed text corrections, or a wrong tractate or amud); 2 were a whole-portion link on a portion name used as a heading |
| re-targeted (30) | 26 improved, 2 follow a misprint, 1 same quality, 1 regressed (below) |
| re-spanned (30) | 30 improved |

Every se'if-katan note in the library re-read from 100 + N to N (95
links: Shakh 82, Beur HaGra 6, Sma 6, Pitchei Teshuvah 1) was judged
against both notes' text: N is cited in 82, neither in 12 (an author's
slip to a neighbouring note), and 100 + N in one: `סקי"ג` in a responsum
of the Maharsham, Shakh CM 66:113, whose adjoining words do not quote the
note but name the two authorities it brings (`מדברי בעה"ת והרמב"ן
שהובאו`), which now choose it. The undecided case keeps the printed N.
One correct 100 + N link was dropped (`סקל"ד` in Avnei HaEfod, Shakh CM
66:134, whose words hold a run of 134 and none of 34); such a note now
keeps the resolver's 100 + N.

The review fixes, re-run on the whole library (8,372 books, 0 failed),
change 6 links against the pre-review engine, all removed, all in one
book (`אספקלריה אותיות א - מ`), all a `שם` read through a portion or
history set before an author heading. Each was checked against the
text: 4 were wrong links that the pre-review engine had added (3
Mishneh Torah, Berakhot 8 read as Deuteronomy 8 through `עקב`; a Zohar
passage read as Numbers 22:2 through `בלק`); 2 were borderline (a
commentary's verse, and the start of a portion, each reached across
another author's heading and portion citation). Nothing is added or
re-targeted.

The second review's fixes were measured on every book they can change:
- The heading stop, on the 40 books where a `שם` link follows a heading
  that its preceding link is before, with an emendation or a portion word
  between them (163 such links; the whole of each book was re-linked on
  an isolated runner, 0 failed): no link changes. The library's cases
  were already closed by the portion-word stop; the fix closes the
  remaining paths (a portion word before the heading, an emendation after
  it) for books and edits to come.
- The 13/113 choice, by calling `sa_commentator_note_ref` with Sefaria's
  real refs on every Taz/Shakh two-letter note in the library (8,436),
  with the previous and the final code: 2 change, both to the published
  and correct note (the Maharsham's 66:113 and Avnei HaEfod's 66:134).
  The two books re-linked in full show the same 2 changes and no other.

The third review's fixes were measured the same way. Every book with a
printed-tractate site on any line (2,784 books, found with Sefaria's real
library) and the one book with a plain `<work>:` heading line were
re-linked in full on an isolated runner (2,785 books, 0 failed) and
compared with the first review's engine. 36 links change, each checked
against Sefaria's text:
- 2 are the second review's known changes (the Maharsham's 66:113 and
  Avnei HaEfod's 66:134, kept because the resolver read 134 and the words
  are in the citation's own sentence).
- 24 re-targets: a `שם` or bare daf after a corrected tractate followed it.
  The fourth review keeps this for a `שם` / `התם` only (`בפסחים פרק מקום
  שנהגו [נ"א ע"א] ... והתם [נ"ב ע"ב]` is Pesachim 52b, not Bava Batra); a
  bare daf is Sefaria's reading again, right or wrong, as published.
- 3 removals are wrong links: a `שם` after a record the printed tractate
  dropped no longer continues it (Shabbat 22b for Nedarim 22b, Pesachim
  44b for Avodah Zarah 44b; and Leviticus 3:1 for a Chullin baraita).
- 6 re-targets move a wrong link to another wrong one (the writer meant
  his own tractate, and neither Sefaria's history nor the corrected one
  holds it).
- 1 was a regression, closed by the fourth review: `מפ' כל המנחות באות מצה
  [נ"ז ע"ב] ... וליתא דהתנן [ל"ט ע"ב] לא ילעוס חטין` is Pesachim 39b, as
  published, not Menachot 39b.

The heading change moves no link in the library (the only plain heading
line is in `אספקלריה אותיות נ - ת`). The 13/113 evidence bound, called on
every two-letter note (8,436) with the previous and the final code,
changes only Avnei HaEfod without a resolver reading; with the resolver's
reading, in the full run, it stays 66:134.

### Fourth review

The whole library was linked with the fix and compared with the third
review's output: 188 links change (88 removed, 83 added, 17 re-targeted), each
read in its text.

- Added: mostly a chapter's own name with its daf (`פ' כלל גדול (ע"ד סע"א)`
  is Shabbat 74a), which needs no quotation.
- Removed: a bare `(שם)` read as the first verse of a portion, and a writer's
  own page (`בקרן אורה בזבחים (דף כ"ד)`) read as the Gemara's.
- Re-targeted: mostly bare dapim, back to the published reading.

The measurement found these losses of right links, each closed with a test
before the push:

- Six verses of אספקלריה that the line's own opening words prove
  (`line_lemma_ref`).
- תשובות מהר"ם 974, Nedarim 16a: a `שם` proven by its own quotation.
- באר יצחק 279 (Chullin 100b) and נחל איתן, הלכות אישות 70 (Pesachim 66b):
  the Gemara named after a writer.

The last three were fixed after the full run. The 303 books those two
corrections can reach (a published Bavli link printed as a `שם` or a bare daf
is gone, or anything changed against the third review) were linked again with
the final engine (0 failed): exactly these three links came back and no other
link moved.

`--adopt-fingerprint` must not be used for this change: it moves the output.

## Not fixed (open)

- A bare daf with no `שם` before it follows Sefaria's history, right or
  wrong, exactly as in the published output (see Daf-only brackets).
- A `שם` after a daf the model did not tag (`ביבמות דל"ג ... שם`) continues
  the citation before that daf. In a sample of 22 of the library's 140 such
  places the great majority are right: the untagged daf is usually an aside.
- `תנן התם [daf]` is a common opening, and `התם` there points back to
  nothing; only a live printed-tractate correction reads it as a back-reference.
- A hyphen between chapter and verse (`(ויקרא כב-כד)`).
- Two-word parasha names.
- Verse quotations in the Talmud without an address (needs a QUOTATION
  module).
- #7617 (`<a data-ref>` links) is fixed in SeforimLibrary, not here.
- One-letter `סק"X` notes of the Bach, the Prisha (paragraphs, not
  se'if katan) and "אשל אברהם" (two works of that name) that the resolver
  read as 100+X stay unlinked, as the Beit Yosef's do: rewriting them to X
  was wrong in an earlier QA. Three such links were right in this round's
  sample.
- Segment narrowing that follows the wrong words (published before this
  round, not changed by it): words after a citation that belong to the
  next one (`כדאיתא פרק קמא דעבודה זרה (כ' ב'), ומותר ... כמכחול בשפופרת,
  כדאיתא בפרק השוכר` narrows to 20b:6), or a verse the Gemara quotes in
  several segments (`ברכות ח, א` with `על זאת יתפלל ... זו מיתה` narrows
  to 8a:9, not 8a:12). A rule that dropped after-words ending in
  `כדאיתא <citation>` was tried and rejected: in a blind sample, 55 of
  the 60 narrowings it would have undone were right.
