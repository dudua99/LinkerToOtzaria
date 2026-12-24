"""Which edition, unit and tractate a citation that Sefaria resolved to the Tosefta is shown as."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_recovery_evidence import NS, citation, lb

ADMISSION = "הודאת בעל דין כמאה עדים אימתי בזמן שטענו והודה"
WORKER = "אין הפועל רשאי לעשות מלאכתו בלילה ולהשכיר את עצמו ביום"
CORDS = "המיסך שלשה חוטין כתחילה הרי זה חייב"
GARDENS = "פתחי גנות שיש להן בית שער מבפנים פותחין ונועלין בהן מבפנים"
MEGILLAH = "הכל חייבין בקריאת מגילה כהנים לוים וישראלים גרים ועבדים משוחררין"
TEXTS = {
    "Tosefta Bava Metzia 1:5": "מצא שטרי חוב אם יש בהן אחריות נכסים לא יחזיר",
    "Tosefta Bava Metzia 1:6": ADMISSION,
    "Tosefta Bava Metzia 1:7": "וסמפון שיש עליו עדים מתקיים בחותמיו",
    "Tosefta Bava Metzia (Lieberman) 1:6": "מצא שטרי חוב אם יש בהן אחריות נכסים לא יחזיר",
    "Tosefta Bava Metzia (Lieberman) 1:7": "שחרור בזמן שהרב מודה יחזיר לעבד",
    "Tosefta Bava Metzia (Lieberman) 1:10": ADMISSION,
    "Tosefta Bava Metzia 8:2": WORKER,
    "Tosefta Bava Metzia (Lieberman) 8:2": WORKER,
    "Tosefta Shabbat 8:2": "האומר מרפא הרי זה מדרכי האמורי",
    "Tosefta Shabbat (Lieberman) 8:2": CORDS,
    "Tosefta Eruvin 7:1": GARDENS,
    "Tosefta Eruvin (Lieberman) 7:1": "אין מערבין במים ובמלח",
    "Tosefta Menachot 7:1": "כל המנחות באות מצה חוץ מחמץ שבתודה",
    "Tosefta Ta'anit 2:6": "הנשבע להתענות בערב שבת מתענה ומשלים",
    "Tosefta Taanit (Lieberman) 2:7": "הנשבע להתענות בערב שבת מתענה ומשלים",
    "Tosefta Megillah 2:7": "בני הכנסת לא יקחו את הרחבה",
    "Tosefta Megillah (Lieberman) 2:7": MEGILLAH,
}
LIEBERMAN = {"Taanit", "Bava Metzia", "Shabbat", "Eruvin", "Megillah"}


class Ref:
    def __init__(self, name):
        title, address = name.rsplit(" ", 1)
        tractate = title.removeprefix("Tosefta ").removesuffix(" (Lieberman)")
        if not title.startswith("Tosefta ") or title.endswith("(Lieberman)") and tractate not in LIEBERMAN:
            raise ValueError(name)
        first, _, last = address.partition("-")
        if title == "Tosefta Taanit":  # Sefaria's two spellings
            title = "Tosefta Ta'anit"
        self.name = name = f"{title} {address}"
        self.index = NS(title=title, categories=["Tosefta"], dependence=None, base_text_titles=[])
        self.sections = [int(n) for n in first.split(":")]
        self.toSections = self.sections[:-1] + [int(last)] if last else self.sections
        # The Vilna chapters are the shorter ones.
        if self.sections[0] > 12 or self.sections[1:] and self.toSections[1] > (40 if "Lieb" in title else 14):
            raise ValueError(name)

    def normal(self):
        return self.name

    def is_empty(self):
        return False

    def is_range(self):
        return self.sections != self.toSections

    def contains(self, other):
        return other.name == self.name or other.name.startswith(self.name + ":")

    def all_segment_refs(self):
        return [self]

    def starting_ref(self):
        return self

    ending_ref = starting_ref


def segments(ref):
    """The unit's words; of a chapter, those of all its units."""
    return [(name, lb.hebrew_quote_words(text)) for name, text in TEXTS.items()
            if name == ref.name or name.startswith(ref.name + ":")]


def target(ref):
    held = segments(ref)
    return lb._QuoteTarget(held) if held else None


BM = "Tosefta Bava Metzia"
BM_L = "Tosefta Bava Metzia (Lieberman)"
SHABBAT_L = "Tosefta Shabbat (Lieberman)"


class ToseftaEditionTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, "_qe_target", side_effect=target).start()
        mock.patch.object(lb, "quote_target_segments", side_effect=segments).start()
        mock.patch.object(lb, "_tanakh_quote_occurrences", side_effect=lambda quote: ()).start()

    def shown(self, text, ref, title="", memory=None):
        """What the citation between the ⟦ and ⟧ of ``text`` is shown as ("same", None for no link)."""
        start, end = text.index("⟦"), text.index("⟧") - 1
        found = lb.tosefta_edition_ref(Ref(ref), text.replace("⟦", "").replace("⟧", ""), start, end, Ref,
                                       source_title=title, shown=memory)
        return "same" if found is None else found.normal() if found else None

    def check(self, cases, title=""):
        for text, ref, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.shown(text, ref, title), expected)

    def test_the_line_quotes_the_chapter_or_is_an_extract_on_it(self):
        """"ובתוספתא (רפ"ב) תני עלה דהא מתני' ...": the quotation does not touch the address."""
        chapter = {f"{BM} 8": f"{TEXTS[f'{BM} 8:2']} וכן אמרו"}
        mock.patch.object(lb, "_tosefta_words", lambda normal: tuple(chapter.get(normal, "").split())).start()
        book = 'קובץ שיטות קמאי על תמורה'
        for text, expected in (
            ('דבר. ⟦ובתוספתא (רפ"ח)⟧ תני עלה דהא (מדתני) [מתני\'] דבר. אין הפועל רשאי לעשות מלאכתו בלילה', "same"),
            ('דבר. ⟦ובתוספתא (רפ"ח)⟧ תני עלה דהא (מדתני) [מתני\'] דבר. אין הפועל רשאי הכא', None),
            ('[בבא מציעא ס"ו ע"ב] פיסקא. ונראה מן ⟦התוספתא [ספ"ח]⟧ שצריך', "same"),
            ('[בבא מציעא ס"ו ע"ב] פיסקא. ובשבת כן. ונראה מן ⟦התוספתא [ספ"ח]⟧ שצריך', None),
            ('פיסקא. ונראה מן ⟦התוספתא [ספ"ח]⟧ שצריך', None),
        ):
            with self.subTest(text=text):
                shown = self.shown(text, f"{BM} 8", book)
                self.assertEqual("same" if shown == f"{BM} 8" else shown, expected)

    def test_the_quotation_chooses_the_halakhah_and_the_edition(self):
        self.check((
            ('⟦בתוספתא דב"מ (פ"א ה"ו)⟧ ' + ADMISSION, f"{BM_L} 1:6", f"{BM} 1:6"),
            ('⟦בתוספתא דב"מ (פ"א ה"י)⟧ ' + ADMISSION, f"{BM_L} 1:10", f"{BM_L} 1:10"),
            # Printed as neither edition has it: the halakhah of the chapter that holds the words.
            ('⟦תוספתא (ב"מ פ"א ה"ז)⟧ ' + ADMISSION, f"{BM_L} 1:7", f"{BM} 1:6"),
            (ADMISSION + ' ⟦(תוספתא ב"מ פ"א ה"ו)⟧.', f"{BM_L} 1:6", f"{BM} 1:6"),
            # A citation of the Vilna text itself.
            ('⟦תוספתא ב"מ פ"א ה"ז⟧ ' + ADMISSION, f"{BM} 1:7", f"{BM} 1:6"),
        ))

    def test_the_quotation_of_another_address_of_the_bracket(self):
        self.check((
            ('(⟦תוספתא ב"מ פ"א ה"ח⟧, תוספתא ב"מ פ"א ה"ו) ' + ADMISSION, f"{BM} 1:8", f"{BM} 1"),
            ('(תוספתא ב"מ פ"א ה"ח, ⟦תוספתא ב"מ פ"א ה"ו⟧) ' + ADMISSION, f"{BM} 1:6", f"{BM} 1:6"),
        ))

    def test_taanit_is_spelled_in_two_ways(self):
        fast, vilna, his = "הנשבע להתענות בערב שבת מתענה", "Tosefta Ta'anit", "Tosefta Taanit (Lieberman)"
        self.check((
            ('⟦תוספתא תענית פ"ב ה"ו⟧ ' + fast, f"{his} 2:6", f"{vilna} 2:6"),
            ('⟦תוספתא תענית פ"ב ה"ז⟧ ' + fast, f"{his} 2:7", f"{his} 2:7"),
            ('⟦תוספתא תענית פ"ב ה"ז⟧ ' + fast, f"{vilna} 2:7", f"{his} 2:7"),
            ('⟦תוספתא תענית פ"ב ה"ז⟧', f"{his} 2:7", f"{vilna} 2"),
            ('⟦ובתוספתא פ"ב⟧ דתענית', "Tosefta Menachot 2", f"{vilna} 2"),
        ))

    def test_without_a_proof_it_is_the_vilna_chapter(self):
        self.check((
            ('⟦בתוספתא דב"מ (פ"א ה"ו)⟧', f"{BM_L} 1:6", f"{BM} 1"),
            ('⟦בתוספתא דב"מ (פ"א ה"ו)⟧ ועיין מה שכתבתי שם בארוכה', f"{BM_L} 1:6", f"{BM} 1"),
            ('⟦בתוספתא דב"מ (פ"א ה"כ)⟧ וכן כתב הרמב"ם', f"{BM_L} 1:20", f"{BM} 1"),
            ('⟦תוספתא ב"מ פ"א ה"ז⟧ ועיין שם', f"{BM} 1:7", f"{BM} 1"),
            ('⟦בתוספתא דב"מ פ"א⟧ ' + ADMISSION, f"{BM} 1", "same"),
        ))

    def test_an_address_on_which_the_editions_do_not_differ(self):
        """Its printed halakhah is in no doubt: only the Vilna edition has one of that number, or both have the same one."""
        menachot = "Tosefta Menachot"
        self.check((
            ('⟦תוספתא מנחות פ"ז ה"א⟧ ועיין שם', f"{menachot} 7:1", f"{menachot} 7:1"),  # Lieberman did not reach it
            ('⟦תוספתא מנחות פ"ז ה"א-ה"ב⟧ ועיין שם', f"{menachot} 7:1-2", f"{menachot} 7:1-2"),
            ('⟦תוספתא מנחות פ"ז⟧ ועיין שם', f"{menachot} 7", "same"),
            ('⟦תוספתא ב"מ פ"ח ה"ב⟧ ועיין שם', f"{BM_L} 8:2", f"{BM} 8:2"),  # the same words in both
            ('⟦תוספתא ב"מ פ"ח ה"ב⟧ ועיין שם', f"{BM} 8:2", f"{BM} 8:2"),
            ('⟦תוספתא שבת פ"ח ה"ב⟧ ועיין שם', f"{SHABBAT_L} 8:2", "Tosefta Shabbat 8"),  # two halakhot
            ('⟦תוספתא ב"מ פ"א ה"כ⟧ ועיין שם', f"{BM_L} 1:20", f"{BM} 1"),  # his alone: as often as not a misprint
        ))
        with mock.patch.dict(TEXTS, {f"{menachot} 7:4": "באין על ביתו חזר בו טעון חליצה ואם לאו טעון נתיצה והאבנים והעצים והעפר מוציאין לבית הטמא מחוץ לעיר"}):
            self.check((
                # The words of another halakhah of the chapter, not at the address: the number is in doubt.
                ('⟦תוספתא מנחות פ"ז ה"א⟧ וכן כתבו כולם. באין על ביתו חזר בו טעון חליצה ואם לאו טעון נתיצה והאבנים והעצים והעפר מוציאין לבית הטמא מחוץ לעיר',
                 f"{menachot} 7:1", f"{menachot} 7"),
                ('⟦תוספתא מנחות פ"ז ה"ד⟧ וכן כתבו כולם. באין על ביתו חזר בו טעון חליצה ואם לאו טעון נתיצה והאבנים והעצים והעפר מוציאין לבית הטמא מחוץ לעיר',
                 f"{menachot} 7:4", f"{menachot} 7:4"),
            ))

    def test_the_words_may_stand_in_any_dress(self):
        quote = ADMISSION.split()
        for text in (
            '⟦בתוספתא דב״מ (פ״א ה״ו)⟧ ' + ADMISSION + '.',
            "⟦בתוספתא דב''מ (פ''א ה''ו)⟧  " + '  '.join(quote),
            '⟦בתוספתא דב"מ [פ"א ה"ו]⟧ <b>' + ' '.join(quote[:3]) + '</b> <small>' + ' '.join(quote[3:]) + '</small>',
            '⟦בתוספתא דב"מ (פ"א ה"ו)⟧: "' + ADMISSION + '"',
            '⟦בתוספתא דב"מ (פ"א ה"ו)⟧ &nbsp;' + ADMISSION,
        ):
            with self.subTest(text=text):
                self.assertEqual(self.shown(text, f"{BM_L} 1:6"), f"{BM} 1:6")
        # Each second word another one: no quotation of this halakhah.
        broken = ' '.join(word if i % 2 else 'שולחן' for i, word in enumerate(quote))
        self.assertEqual(self.shown('⟦בתוספתא דב"מ (פ"א ה"ו)⟧ ' + broken, f"{BM_L} 1:6"), f"{BM} 1")

    def test_lieberman_stays_where_he_is_cited(self):
        self.check((
            ('⟦תוספתא ב"מ (ליברמן) א ו⟧ ' + ADMISSION, f"{BM_L} 1:6", "same"),
            ('⟦תוספתא ב"מ פ"א ה"ו⟧ (מהד\' ליברמן)', f"{BM_L} 1:6", "same"),
            ('⟦תוספתא ב"מ פ"א ה"ו⟧, הוצאת ליברמן', f"{BM_L} 1:6", "same"),
            # He is named for something else.
            ('⟦תוספתא ב"מ פ"א ה"ו⟧ ועיין מה שהאריך בזה הגר"ש ליברמן', f"{BM_L} 1:6", f"{BM} 1"),
        ))
        self.assertEqual(self.shown('⟦תוספתא ב"מ א ו⟧', f"{BM_L} 1:6", 'מיקרופדיה תלמודית'), "same")
        memory = {}
        self.assertEqual(self.shown('⟦תוספתא ב"מ (ליברמן) א ו⟧', f"{BM_L} 1:6", memory=memory), "same")
        self.assertEqual(self.shown('⟦תוספתא שם כה⟧', f"{BM_L} 1:25", memory=memory), "same")
        self.assertEqual(self.shown('⟦תוספתא ב"מ פ"א ה"ו⟧', f"{BM_L} 1:6", memory=memory), f"{BM} 1")
        self.assertEqual(self.shown('⟦תוספתא שם ה"ז⟧', f"{BM_L} 1:7", memory=memory), f"{BM} 1")

    def test_ibid_repeats_the_halakhah_that_was_proved(self):
        memory = {}
        self.assertEqual(self.shown('⟦תוספתא ב"מ פ"א ה"ז⟧ ' + ADMISSION, f"{BM_L} 1:7", memory=memory), f"{BM} 1:6")
        self.assertEqual(self.shown('⟦(שם)⟧', f"{BM_L} 1:7", memory=memory), f"{BM} 1:6")
        self.assertEqual(self.shown('⟦(שם ה"ה)⟧', f"{BM_L} 1:5", memory=memory), f"{BM} 1")

    def test_the_tractate_printed_after_the_chapter(self):
        self.check((
            ('⟦ובתוספתא פ"ז⟧ דעירובין', "Tosefta Menachot 7", "Tosefta Eruvin 7"),
            ('⟦ובתוספתא (פ"ז⟧) דמסכת עירובין', "Tosefta Menachot 7", "Tosefta Eruvin 7"),
            ('⟦ובתוספתא פ"ז ה"א⟧ דעירובין ' + GARDENS, "Tosefta Menachot 7:1", "Tosefta Eruvin 7:1"),
            ('⟦ובתוספתא פ"ז⟧ דמנחות', "Tosefta Menachot 7", "Tosefta Menachot 7"),
            ('ואמרינן במסכת עירובין [⟦תוספתא פ"ז ה"א⟧]', "Tosefta Menachot 7:1", "Tosefta Eruvin 7"),
            ('בתוספתא דעירובין. [⟦פ"ז ה"א⟧]', "Tosefta Menachot 7:1", "Tosefta Eruvin 7"),
            # "ומכת בכורים" is no tractate, and the Yerushalmi's is not the Tosefta's.
            ('יציאת מצרים ומכת בכורים (⟦תוספתא פ"ב ה"א⟧)', "Tosefta Menachot 2:1", None),
            ('ירושלמי מסכת עירובין [⟦פ"ז ה"א⟧]', "Tosefta Menachot 7:1", None),
        ))

    def test_an_address_proved_before_does_not_answer_for_another_tractate(self):
        memory = {}
        quote = TEXTS["Tosefta Menachot 7:1"]
        self.assertEqual(self.shown('⟦תוספתא מנחות פ"ז ה"א⟧ ' + quote, "Tosefta Menachot 7:1", memory=memory),
                         "Tosefta Menachot 7:1")
        self.assertEqual(self.shown('⟦ובתוספתא פ"ז ה"א⟧ דעירובין', "Tosefta Menachot 7:1", memory=memory),
                         "Tosefta Eruvin 7")

    def test_a_citation_without_a_tractate_in_a_commentary(self):
        title = 'קובץ שיטות קמאי על בבא מציעא'
        self.check((
            # Sefaria's Shabbat is the citation before; the words are of the tractate commented on.
            ('⟦בתוספתא [פ"ח ה"ב]⟧ ' + WORKER, f"{SHABBAT_L} 8:2", f"{BM} 8:2"),
            ('⟦בתוספתא [פ"ח ה"ב]⟧ ' + CORDS, f"{SHABBAT_L} 8:2", f"{SHABBAT_L} 8:2"),
            ('⟦בתוספתא [פ"ח ה"ב]⟧ ועיין שם', f"{SHABBAT_L} 8:2", None),
            ('⟦בתוספתא [פ"ח ה"ב]⟧ ועיין שם', f"{BM_L} 8:2", f"{BM} 8:2"),
            ('⟦בתוספתא דשבת [פ"ח ה"ב]⟧ ועיין שם', f"{SHABBAT_L} 8:2", "Tosefta Shabbat 8"),
        ), title)
        # In another book the tractate must be named nearby.
        self.assertEqual(self.shown('בשבת אמרו כן, ⟦ובתוספתא פ"ח ה"ב⟧', f"{SHABBAT_L} 8:2", 'ספר'), "Tosefta Shabbat 8")
        self.assertIsNone(self.shown('בשבת אמרו כן ובעירובין, ⟦ובתוספתא פ"ח ה"ב⟧', f"{SHABBAT_L} 8:2", 'ספר'))
        self.assertIsNone(self.shown('וכן אמרו ⟦בתוספתא פ"ח ה"ב⟧', f"{SHABBAT_L} 8:2", 'ספר'))

    def test_ibid_after_another_tractate(self):
        bava_metzia = 'רשב"א על בבא מציעא'
        self.check((
            # The history's tractate, but another one is printed last before the "שם".
            ('תנן בעירובין פ"ט ואמרו עלה ⟦בתוספתא (שם פ"ח ה"ב)⟧ ועיין', f"{BM_L} 8:2", None),
            ('תנן בעירובין פ"ט ואמרו עלה ⟦בתוספתא (שם פ"ז ה"א)⟧ ' + GARDENS, f"{BM_L} 7:1", "Tosefta Eruvin 7:1"),
            ('תנן בעירובין פ"ט ואמרו עלה ⟦בתוספתא (שם פ"ח ה"ב)⟧ ' + WORKER, f"{BM_L} 8:2", f"{BM} 8:2"),
            ('ב"מ קי"ג ע"א, ⟦תוספתא שם פ"ח ה"ב⟧', f"{BM_L} 8:2", f"{BM} 8:2"),
            ('תניא ⟦בתוספתא [שם פ"ח]⟧ ועיין', f"{BM} 8", f"{BM} 8"),
            ('תניא ⟦בתוספתא [שם פ"ח]⟧ ועיין', "Tosefta Shabbat 8", None),
        ), bava_metzia)

    def test_the_tractate_printed_before_is_asked_when_words_are_quoted(self):
        self.check((
            ('בפרק שני דעירובין אמרו. ⟦תוספתא (פ"ז ה"א)⟧ ' + GARDENS, f"{SHABBAT_L} 7:1", "Tosefta Eruvin 7:1"),
            ('בפרק שני דעירובין אמרו. ⟦תוספתא (פ"ז ה"א)⟧ ועיין', f"{SHABBAT_L} 7:1", None),
        ), 'קובץ שיטות קמאי על חולין')

    def test_a_number_that_does_not_name_the_tosefta(self):
        self.check((
            ('בשבת ⟦בפ"ח ה"ב⟧ מה\' שכירות', f"{SHABBAT_L} 8:2", None),
            ('בשבת ⟦בפ"ח ה"ב⟧ ' + CORDS, f"{SHABBAT_L} 8:2", f"{SHABBAT_L} 8:2"),
        ))

    def test_a_commentator_on_the_tosefta_owns_the_address(self):
        for before in ('ובחזון יחזקאל (', 'חסדי דוד על ', 'בחסדי דוד ז"ל שם (', 'ובמנחת ביכורים ['):
            self.check(((f'{before}⟦תוספתא דב"מ פ"א ה"ו⟧) ' + ADMISSION, f"{BM_L} 1:6", None),))
        self.check((('הביאו החזון יחזקאל בשם ⟦תוספתא דב"מ פ"א ה"ו⟧ ' + ADMISSION, f"{BM_L} 1:6", f"{BM} 1:6"),))

    def test_odd_input_is_left_alone(self):
        for text in ('⟦⟧', '⟦"⟧', '⟦(⟧', '⟦<b>⟧', '⟦&quot;&amp;⟧ ((([[', '⟦תוספתא⟧ ' + '"' * 50, '⟦״׳״⟧ ' + 'א ' * 500):
            with self.subTest(text=text):
                self.shown(text, f"{BM_L} 1:6")
        other = NS(index=NS(title="Mishnah Bava Metzia", categories=["Mishnah"]), sections=[1, 6], toSections=[1, 6])
        self.assertIsNone(lb.tosefta_edition_ref(other, 'ב"מ פ"א מ"ו', 0, 10, Ref))


