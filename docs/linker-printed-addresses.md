# Addresses read from the printed text

The NER finds most citations, but often glues the word before a bracket to them (`בפסוק
(בראשית א, ב)`, `אמרו חז"ל (שבת לא ע"א)`), and Sefaria's resolver then fails on the whole
entity. In a sample of 1,222 missed citations 71% failed this way; 6% were not tagged at all.
Such an address needs no model: it is read again from the text, after every NER citation of
the line, where no link stands yet.

## The shared pass (`printed_address_citations`)

A bracket is linked only when its **whole** content is a list of complete addresses. One word
that no family understands leaves the bracket unlinked. Each family is a generator over the
normalized text (`_pa_view`: no tags or niqqud, one spelling of quotes and dashes, offsets
kept); two families that read the same words as different places cancel each other. The target
must exist and have text.

| Family | Reads | Decides by |
|---|---|---|
| `_pa_bavli` | tractate + page, ranges, second pages, lists | a chapter named beside it must hold the page; `X, א\|ב` is a page unless the quotation says otherwise |
| `_pa_mishnah` | Mishnah, Yerushalmi, Tosefta | `פ"X ה"Y` is never the Mishnah; a Tosefta halakhah only when quoted |
| `_pa_tanakh` | book, chapter, verses, lists | words quoted beside it from another verse block it |
| `_pa_halacha` | Mishneh Torah, Tur, Shulchan Arukh and their commentaries, some codes and responsa | the writer or the section must be printed; `(או"ח סי' X)` alone is not linked |
| `_pa_rabbah`, `_pa_midrash`, `_pa_zohar` | Midrash Rabbah, other midrashim, Zohar by volume and page | sections whose count differs between printings only when quoted |

Passes of the same kind for a name printed before its bracket: `paren_daf_citations`
(`בפרק הזהב [נ"א ע"א]`, `בסוף דם החטאת [דף צ"ז ע"ב]`), `writer_daf_citations`
(`בתוס' ב"ב (דף מט ע"ב)`), `mishnah_named_citations`, `tanakh_name_before_citations`,
`zohar_name_citations`.

## Whose address it is (`_pa_owner`, `_pa_owned_ref`)

`מאירי (ביצה דף ו.)` is the Meiri, not the Gemara. The writer or the work named in the clause
before the bracket, or right after it, owns the address. Then the link goes to that writer's own text on
exactly this address, when the library has it, and otherwise there is **no** link. The names
come from one table (`_WORKS_*`, `_PA_WRITERS`), which also holds the works that our library
has and Sefaria does not (`חשוקי חמד`, `קרן אורה`). A name that is also an ordinary phrase
owns only the address right after it.

## The Tosefta (`tosefta_edition_ref`)

Sefaria resolves `תוספתא X פ"ב ה"ג` to Lieberman's edition, while writers number it by the
Vilna printing (about 78% of the citations whose quotation decides). The link goes to the
halakhah that holds the quotation, else to the Vilna chapter; to Lieberman only when he is named.

## Invariants

- These links never enter the resolver's `שם` history. What a following `שם` goes on from is
  kept apart (`printed_ibid_citations`, see `linker-issues-v44.md`).
- Linear work per line; no rule raises on odd input (`tests/test_printed_*.py`).
- Every test starts with empty engine tables (`tests/engine_cache_isolation.py`).
