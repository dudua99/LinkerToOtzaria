# v45: recall round, and wrong links it found

## Addresses read from the printed text

The NER finds most citations, but often glues the word before a bracket to them (`בפסוק
(בראשית א, ב)`, `אמרו חז"ל (שבת לא ע"א)`), and Sefaria's resolver then fails on the whole
entity. In a sample of 1,222 missed citations 71% failed this way; 6% were not tagged at all.
Such an address needs no model: it is read again from the text, after every NER citation of
the line, where no link stands yet.

### The shared pass (`printed_address_citations`)

A bracket is linked when its **whole** content is a list of complete addresses. Where it is not, each part between
semicolons that names its own work is read by itself (`_pa_separate_parts`): `(ראה ערך הדחה; חולין ח ב)`. Nothing
goes on from one such part to the next, so these stay unlinked: numbers alone; `ע"ז` that may be 77 (`ט"ז יו"ד סי' ב`,
with a section or a label after the name, is the Taz); and, after a code, a name that is also that of hilkhot
(`(רמב"ם גזרות פ"ב; שבת ל ב)`). Every other part after a code is read. Each family is a generator over the
normalized text (`_pa_view`: no tags or niqqud, one spelling of quotes and dashes, offsets
kept); two families that read the same words as different places cancel each other. The target
must exist and have text.

| Family | Reads | Decides by |
|---|---|---|
| `_pa_bavli` | tractate + page, ranges, second pages, lists | a chapter named beside it must hold the page; `X, א\|ב` is a page unless the quotation says otherwise |
| `_pa_mishnah` | Mishnah, Yerushalmi, Tosefta | `פ"X ה"Y` is never the Mishnah; a Tosefta halakhah when quoted or when the editions agree on it |
| `_pa_tanakh` | book, chapter, verses, lists | words quoted beside it from another verse block it |
| `_pa_halacha` | Mishneh Torah, Tur, Shulchan Arukh and their commentaries, some codes and responsa | the writer or the section must be printed; `(או"ח סי' X)` alone is not linked |
| `_pa_rabbah`, `_pa_midrash`, `_pa_zohar` | Midrash Rabbah, other midrashim, Zohar by volume and page | sections whose count differs between printings only when quoted |

Passes of the same kind for a name printed before its bracket: `paren_daf_citations`
(`בפרק הזהב [נ"א ע"א]`, `בסוף דם החטאת [דף צ"ז ע"ב]`), `writer_daf_citations`
(`בתוס' ב"ב (דף מט ע"ב)`), `mishnah_named_citations`, `tanakh_name_before_citations`,
`zohar_name_citations`, and `midrash_named_citations` (`בבראשית רבה (ח, ה)`, `במדרש רבה וירא (פמ"ח)`,
`ובפרקי דרבי אליעזר (פרק לד)`): the bracket is read as if the name stood in it. `שמות רבה (שמות ג, ב)` is the verse
expounded; `במ"ר (פ"ח)` may be Bamidbar Rabbah or "in Midrash Rabbah", and is linked where the quotation tells.

A final letter in a numeral is the letter it stands for (`ך'`, `ק"ן`), and a `ם` that opens one a misprinted `ס`
(`ברכות ם, ב`), in an existing link too (`samekh_misprint_ref`); `שם` is always the word (`_numeral_letters`).

### What the page prints (`without_words_in_tags`, `corrected_line`)

Two things in a line are no address of its writer, and are blanked before anything is read, at the same length and
offsets:

- **The inside of a tag.** `<span title="x > (שבת לא.)">` prints nothing. A tag ends where a browser ends it, not at a
  `>` in a quoted value; Hebrew, brackets and angles in it are blanked. So is a comment, `<!-- (שבת לא.) -->`.
