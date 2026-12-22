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
  (`נח`, `צו`) alone counts only in bold.
- `parenthesized_emendation`: in `(old) [new]` the parenthesized word is
  the reading the editor rejects, never a citation.
- When a portion word is dropped, the ibid history it replaced is
  restored (`history_before`), stopping at a heading `<hN>` and at a bare
  daf address that was never placed (`_BP_UNPLACED_DAF_RE`). A history
  that began before the last heading is never restored past it, whether
  the portion word or emendation came before the heading or after it
  (`_history_crosses_heading`).
- `portion_ibid_ref`: a `(שם …)` after a dropped portion word continues
  the book of that portion. Sefaria's reading is kept only when it is one
  verse inside the portion and the address prints its chapter or the
  verse holds the lemma; a lemma of several words must be in the verse
  even then. After a dropped multi-word lemma, `lemma_ibid_agrees`
  requires an ibid that inherits the chapter (`(שם שם ה)`) to reach the
  lemma's verse (an ibid that prints its chapter passes); a citation that
  names its work is never that ibid, however many lines later it comes;
  and a bare
  `(שם)` after a dropped lemma at the start of a line is skipped. Verse comparisons use the
  qeri (the ketiv is removed).

### Shulchan Arukh commentator notes, #7642 (`tests/test_sa_commentator_note.py`)
- `sa_commentator_note_ref`: the Taz or the Shakh with a siman and a
  se'if katan (`(סימן שע"א בט"ז ס"ק ג')`, `הש"ך חו"מ סימן כה סק"א`,
  `סי' קכ"ג בט"ז סוף ס"ק ה'`) resolves to that note; without a writer
  (`_sa_unnamed_heading_note`) only the Taz or Shakh of the source's own
  siman, only when the reference opens the note and the quotation after
  it proves exactly one of them (the other holding no run of its words).
  A two-letter note with a 100+X twin (`סקי"ג`) is 100+X when the words
  next to the citation prove it, when they hold a run of 100+X and none of
  X (the resolver's own reading of the letters: `סקל"ד` in Avnei HaEfod is
  Shakh CM 66:134), or when the writer names the authorities the note
  brings (`מדברי בעה"ת והרמב"ן שהובאו בש"ך חו"מ סי' ס"ו סקי"ג`: 66:113
  cites both, 66:13 neither; `_sa_brought_authorities`); otherwise the
  printed X stands (`עש"ך סקי"ב` in Netivot on 46 is 46:12).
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
  old target, and is dropped otherwise. The ibid history is unchanged.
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
- Incremental relink: a line that is a heading or holds an unplaced daf
  address is flagged as moving the ibid context, and adding or removing
  one forces the book's context probe to fail (full book), as an added
  citation already did.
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

Final engine (`engine_src=f0e6917f90707476`) against the published
release, whole library (8,372 books): the first review's engine
(`c63ab4440bfeab47`) run on every book (0 failed), plus the second
review's changes, measured below on every book they can reach.

| change | links |
|---|---|
| added | 83,365 |
| removed | 7,072 |
| re-targeted (same span) | 436 |
| re-spanned (added / removed) | 1,252 / 973 |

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

## Not fixed (open)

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
