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
  daf address that was never placed (`_BP_UNPLACED_DAF_RE`).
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
  A two-letter note with a 100+X twin (`סקי"ג`) is 100+X only when the
  words next to the citation prove it; it is dropped when they hold a run
  of 100+X and none of X; otherwise the printed X stands (`עש"ך סקי"ב` in
  Netivot on 46 is 46:12).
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

## Validation

- Unit and `process_batch` tests for every rule (see the test files
  above).
- Blind QA by independent reviewers against the target text, per family,
  on stratified samples of added, removed and re-targeted links.
- Full library run (8,372 books) on an isolated runner, compared with the
  published release (`engine_src=20e38687fefd629a`). The baseline was
  re-run on every changed book and was identical to the published output
  (noise floor 0).

Final engine (`engine_src=5ac2c19caabca2dd`) against the published
release, whole library (8,372 books, 0 failed):

| change | links |
|---|---|
| added | 83,371 |
| removed | 7,073 |
| re-targeted (same span) | 437 |
| re-spanned (added / removed) | 1,252 / 973 |

Blind QA, in two rounds:

1. An earlier candidate, run on 1,422 books: 562 cards, no wrong link
   added. 23 removals lost a good link; the final engine restores 20 of
   them (each case re-checked on the probe), and the other 3 are the
   one-letter `סק"X` notes listed under "Not fixed". On those same 1,422
   books the final engine differs from that candidate by 47 changes: 45
   added links and one re-span. Nothing is removed.
2. The final engine, on the remaining 6,950 books: 230 stratified cards.

| kind | verdicts |
|---|---|
| added (80) | 75 correct, 4 follow a misprint in the book, 1 right siman but Sefaria numbers the Taz's se'if katan differently from the print |
| removed (90) | 88 correct (most are bare portion names, section numbers and bracketed text corrections, or a wrong tractate or amud); 2 were a whole-portion link on a portion name used as a heading |
| re-targeted (30) | 26 improved, 2 follow a misprint, 1 same quality, 1 regressed (below) |
| re-spanned (30) | 30 improved |

Every Shakh/Pitchei Teshuvah note in the library re-read from 100 + N to
N (32 links) was judged against both notes' text: N is cited in 28, 100 +
N in one (`סקי"ג` in a responsum of the Maharsham, Shakh CM 66:113, whose
adjoining words do not quote the note), and neither in 3 (an author's
slip to a neighbouring note). The undecided case therefore keeps the
printed N.

## Open items, second round (`tests/test_dashed_verse_and_cut_words.py`, `tests/test_other_work_addresses.py`)

All counts are of the last full run (2,831,110 records).