- **A reading the editor rejected.** `בשמות רבה (פ"ג) [פ"ז]` is chapter 7. Printed editions keep the old reading in
  parentheses with the right one after it in brackets; 5,600 lines of the library have one. Both must be numbers of one
  kind. None of these is a correction: `(דף מ') [ע"ב]` (the side is added), `(משלי טז) [ו]` and `(י"ג) [לא] תאכל` (a word
  is), `(ע"ז מ"ו ע"ב) [ת"ש]`, `(לא) [שלא]` (words), `(בפ' מהג"מ) [בפי"ד מהל' נזק"מ]` (names of hilkhot), `(דף ס"ו ע"ב) [ברכות פ"ח]` (another citation), `(פ"ג) [12]`
  (a note), `(פ"ב) [מט, ב]` (another edition's page), `(דף ח) [נ"א ט]` (other books read 9), `(סימן קפ"ב) [ס"ה]`,
  `(פ"ב) [מ"ג]`, `(פ"ג מ"ב) [י"ט ע"ב]` (a se'if, a mishnah or a page is added). `ס"ב` is se'if 2 as well as 62, and the words before the parenthesis tell
  (`_cr_adds`): `סימן (נ"ז) [ס"ב]` is siman 62, `חולין (ל"ח) [ס"ו]` page 66 and `סימן תרע"ז (כ') [ס"ד]` se'if 4, but in
  `או"ח (קע"ד) [ס"ב]`, or where nothing tells, the printed siman stands. `[צ"ל ...]` always corrects.
  Two full citations, each with its book, stay two links.

The model reads the line as it is, so its link may stand on the rejected address. It moves to the new one
(`corrected_address`: `Yoma 25` at `יומא (כ"ה) [ס"ה]` is Yoma 65) and covers both. Where the model read the new address
too, the old link goes; where the target's numbers are not the corrected ones, there is no link; where the new address
does not exist (`(קי"ט) [קס"ה]`), nothing was corrected. A `שם` goes on from
the new place, and `(שם ט)`, which Sefaria reads in the old chapter, is read in the new one.

### Whose address it is (`_pa_owner`, `_pa_owned_ref`)

`מאירי (ביצה דף ו.)` is the Meiri, not the Gemara. The writer or the work named in the clause
before the bracket, or right after it, owns the address, whether the link is new or the resolver made it
(`owned_address_ref`): `רש"י (בראשית ו, ו)` is Rashi on that verse, and a `שם` after it goes on from the verse. Then the link goes to that writer's own text on
exactly this address, when the library has it, and otherwise there is **no** link. The names
come from one table (`_WORKS_*`, `_PA_WRITERS`), which also holds the works that our library
has and Sefaria does not (`חשוקי חמד`, `קרן אורה`). A name that is also an ordinary phrase
owns only the address right after it. The words at the bracket may say that the address is not of his text
(`_pa_not_his_text`): `רש"י [על פי הגמרא בסנהדרין יא א]`, `קשה לרש"י דבמנחות (דף כ"ו) קתני`, and `על פי זה פירוש המשנה (אבות ב א)`,
which explains that mishnah, while `בפירוש המשנה (...)` is the Rambam's.

Some works number their own simanim beside a tractate's name, or follow Mishneh Torah (`_PA_OWN_NUMBERS`): `חזו"א (ב"ק י ח)`,
`קוב"ש (כתובות נד)`, `אור שמח (תרומות ד ב)` are no page and no mishnah, and an existing link there is dropped, unless a
page or a mishnah is printed as such (`דף`, `ע"א`, `מ"ג`) in that very address, or the bracket holds a lone `טז.` (`בכורות כה. ה.` is siman and
sub-siman). `חזו"א (יו"ד סי' פ"א)` is not the Shulchan Arukh.

#### An owner whose text we do not have (decided policy, #48)

`וכתב החשוקי חמד (ברכות ל ע"ב)`, where the library has no text of his on that page:

- a link the resolver already made to the Gemara, `Berakhot 30b`, **stays**: it takes the reader to the page he writes on;
- a **new** link is not made there, since the text does not show that the Gemara itself is cited.

The two differ on purpose. This was decided on 27.12.2026 in answer to #48, which proposed to drop the existing link too.
Changing it means changing `owned_address_ref`, this section and `test_an_owner_whose_text_is_not_here` together.

`הרמב"ם (שבת ח. ד.)` is Mishneh Torah, Hilkhot Shabbat 8:4 (`_pa_rambam_halakhah`): the bare name with a chapter
and a number is the code, whenever a tractate's name is also that of hilkhot and the code holds the place. It is the
commentary on the Mishnah where that is named beside it (`בפיה"מ`, `פירש הרמב"ם`), where the number is marked as a
mishnah (`מ"ד`), where the quotation is the commentary's, or where there are no such hilkhot (`אהלות`). A chapter
alone is the code's too. Right after `בפיה"מ`, `(שבת פ"ג)` is never the code, unless `הל'` is printed in the bracket.

Whose numbers they are, further:

- `(ירושלמי שבת ב ב, ובבלי שם ג א)`: a Gemara named inside the list goes on with the tractate and not with the work.
- `מיקרופדיה תלמודית` cites a mishnah by its page: `(משנה יומא ב א, שם ח ב)` is Yoma 2a and 8b, for a new link and for
  the resolver's Mishnah Yoma 2:1 (`mishnah_page_ref`). Where the page has no mishnah and there is such a chapter
  (`משנה כריתות ד ב`, 4 in 2,600; `_pa_mishnah_on_page`) it is the chapter. `פ"ב מ"א`, and a number that is no page of the Gemara (`תמיד ד ב`), are read as elsewhere.
- `(שערי תשובה ש"ב אות יז)` is R. Yonah's second gate; `סי' ש"ב` or `ש"ב ס"ק יז` is the commentary on siman 302.
- `(חו"מ סי' שס"ג סק"ג, הובא בסימן ב' אות ו')`: the last is a place in the citing book, and ends the list.
- `בפ"ח (מה' עבדים ה' י"ג)` is chapter 8, halakhah 13: a chapter printed right before the bracket is the bracket's.
- The Tosefta's `ב"ק`, `ב"מ` and `ב"ב` are those of Kelim only where Kelim is named as the tractate, not in `בהמה וכלים`.
- `סע"א` after a siman is se'if 1, not 71; `פ"י מ"ב [סי' ז']` is no Mishnah Berurah.

`ביצה (ד' ב')` is daf 4b or `דף ב'` (`daf_four_b_ref`, and `_pa_bavli_resolve` inside a bracket), also where Sefaria
read it as the whole daf 2. The quoted words decide; then `ריש`, which is the first page; then the way the writer prints
his other pages (`_daf_four_b_custom`): on the same line `ד' כ"ב ע"ב` or `(דף עב)` make it daf 2 and `(כ"ב ב')` or `סוכה מ"ג א' ד"ה` makes it
4b, and so does a book that prints bare sides throughout (`_DAF_BARE_SIDE_BOOKS`); then the words around it, where
those of one of the two pages clearly outweigh the other's (`_page_weights`). With none of these it is not linked.
`(דף ד' ב')` is 4b: there `ד'` cannot be the word `דף`.
The custom is evidence: over such links of the library, where the quotation decides, it was 4b 146 times
against 6 in books that print bare sides (101 against 3 with such a page on the line), and 15 against 34 in books
whose `ד'` is the word `דף`.

A page printed whole decides in every record of a Talmud page and of its commentaries (`whole_page_ref`): `ביומא נ"ג
א' שם` was Yoma 79a. The record opens at the first page it prints, in the tractate printed beside it or the one its
`שם` goes on with; without such evidence it is dropped. `caption_page_citation` looks for a `ד"ה` on the printed page
(`תוס' גיטין ב: ד"ה עד` was Tosafot on 17b), and leaves the page where several there open so.
A right daf that Sefaria opens at the side not printed moves there (`_printed_side_ref`). `(כ"ז א' ב')`, `(מז א וב)` print both
sides: the whole daf, where Sefaria opened side b. `(ב"מ ע"ה ב')` that Sefaria opens at the whole daf is side b, and so is
`(שם ז' ב')` after `(מנחות ז' א' ב')`. In `(כא. ב)` the stop parts the daf from its side, b, unless the words beside
it are on side a and not on b, as in `ראש השנה (טז. ב) למה תוקעין`.

`פ"ב דגיטין [י"ט, ע"א]` was Gittin 59b: a Gemara record whose words end in a page and a side opens at that page
(`printed_page_ref`). A bare `[ד' ס"ז, ע"א]` that Sefaria read as another number is dropped, since its tractate is
unknown too.

### The Tosefta (`tosefta_edition_ref`)

Sefaria resolves `תוספתא X פ"ב ה"ג` to Lieberman's edition, while writers number it by the
Vilna printing (about 78% of the citations whose quotation decides). The link goes to the
halakhah that holds the quotation. With none, the printed halakhah stands where only the Vilna
edition has one of that number or both have the same one there (97% of 699 citations whose
quotation decides), unless the words around it are another halakhah's; else the link is to the
Vilna chapter. A number that only Lieberman has is wrong about as often as right. To Lieberman
only when he is named.

### Invariants

- These links never enter the resolver's `שם` history. What a following `שם` goes on from is
  kept apart (`printed_ibid_citations`, below).
- No pattern takes exponential time on a bracket or a tag that never closes (`tests/test_regex_time.py`, the patterns at
  the top of the module). A line's cost grows with its length times its citations: the library's heaviest line, 323 citations, takes
  half a second. No rule raises on odd input, such as `בבראשית רבה (ח/ה)` (`tests/test_printed_*.py`).
- A new link and an existing one get one decision: an address whose work is printed right before
  its bracket (`named_before_readings`) replaces the resolver's reading of the same numbers in
  the work cited last (`בתהלים (ה ז)` after Job), or removes it where the rule abstains.
- A proof is stronger than a doubt. A rule that drops a link because nothing decides it, or because another work is named
  beside it, does not drop a link whose place the quotation proves: a run of two adjoining words that no other verse of
  Tanakh has, however common each of them is (`_quoted_nowhere_else`: `בפסוק ג' כתיב "על גפי"` is Proverbs 9:3), or one
  of three that no other daf of the tractate has (`quoted_on_daf_alone`). `other_work_ref`, `untitled_verse_ref`,
  `printed_scripture_ref`, the biblical `שם` and the daf after a chapter or a writer ask it. Measured on the
  933,451 links of `main` that their own words prove.
- A proof is of its target and of its citation. Words of 99b prove nothing of `(צט.)`: of an amud its own words count, of
  a whole daf both sides. The words are those up to the source printed on either side (`_own_words`), whether or not the
  model read it: a bracket that cites, an address without one (`ועוד בסוטה דף כב ע"ב`), a tractate, a chapter or a midrash
  named as a place (`ובהגוזל קמא`, `ובירושלמי`), a book of Tanakh with its numbers. What introduces the address itself
  (`כדאיתא בפ"א דע"ז [ו' ע"ב]`) is no other source, and an editor's `כדפי'[רשתי]` or `(להאי) [בהאי]` is no address. Nor
  is a name with an abbreviation after it a page (`ערלה בחו"ל`, `נזיר ע"מ שאהא`), or `פרק זה` a chapter. A quotation in
  marks that opens right after the address is all its own, with the places it names (`(סי' ח' ס"ק ח') – "ועיין סי' י"ג"`).
  Where a quotation alone chooses between tractates (`quoted_daf_candidate`), it must touch the address, with nothing
  between them but what brings a quotation (`_touching_runs`: `כדאיתא`, `דאמרינן`; the Talmud's own `בעא מיניה` or `בש"א` may open it), and words that the next citation's own
  page has as well prove nothing (`_pages_beside`). A quotation beside two
  citations of one page decides neither for an undecided one (`quoted_daf_candidate`), and one that stands before a writer's name
  does not make the page after it the Talmud's.
- A page is linked as printed. A quotation beside `(ברכות י"ג ע"ב)` that is on 13a does not move the link: it may belong to
  another source of the sentence. One that is further off in the chapter leaves no link (`paren_daf_misnumbered`).
- What a writer says at an address is no verse, whatever stands between his name and the bracket (`רש"י ז"ל פירש בחומש
  (שם יב)`): it is his text there, or nothing. A word that introduces Scripture after him turns to it (`רש"י שנאמר (שם יב)`). His
  caption is his as well, though its words are the verse's (`_pa_tanakh_captioned`: `רש"י כתב בד"ה בשנה ההיא (שם יב)`).
- One item that a rule refuses leaves the other items of its list as they are.
- A bracket reads the same through niqqud, direction marks and plain tags inside it (`_paren_daf_letters`).
- Words between two addresses belong to one of them: a quotation of the neighbour's place, in the same bracket or the
  next one, neither moves a printed number nor refutes it (`_printed_beside`).
- `בכתובות (פ"ה)` may be the Yerushalmi's or the Tosefta's chapter only where one of them is named right before it; a
  footnote's Yerushalmi is not.
- `tests/test_printed_rules.py` checks these rules, and the ones on `שם` below, on generated books:
  random addresses in the Talmuds, Mishnah, Tosefta, Tanakh and Shulchan Arukh, some with the tractate only in the words
  around them, with a resolver that finds nothing, fails, reads rightly, adds another number to the address or reads in the
  work it saw last. A link is the printed place; a full address is
  linked; brackets, quotes, tags, niqqud, neighbours, batch cuts and checkpoints change nothing;
  an incremental relink equals the full one. `LINKER_RULE_BOOKS` and `LINKER_RULE_SEED` search
  further than the 450 books of the ordinary run (a third of them where each book is linked many times).
- Every test starts with empty engine tables (`tests/engine_cache_isolation.py`).

## Wrong and missing links of the ordinary path (`tests/test_dashed_verse_and_cut_words.py`, `tests/test_other_work_addresses.py`)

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
- `without_misread_relative`: the NER types words such as `ז"ל`, `ע"פ`, `להדיא` as a relative place, and the resolver
  fails. They leave the citation; a word that is a place (`לעיל`, `בפרקין`, `התם`) keeps it as it was, and any other
  is a name (`במועד קטן (ד:)`). The reading needs a title, a number or a chapter's name (`להדיא במסכת דרך ארץ זוטא (פרק
  השלום)`), and an address outside the current book.
- In all records no anchor is empty, beyond the line, inside a tag or in the middle
  of a surrogate pair. Offsets that look beyond the visible text count the
  bodies of `line_note` (lines snapshot, schema 7). 90,651 spans cross an unclosed inline tag
  (`<b>`, `<small>`); the tag pair closes outside the anchor, which is harmless.

### List marks (`bare_letter_misread`, `listed_number_ref`)
- `(ברכות כא) (ב) השיב`: the second item of a list, not side b.
- `(שמות יז י ויג)`: the resolver gave verse 10 again to `ויג`, which is verse 13, whether the model tagged it as a
  number or as a `שם`. Where the chapter has no such verse, the second record is dropped.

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
  In a book that goes over one chapter (`נאמר בענין היובל בפסוק י`) it also stands when the citation before it, up to eight
  lines back, is of that chapter and no words that may be a verse's stand beside it, or when it is said to be of the
  passage (`קודם לכן [פסוק יא]`), and always in a list (`משלי י פסוק טו, ופסוק כ`).
- `printed_scripture_ref`: `ש"א פי"ז` of a book of gates is no Samuel, `וברבה שמות פ"מ` is Shemot Rabbah, `ירמיה י"ז
  פ"ה` is 17:5, and `(תהלים פ' ב')` is 80:2 or psalm 2 by the words quoted, or psalm 2 where the line prints another book's chapter
  with the same `פ'` (`בס' שמואל פ' א', בכתובים בס' תלים פ' א'`) and no more than a word of either psalm is beside it.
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
  acts when the resolved tractate is named within 200 letters, or when a chapter of it that has the page
  is named right before it (`בפרק הדר עם הנכרי [ס"ט ע"ב]`). `התוס' צ"ב` (needs
  explaining), `תוס' י"ט` (Yom Tov), `רש"י מ"ד`, `מ"ט` are no pages, in any book.
  `(דף מב עמוד א)` is such a page too, here and in `prose_tractate_ref`; `בעמוד ב` alone is not.
  A third tractate named beside the page counts only when it has a Gemara
  (`בענין כלים [כ"ז ע"א]`).
  `כדתנן התם [ע"ז ע"א]` goes on with the tractate the line cited last (`_THERE_LEAD_RE`).
- The tractate names these rules read leave out two-letter abbreviations: `לעי' [ח' ע"א]`
  is "see above", not Eruvin (`סנ'` alone has no other meaning and stays).
- Before a daf that these rules leave undecided is dropped, `quote_sibling_ref` may still
  prove another tractate by the quotation (`מפרק כל הבשר (ק"ו ע"א) דאמרינן ...` is Chullin,
  read first in the tractate cited before). A tractate these rules did choose is not replaced
  by it again.
- `cut_commentator_misread`: `מגיד משנה שבת יב ב`, `הכסף משנה (פ"ג)`, tagged from `משנה` or from the address on, is that commentary on
  Mishneh Torah, not the Mishnah (53 of the 54 such records).
- `ibid_side_misread`: `[שם ע"ב]` read as daf, chapter or siman 72 (50 records).

- An address that closes an extract, `<quotation>... (שם ז א)`, cites the page the extract begins on, though its last words
  are on the next one: three words of its opening that no other daf of the tractate has prove the page, as the words beside
  an address do (`_extract_opens_on`). Not where the line prints another source, or names one before the bracket.
  `(שם צד א וב)` is the whole daf.
- `[בשבת] (מ"א, ב)`: an editor who puts the tractate in brackets names the source, not the day; `[בפרק מי שהיה נשוי] (דף צב.)` is read
  into the text, for the name of a chapter is no address of its own.
- `page_four_misread` asks first which of the two pages is in the chapter named beside it (`ובפרק הדר (עירובין ד' ע"ב)`).
- A siman with a se'if (`בסי' שי"ח סעיף י"ג`) after a responsum is the Shulchan Arukh's. `הכסף משנה ... (מכות דף י"ב)` is the
  Gemara: the code has no pages.
- `ברש"י בסוף הדף ... וע' זבחים (קט"ז:)`: after "see" the page is not the writer's. `הנמשל לגור אריה (בראשית מט, ט)`,
  `נקראת התורה תמימה (תהלים יט, ח)`, `נקרא בית הבחירה (סנהדרין כ:)`, `בברכת אשר (דברים לג, כה)` are what the cited text says, not the
  books of that name (`_pa_says_the_verse`); `וכתב התורה תמימה (...)` is the book.
- One word may be a writer's name or something else (`_pa_other_sense`): `אינו מוזהר על התוספת` is what is added to the fast, `דאמר רשב"א`
  a Tanna, `בעא מר"ח` an Amora, `כמה מפרשי`, `בר"ח קורין`. Where he says that *there* the Gemara says something, the page is the
  Gemara's: `והקשו בתוס' דבפרק המקבל [ב"מ קיג ב'] אמרינן`.
- An address that these rules would drop stands where its line quotes it: four adjoining words, within 700 letters, that no other verse
  of Tanakh, or no other daf of the tractate, has (`_line_quotes`). The same proves the chapter of an untitled or undecided
  `בתוספתא (רפ"ב)` (`quoted_tosefta_candidate`). It never chooses another address.
- `[ע"ז ע"ב]`, read as page 72 of Avodah Zarah, is page 77 of the tractate the book is on, or unknown (`own_tractate_page`).
- `(ע"פ ב"ק קי"ב ב' ותד"ה מקיימין)` is the page and the heading in Tosafot (`_with_commentary_dh_retry`).

### Marked portions (`marked_portion_ref`)
- Sefaria knows only `פרשת X`; `פ' X`, `פר' X`, `סדר X` always failed, and the NER
  cuts `אחרי | מות`. About half are sections of another work (Sifrei, Zohar,
  sermons), so the portion is linked only beside three words of its own.
- `כי תצא אש` and `אחרי מות משה` are other verses, not portions.

### "שם" after a printed address (`printed_ibid_citations`, `tests/test_printed_ibid.py`)
- The line's citations are read once more in printed order, after every pass: each complete
  address, whoever read it, is the *place* the next `שם` goes on from. The place, with what
  is known against it, is kept in `IbidContext.printed_place` (state schema 10), so batch cuts
  and checkpoints change nothing. The resolver's own history is not touched.
- After an address the resolver never saw, an existing `שם` link is read again from that
  address as if the bracket had no link: the same reading and the same proofs, so it is
  confirmed, corrected or dropped (`(שמואל א כח, יא) ... (שם י"ט)` was Psalms 19). Every link
  of the bracket is read, each from the place the one before it left. After an address the
  resolver did see, its `שם` links move only where the words quoted prove another reading.
- `(שם פרק נד)` after `(תהלים מג)`, printed without `פרק`, closes an extract and names the book the extract is from:
  it is linked only with a proof (43 such links in `אספקלריה` went to that verse's book). `(שם פ' טז)` after
  `(איוב מא טו)` is a verse.
- `(שם מו:יא)` and `(שם משנה ה')` are no pages, `(שם דף כה)` is nothing in Scripture or the Mishnah, and `(שם סעיף ד')`
  nothing in either or in the Talmud (`_pi_printed_otherwise`).
- A `שם` for which Sefaria offers several of its last three citations goes on from the last one cited, `בפ"ד מהל' מלכים ...
  בפ"א מהל' אישות ... הרמב"ם שם`, or from the named writer's text on it (`last_cited_ibid_ref`). Not where another address is
  printed since, where it opens the line (`ועוד שם` too), or where a number follows it after a writer's page. The words
  beside the `שם` are asked first. The side printed with the page (`(גיטין דף פח: ושם)`, `[שם פ"ג.]`) is the link's side, though
  the reading has lost it. A page is another tractate's where the words around it are clearly that page's (`(שבועות יד.) ...
  (סנהדרין ב.) ... ובגמ' (שם טז.) אי כל אלו מעכבין`), and `[שם ד' ע"א]` may be daf 4. On a verse (`last_cited_verse`) its words must prove it, for `(דברים טז, טז) ... (שם) תחוג לה'` is
  16:15: those after a `שנאמר (שם)`, or else the last five before it too, and not the quotation of the address before. After
  several verses, `(יהושע י, יב-יג)`, it is all of them. Without such words only an address of chapter and verse stands, `(שם יב, ח)`, `(שם שם, יא)`, and not after `אמרו` or
  `ארז"ל`. Where the words are at that same address in another book it may go on from, it is that book: `(ויקרא כז, לב) ...
  ונתן לכהן הזרוע (שם יח, ג)` is Deuteronomy.
- A `שם` with a number in a note goes on from the note before it (`_PrintedWalk.after_note`), and so does one in the text
  when the text has cited nothing, or that very leaf; not where the words beside it are of the place before the note. After an address without a place the leaf cited in the line, or the
  next one, stays (`_pi_next_page`). `בגמרא סוטה שם` after `תוספות בסוטה (דף כ"ו ע"א)` is the Gemara.
- `(שם מז ב)` that its words prove to be of an older tractate than the last one leaves the next `שם` in doubt between the two.
- `הריטב"א שם` is on the page cited last in the line. Where the resolver, which has no Ritva there, went back to an
  older tractate, the link is dropped, unless the line cites that writer, or another one, on that page:
  `הרשב"א במגילה ב: הקשה ... הא איתא בסנהדרין כא: ... וראה בריטב"א שם`. After `רש"י (קידושין כ:)` a `והריטב"א (שם)` that Sefaria
  offers several pages for is on the page they both explain. Under the heading of another work the link is that work's, as elsewhere.
- After `(שם צט א וב)` a `שם` is the whole daf.
- `רמב"ם פכ"ד מה' שבת הי"ג` in one note and `שם פכ"א הי"ב` in the next are of the same halakhot. `(פירש רש"י והדרך, כמו וחדדך)`
  explains a word and is no address between two citations; `(גליון)` is a note in the margin.
- The first three words of an extract that `(שם שם יא)` closes, where Tanakh has them once and in a verse of that number, name the
  verse: that chapter in another book, or another chapter where the chapter is a `שם` too (`_pi_extract_verse`).
- A bracket that opens with `שם` and has no link is read by the printed-address families as if
  the place stood in the same bracket: `(שם ו ע"ב)`, `(שם שם ב)`, `(שם פסוק ג)`, `(שם פ"ב מ"ג)`,
  `[שם]`. `(שם ה)` after a verse is a chapter or a verse: the one that exists, or that the
  quoted words are in. After a chapter alone (`(דברים א)`) it is a chapter, as it is some 6,000 times to 50 where the
  quotation tells, unless the quotation is that verse's. A bare `(שם)` after a verse is that verse, or the verse of its chapter
  quoted there; with no quotation it is left alone. Where the words around `(שם כא)` are of both the chapter and the verse, those
  after it decide, for those before may still be of the address before: `(דברים לא, כא) וענתה השירה ... (שם כא) וענו ואמרו`. They also
  prove a `(שם)` past words that only look like a page (`מחלה לב.`; `_pi_said_after`).
- What needs a proof (the quoted words, or a chapter of that tractate named before the
  bracket): a writer or another work named on the way, a place that is a commentator's, a
  bracket of several books, `דכתיב (שם)` after a page and `אמרו חז"ל (שם)` after a verse, a
  bracket closing an extract that quotes a verse of its own, `[שם]` opening a gloss, and
  an address after a citation that was not placed. `(שם)` alone there is that citation: it gets no link, and the
  resolver's own link on it, which goes back over that citation, stays only with a proof (`_PrintedPlace.unplaced`). A
  `שם` that a rule dropped is such a citation too. After a heading no new `שם` link goes back to what stands before it; the
  resolver's own are left as they are. A footnote has a
  chain of its own, and the text goes on after it from where it stood before it. An address in running words
  (`עיין סוטה דף ט ע"א`, `עיין סוטה ט.`) that was not linked puts the place in doubt, and a `(שם)` alone after it, on that line or
  the next, never goes back over it.
- An address that names its work but gives no place (`(סוטה פ"ב)`, which may be the Gemara's
  chapter or the Mishnah's; `בתהלים (פרק ה)`) hides the older one: until the next place, a `שם` is
  linked only in one of those works, or with a proof (`_PrintedPlace.beyond`); a `(שם)` alone is that unplaced address,
  and needs the proof in any work.
- `(במדבר ה, ג) ... (מכות יג.) ... (שם ב)` is the verse cited before the page only where its own words, three or more, stand
  beside the bracket. So too the page of the tractate discussed, past another one cited on the way (`(שבועות מז.) ... (ב"מ צז:)
  ... (שם מח.)`), when the words quoted are not on the page of the last one; `(שם ע"ב)` is always the other side of the last page.
  `(שם שם ב)` never goes back over the chapter cited last: the Gemara that expounds a verse holds its words too.
- `(סוטה ז.) ... וכתב רש"י (שם ח.)`: a writer named right before the bracket is no other place on the way. The link is to his own text
  there, or there is none. None too where the line prints the same page with another tractate before it.
- `(שם; רמ"א יו"ד רמב, טז)`, `(שם ט., סוטה ח.)`: each item between semicolons is read as if it stood in a bracket of its own,
  for a new link and for the resolver's; after a comma, only a `שם` with an address of its own (`(שם, סוטה ח.)` is there, in Sotah).
- `(שם לג ע"ב)` that the resolver took from an older book, because it failed on the address before it or never saw it, and that
  was refused for that, is read by what is printed, as if it had no link (`_NUMBERED_SHAM_RE`).
- `וה"ה (שם)`, `והכס"מ (שם)` after a citation that was not placed: who wrote on the Rambam proves the resolver's link to the
  Rambam (`_pi_on_the_code`).
- A `שם` after a Shulchan Arukh siman is left to the resolver: about 260 such brackets in the
  library have no link, and most cite another commentary's note.
  After a footnote that cites another part of the code the resolver may go on from the note; the library has
  no such line.
- A line with no bracket and no citation that names another work puts the place in doubt for
  the lines after it (`names_another_work`).
- `... דבר.(שם)`, printed right onto the stop that ends a passage, is the source that closed the passage before
  (`closing_source_site`, `IbidContext.closing_source`): the five books of Torah Temimah print every source so, and none of
  the addresses cited inside the passage or in its notes is the source. `(שם שם)`, `(שם שם ב')` and `(שם ל"ב ב')` are read from
  it too. After a source without a link (`(מ"ר)`) there is none, and before the first source the other rules stand. `דבר. (שם)`,
  after a space, is not read so.
- `(במדבר יח, יט) ... כבבכורות כ"ו ב' ... (שם שם לב)`, `(שם לה לד)`: a chapter and a verse are no page of the Gemara, so a page
  named on the way does not end the resolver's link to that very verse, or to a commentary on it (`_pi_prints_verse`). It ends
  where another book of Scripture, which the resolver never saw, was cited after its own. `(שם יט א)` may be a page, and is left out.
- `line_baseline.moves_ibid_context` flags every line with a bracket, and every line that names
  another work (the same `names_another_work`): such a line may move the place, or put it in
  doubt, even where the NER found nothing. So does a line with a page printed onto its `ד`
  (`בסוטה דל"ג ע"ב`), which `fused_daf_citations` reads without a bracket.

### A page in running words without "דף" (`_running_daf_matches`, `tests/test_running_daf.py`)
- `בכתובות ע"ט שאני בהמה`, `דביצה ט"ו ע"א סנדל המסומר` (otzaria#8136): the number may be a chapter or an abbreviation, so the
  page is linked only when words quoted beside it are on it, or when a printed amud says that it is one: `פסחים ל"ז ע"ב`,
  and `חולין ק"ט ב'` past the 24 chapters that a tractate may have. `זבחים פ"א ב'` (chapter 1, mishnah 2), `בגיטין לא ע"א`
  (a single witness), `סוטה ד"ה ע"א` (a dibbur) still need the words, and `גיטין ע' ע"ב אות שס"ד` is a place in the book named
  before it. A ד joined to a number that it cannot be part of is "דף": `קידושין ד"נ ע"ב`, `חגיגה די"ט ע"א`. A number that counts what follows is no page (`סוכה ד' אמות`,
  `סוכה ז' טפחים`): those words are on the page of that number too. In `גבי ע"ז בע"ז דף י"ט` the first pair is no address.

### "(שם)" alone, far from its address (`recalled_past_headings`, `tests/test_printed_ibid.py`)
- The resolver's history has no end, so `(שם)` alone may recall a verse cited chapters before. Two headings or more after the
  last link that stands (`IbidContext.linked_line`), a link to one verse needs two adjoining words
  of it within 300 characters. In `אחרית דבר`, where `(שם)` is a manuscript, such links to Job 29:16 went on for 120 headings
  (LinkerToOtzaria#47). In `אספקלריה` each commentator has a heading and a `(שם)` of his own, that goes on from the one before it:
  those stay, and none goes on from a dropped one. A chapter or a whole work, `(שם)` after `ליקוטי מוהר"ן`, has no words to look for and stays.

### "לעיל", "לקמן" before a page (`relative_page_citations`, `tests/test_printed_ibid.py`)
- `התוס' לקמן (דף ל"ח ע"א)` in a book on one tractate, at a line whose own page is known, when
  the page is on the side the word names. A writer right before the word owns the page. A
  writer, a book or another tractate named earlier in the sentence needs the quotation, but `הקשה המהרי"ט בהא דקאמר לקמן`,
  `פריך הגמ' לקמן`, `ס"ד דהמקשן לקמן` say themselves that it is the Gemara's page, whoever asks from it (`_gemara_says`).
  So does the Talmud's own voice right before the word or right after the bracket (otzaria#6778): `כדאמרינן לעיל (דף נג:)`,
  `דתנן לקמן (דף קכו:)`, `במתני' לקמן (מ.)`, `לקמן (דף סד:) יליף`; not `הרשב"א דאמר לקמן`, nor with another tractate named.
  `בפירקין דלעיל (...)` keeps its own rules, `כמ"ש לקמן (...)` is the writer's own note, and a
  book named `X על מסכת Y` stays unplaced (`talmud_positions`).

## Not fixed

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
  `ח"א כלל N` of `בית האוצר`; `בנדה ג' שם` read as the Mishnah; sections of the Mekhilta or the
  Sifra read as portions (`אספקלריה`, about 60); bold folio headings
  (`<b>סא.</b>`, about 25); and addresses misprinted in the book itself.