class ToseftaRecordTest(unittest.TestCase):
    """The same through process_batch: only what is shown changes."""

    def setUp(self):
        ToseftaEditionTest.setUp(self)
        for cached in (lb._fused_daf_books, lb._paren_daf_pattern, lb._paren_chapter_table):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)
        mock.patch.object(lb, '_bavli_chapter_books', return_value=()).start()

    def run_line(self, text, cits, title='ספר', ibid=None):
        refs = [citation(text, anchor, [('NUMBERED', anchor)], [Ref(ref)]) for anchor, ref in cits]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=refs)])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', title), [(5, text, None)], lambda *_: None,
                                   context_ref_factory=Ref, ibid_context=ibid)[0]
        units = text.encode('utf-16-le')
        return [(units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref) for r in records]

    def history(self):
        return NS(resolve=lambda _linker, invoke: invoke(), last_emitted_ref=None,
                  previous_citation=None, recovered_citation=None)

    def test_the_record_shows_the_proved_unit_and_the_history_keeps_sefarias(self):
        ibid = self.history()
        text = '𝄞 בתוספתא דב"מ פ"א ה"ו ' + ADMISSION
        self.assertEqual(self.run_line(text, [('בתוספתא דב"מ פ"א ה"ו', f"{BM_L} 1:6")], ibid=ibid),
                         [('בתוספתא דב"מ פ"א ה"ו', f"{BM} 1:6")])
        self.assertEqual(ibid.last_emitted_ref.normal(), f"{BM_L} 1:6")

    def test_a_dropped_citation_leaves_the_same_history(self):
        ibid = self.history()
        self.assertEqual(self.run_line('וכן אמרו בתוספתא פ"ח ה"ב', [('בתוספתא פ"ח ה"ב', f"{SHABBAT_L} 8:2")],
                                       ibid=ibid), [])
        self.assertEqual(ibid.last_emitted_ref.normal(), f"{SHABBAT_L} 8:2")

    def test_the_words_of_the_next_citation_are_not_this_ones(self):
        text = 'תוספתא ב"מ פ"א ה"ו ועיין תוספתא מגילה פ"ב ה"ז ' + MEGILLAH
        self.assertEqual(self.run_line(text, [('תוספתא ב"מ פ"א ה"ו', f"{BM_L} 1:6"),
                                              ('תוספתא מגילה פ"ב ה"ז', "Tosefta Megillah (Lieberman) 2:7")]),
                         [('תוספתא ב"מ פ"א ה"ו', f"{BM} 1"),
                          ('תוספתא מגילה פ"ב ה"ז', "Tosefta Megillah (Lieberman) 2:7")])


if __name__ == "__main__":
    unittest.main()