### A dash between chapter and verse
- `dashed_chapter_verse`: `(דברים כג-יט)`, which cannot be a range of chapters
  (descending, equal, or past the book's last chapter), is chapter and verse.
  About 1,050 of the 1,606 `<book> X-Y` were unlinked for this reason. After a
  citation of the same chapter the resolver read the pair as verses X-Y of that
  chapter (`(ויקרא כה-מא)` gave 25:25-41); the pair wins there too.
- `dashed_verse_misread`: an ascending pair (`(בראשית ט-כא)`) stays a range
  unless the quotation beside it is verse Y of chapter X. Without a quotation
  (132) or with a stronger one elsewhere (83) nothing changes.
- Never after a midrash (`מד' תהילים כא-יט`).

### Numbers and words the NER cut
- `cut_number_citation`: `(דברים ט"ו כ|"א)` was verse 20; the whole printed word
  is the number. Letters that are no number (`ביבמות ד|"משולחן גבוה`) are dropped.
- `whole_word_end`: an anchor covers the word it ends in (niqqud, `אעפ|"י`).
- In all records no anchor is empty, beyond the line, inside a tag or in the middle
  of a surrogate pair. Offsets that look beyond the visible text count the
  bodies of `line_note` (lines snapshot, schema 7). 90,651 spans cross an unclosed inline tag
  (`<b>`, `<small>`); the tag pair closes outside the anchor, which is harmless.

### List marks (`bare_letter_misread`, `listed_number_ref`)
- `(ברכות כא) (ב) השיב`: the second item of a list, not side b.

### An address of another work (`other_work_ref`)
- `responsa_code_misread`: `חת"ס (יו"ד סי' פ"א)`, `בחלק חו"מ סי' ד'`: a responsum, not
  that siman of the Shulchan Arukh or the Tur. The untitled simanim that go on
  from it on the line are dropped with it. Commentators who follow the code's
  simanim keep their link.
- `abbreviation_work_misread`: `בפ"ה מ"ב` (II Kings), `מ"ב, ע"א` and `תשו' מ"ב`
  (Mishnah Berurah), `ח"א` without `כלל` (Chayyei Adam), `פרק ד' מיתות`,
  `בראשית כ"ט בו`.
- `chapter_of_named_tractate`: `מפרק בתרא | דיבמות` was read in the tractate cited
  before (1,516 of 1,955 such records were in the wrong tractate). The number of a
  chapter never becomes a page of a book paged by daf (`הר"ן פ"ב דכתובות`).
- `untitled_verse_ref`, `untitled_tosefta_ref`: a lone `(פסוק יב)` or `בתוספתא פ"ב`
  takes its book from the ibid history. The words beside it decide; without
  them the target stands only when it is the source's own chapter or tractate,
  or one cited or named just before.
  Two words that no other verse N of these books has are enough for the resolved verse
  (71 of 72 such records were right; the wrong one leaned on `היום הזה`, now excluded).
- `midrash_on_book_ref` (`מד' תהלים פ"קו`), `yerushalmi_list_ref`.
- `page_four_misread`: `(שבת ד' ע"א)` is page 4a or daf 71 (`ד'` for `דף`); 1,384
  records had 71 or 72. The words around it are weighed against both pages: about 820 move
  to page 4, 280 that nothing decides are dropped, the rest stay.
- `prose_tractate_ref`: `בחולין בגיד הנשה [צ"ד א']` took its tractate from the citation
  before. The words decide between the two tractates; 308 records move to the tractate the
  sentence names, 97 are dropped (`ולא (לא)` among them).
- `own_tractate_page`: a book on one tractate writes `כדאמרינן [ל"ד ע"ב]` and `רש"י מח:`
  for its own pages, and the resolver gave them to an older citation's tractate. 920 dafs
  and 97 commentary pages move to the book's tractate, 755 and 198 are dropped. It never
  acts when the resolved tractate is named within 200 letters. `התוס' צ"ב` (needs
  explaining), `תוס' י"ט` (Yom Tov), `רש"י מ"ד`, `מ"ט` are no pages, in any book.
  A third tractate named beside the page counts only when it has a Gemara
  (`בענין כלים [כ"ז ע"א]`).
- The tractate names these rules read leave out two-letter abbreviations: `לעי' [ח' ע"א]`
  is "see above", not Eruvin (`סנ'` alone has no other meaning and stays).
- Before a daf that these rules leave undecided is dropped, `quote_sibling_ref` may still
  prove another tractate by the quotation (`מפרק כל הבשר (ק"ו ע"א) דאמרינן ...` is Chullin,
  read first in the tractate cited before). A tractate these rules did choose is not replaced
  by it again.
- `ibid_side_misread`: `[שם ע"ב]` read as daf, chapter or siman 72 (50 records).

### Marked portions (`marked_portion_ref`)
- Sefaria knows only `פרשת X`; `פ' X`, `פר' X`, `סדר X` always failed, and the NER
  cuts `אחרי | מות`. About half are sections of another work (Sifrei, Zohar,
  sermons), so the portion is linked only beside three words of its own.
- `כי תצא אש` and `אחרי מות משה` are other verses, not portions.

### "שם" after a printed address (`printed_ibid_citations`, `tests/test_printed_ibid.py`)
- The line's citations are read once more in printed order, after every pass: each complete
  address, whoever read it, is the *place* the next `שם` goes on from. The place, with what
  is known against it, is kept in `IbidContext.printed_place` (state schema 7), so batch cuts
  and checkpoints change nothing. The resolver's own history is not touched.
- An existing `שם` link after an address the resolver never saw is read again from that
  address, or dropped (`(שמואל א כח, יא) ... (שם י"ט)` was Psalms 19). After an address the
  resolver did see, its `שם` links stay as they are.
- A bracket that opens with `שם` and has no link is read by the printed-address families as if
  the place stood in the same bracket: `(שם ו ע"ב)`, `(שם שם ב)`, `(שם פסוק ג)`, `(שם פ"ב מ"ג)`,
  `[שם]`. `(שם ה)` after a verse is a chapter or a verse: the one that exists, or that the
  quoted words are in. A bare `(שם)` after a verse is that verse, or the verse of its chapter
  quoted there; with no quotation it is left alone.
- What needs a proof (the quoted words, or a chapter of that tractate named before the
  bracket): a writer or another work named on the way, a place that is a commentator's, a
  bracket of several books, `דכתיב (שם)` after a page and `אמרו חז"ל (שם)` after a verse, a
  bracket closing an extract that quotes a verse of its own, `[שם]` opening a gloss, and
  an address after a citation that was not placed (`(שם)` alone there is that citation, and
  stays unlinked). A heading ends the chain. A footnote has a
  chain of its own.
- `line_baseline.moves_ibid_context` flags every line with a bracket: such a line may move the
  place even where the NER found nothing.

### "לעיל", "לקמן" before a page (`relative_page_citations`, `tests/test_printed_ibid.py`)
- `התוס' לקמן (דף ל"ח ע"א)` in a book on one tractate, at a line whose own page is known, when
  the page is on the side the word names. A writer right before the word owns the page. A
  writer, a book or another tractate named earlier in the sentence needs the quotation.
  `בפירקין דלעיל (...)` keeps its own rules, `כמ"ש לקמן (...)` is the writer's own note, and a
  book named `X על מסכת Y` stays unplaced (`talmud_positions`).

## Not fixed (open)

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
- An ascending `<book> X-Y` without a quotation, and a marked portion name without
  words of the portion beside it: nothing proves the reading.
- `הרב"י בספרו יו"ד סי' N` is the code itself, `פלוני בספרו` another book: `בספרו` proves
  neither (95 records with `בתשובה`, of which only `בתשובה`, `בתשובתו` are dropped).
- `סי' N` against 100 + N: of all records whose target is not the printed number,
  294 differ from it by exactly 100. 44 were read, and none is a misreading.
  `סקי"ג` that may be 13 or 113 is decided by no text beside it.
- Wrong links seen in the sample whose cause cannot be decided safely:
  a `ס"ק N` after another commentator read as the Mishnah Berurah (`דור המלקטים`);
  `מ"ב סימן N` in books that preceded the Mishnah Berurah (`הרי בשמים`, `כף החיים`);
  `ח"א כלל N` of `בית האוצר`; `בנדה ג' שם` read as the Mishnah; the Vilna numbering
  of a Tosefta that Sefaria numbers by Lieberman; sections of the Mekhilta or the
  Sifra read as portions (`אספקלריה`, about 60); bold folio headings
  (`<b>סא.</b>`, about 25); and addresses misprinted in the book itself.
