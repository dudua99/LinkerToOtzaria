"""Who owns a complete printed address in a bracket, and the owner's own text on it.

"חשוקי חמד (ברכות דף נד.)" and "ה<b>ריטב"א</b> (ב"ב קעה:)" cite a writer on the page;
"הביאו תוס' מהגמ' (חולין צ.)" and "כדאמרינן בפרק המפקיד [ב"מ ל"ה ע"ב]" the page.
"""
import re
import sys
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation, NS
from test_fused_daf_7720 import BOOKS, DafRef

SHAS = ('Shabbat', 'Chullin', 'Bava Kamma', 'Bava Metzia', 'Berakhot', 'Ketubot')
TABLE = {
    **{title: {
        'רש"י': (f'Rashi on {title}',), 'תוספות': (f'Tosafot on {title}',), 'רשב"א': (f'Rashba on {title}',),
        'ריטב"א': (f'Ritva on {title}',), 'רבינו חננאל': (f'Rabbeinu Chananel on {title}',),
        'חידושי הלכות': (f'Chidushei Halachot on {title}',), 'חידושי אגדות': (f'Chidushei Agadot on {title}',),
    } for title in SHAS},
    'Genesis': {'רש"י': ('Rashi on Genesis',), 'רמב"ן': ('Ramban on Genesis',), 'ספורנו': ('Sforno on Genesis',),
                'רבינו חננאל': ('Rabbeinu Chananel on Genesis',), 'רשב"א': ('A on Genesis', 'B on Genesis'),
                'חזקוני': ('Chizkuni',), 'אלשיך': ('Alshekh on Torah',)},
}
WORKS = frozenset({'ערוך השולחן', 'משנה ברורה'})
SCRIPTURE = frozenset({'שמואל א', 'בראשית'})
# No text there: Rashba on Chullin 90a.
MISSING = {'Rashba on Chullin 90a'}

# One work on the whole Torah, and what its second number counts.
UNITS = {'Chizkuni': 'Verse', 'Alshekh on Torah': 'Paragraph'}


class Ref:
    """A page or a verse of the base text or of a commentary on it."""

    def __init__(self, name):
        match = re.fullmatch(r'(.+?) (?:(\d+)([ab])|(\d+):(\d+))', name)
        # "Chizkuni 9:14" lacks its book; "Rashi on Genesis, Genesis 9:14" is no address.
        if match is None or name in MISSING or match[1] in UNITS or ', ' in name and match[1].split(',')[0] not in UNITS:
            raise ValueError(name)
        self.name, daf = name, match[2]
        work = match[1].split(', ')[0]
        self.index = NS(title=work, categories=['Talmud', 'Bavli'] if daf else ['Tanakh'], dependence=None)
        self.sections = self.toSections = ([2 * int(daf) - (match[3] == 'a')] if daf else [int(match[4]), int(match[5])])
        self.index_node = NS(addressTypes=['Talmud'] if daf else ['Perek', 'Integer' if work in UNITS else 'Pasuk'],
                             sectionNames=['Daf'] if daf else ['Chapter', UNITS.get(work, 'Verse')])

    def normal(self):
        return self.name


class OwnerCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, 'target_has_text', return_value=True).start()
        mock.patch.object(lb, '_pa_commentaries', return_value=(TABLE, WORKS, SCRIPTURE)).start()
        mock.patch.object(lb, '_bavli_tractate_itself', side_effect=lambda index: index is not None and index.title in SHAS).start()
        for cached in (lb._pa_tractate_names, lb._pa_scripture_words, lb._paren_daf_pattern):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)
        mock.patch.object(lb, '_fused_daf_books', return_value=tuple(book[:2] for book in BOOKS)).start()

    def bracket(self, text):
        """The bracket marked by its last "(" or "[" that opens an address after the lead."""
        a, b = next((a, b) for a, b in lb._pa_brackets(text) if '|' in text[a:b])
        content = text.replace('|', '')
        view, at = lb._pa_view(content)
        b -= 1
        return lb._PrintedBracket(view, at.index(a), at.index(b), content, a, b, Ref, None, '', None)

    def owner(self, text):
        return lb._pa_owner(self.bracket(text))

    def link(self, text, base):
        bracket = self.bracket(text)
        ref = lb._pa_owned_ref(bracket, lb._pa_owner(bracket), Ref(base))
        return ref and ref.normal()


class OwnerTest(OwnerCase):
    def test_owners(self):
        for lead, kind in (
            ('חשוקי חמד', 'work'), ('המכתם', 'work'), ('נימוקי יוסף', 'work'), ('ה<b>רי"ף</b>', 'writer'),
            ('המאירי', 'writer'), ('ריטב"א', 'writer'), ('<b>הריטב"א</b>', 'writer'), ('והר"ן', 'writer'),
            ('העמק דבר', 'writer'), ('ספורנו', 'writer'), ('האור החיים', 'writer'), ('ובתוס\'', 'writer'),
            ('<b>תוס</b>\'', 'writer'), ('כדפירש"י', 'writer'), ('הרשב"א ז"ל', 'writer'), ('וכ"כ תוס\'', 'writer'),
            ('הראש יוסף', 'work'), ('ובמשנה ברורה', 'work'), ('הנמק"י', 'work'), ('וע"ע בראשונים', 'work'),
            ('[רש"י]', 'writer'), ('הרשב"א (שם)', 'writer'), ('ועמ"ש', 'self'), ("ע' ר' שמואל", 'work'),
            ('כמו שכתבתי', 'self'), ('הר"ן,', 'writer'), ('והב"ח', 'writer'), ('ב"ח', 'writer'),
            ('ר"ש', 'writer'), ('עי\' ר"ש', 'writer'), ('תוס\' (שם), ר"ש', 'writer'),
        ):
            with self.subTest(lead=lead):
                owner = self.owner(f'דבר. {lead} (|ברכות דף נד.)')
                self.assertEqual((owner[0], owner.kind), (0, kind))
        for lead, names in (('והר"ש', ('ר"ש משאנץ',)), ('הר"ש', ('ר"ש משאנץ',)), ('ור"ש', ()), ('והב"ח', ()),
                            ('דברי הר"נ', ('ר"ן',)), ('וכתב הר"מ', ()), ('והר"א אלאשבילי', ())):
            with self.subTest(names=lead):
                self.assertEqual(self.owner(f'{lead} (|ברכות דף נד.)').names, names)

    def test_a_name_between_quotation_marks_owns_as_any_other(self):
        for lead in ('וכתב ה"אור שמח"', 'ה"פני יהושע"', '"פני יהושע"', 'עיין "צאן קדשים"', 'ה"צאן קדשים"', 'בספר "מים חיים"',
                     'וב"שער המלך"', 'שבספר "יום תרועה"', 'ו"המקנה"', 'הקדוש "אור החיים"', 'ראה "תורת חיים"',
                     'ה״פני יהושע״', "ה''פני יהושע''", 'ה"<b>פני יהושע</b>"', 'ב"ראש יוסף"', 'תמה ה"מגיד משנה"'):
            with self.subTest(lead=lead):
                plain = lead.replace('"', '').replace('״', '').replace("''", '')
                owner = self.owner(f'{lead} (|ברכות דף נד.)')
                self.assertIsNotNone(owner)
                self.assertEqual(owner, self.owner(f'{plain} (|ברכות דף נד.)'))

    def test_a_quotation_of_the_source_is_no_name(self):
        # Words of the Gemara, of a verse or of a blessing that are also a book's title.
        for text in ('וחותמין ב"מגן אברהם" (|פסחים קיז:)', 'נקראו ישראל "צאן קדשים" (|יחזקאל לו, לח)',
                     'הנקרא "לחם אבירים" (|תהלים עח, כה)', 'נקראים "מים חיים" [|במדבר יט, יז]',
                     'דאיתא "אמר רבא לחם משנה" (|שבת לא.)'):
            with self.subTest(text=text):
                self.assertIn('"', lb._pa_view(text.replace('|', ''))[0].split('(')[0].split('[')[0])
        self.assertIsNone(self.owner('וחותמין ב"מגן אברהם" (|פסחים קיז:)'))

    def test_marks_between_the_lead_and_the_address(self):
        for text in ('ועיין הריטב״א (|ברכות דף נד.)', "ועיין הריטב''א (|ברכות דף נד.)", 'ועיין הריטב"א  [|ברכות דף נד.]',
                     'ועיין הריטב&quot;א (|ברכות דף נד.).', 'ועיין ה<b>ריטב"א</b>&nbsp;(|ברכות דף נד.) – "ונראה"',
                     '1. ריטב"א (|ברכות דף נד.)', 'ועיין הריטב"א<sup class="footnote-marker">3</sup>'
                     '<i class="footnote">כדאמרינן בגמרא.</i> (|ברכות דף נד.)'):
            with self.subTest(text=text):
                self.assertEqual(self.owner(text).names, ('ריטב"א',))

    def test_a_note_that_ends_with_a_name_is_no_name(self):
        self.assertEqual(self.owner('[ע"ע בסמוך בשם השנות אליהו]. ותוס\' (|שבת ז.)')[4], True)
        self.assertIsNone(self.owner('ודינו [עיין בקרן אורה] דמותר (|שבת ז.)'))

    def test_a_footnote_starts_its_own_lead(self):
        text = 'כתב הריטב"א<sup class="footnote-marker">3</sup><i class="footnote">כדאמרינן (|ברכות דף נד.)</i> דמותר'
        self.assertIsNone(self.owner(text))

    def test_nobody_owns(self):
        for lead in (
            'אמר ר"ע', 'דאמר רב נחמן', "ואמר ר' שמואל", 'מאמר חז"ל', 'וכמ"ש חז"ל', 'ארז"ל', 'כדאיתא בגמרא', 'בפרק המפקיד', 'וכמ"ש',
            'כתב הרא"ש דאיתא בגמ\'', 'וכתב הרשב"א דאמרינן', 'והוכיח הריטב"א מהא ד', 'הביאו תוס\' מהגמ\'',
            'ועפימ"ש', 'והקב"ה', 'כדאמרינן לקמן', 'והא דתנן', 'ת"ר', 'כתב הריטב"א דמותר.', 'שנאמר ו"טפח',
            'אין כח ביד ב"ח לטרוף', 'הסדר שסדרו לב"ח', 'הדין ד"כל מילתא', 'כר"ש בן מנסיא', 'דאמר ר"ש', 'מחלוקת ת"ק ור"ש', 'כר"י וכר"ש', 'אין יוצאין מידי מזבח בבדק הבית',
            'פירוש התואר אב במה שהוא זוכה לבנו', 'והדר דה"ג', 'דאמר משה רבינו', 'פרק הכותב', 'בס"ד', 'כמה דוכתי', 'כדאיתא בספר שמואל',
        ):
            with self.subTest(lead=lead):
                self.assertIsNone(self.owner(f'{lead} (|שבת ז.) טקסט'))

    def test_a_name_that_is_also_another_word(self):
        """"מוזהר על התוספת" is what is added to the fast, "דאמר רשב"א" a Tanna, "בעא מר"ח" R. Chisda; and the writers they spell."""
        for lead, names in (
            ('אינו מוזהר על התוספת', None), ('שהוא נאסר בתוספת', None), ('דכתב בשם התוספת', ('תוספות',)), ('ועיין תוספת', ('תוספות',)),
            ('שהקשו התוספת', ('תוספות',)), ('דמשמע מתוספת', ('תוספות',)), ('עוד. ובתוספת', ('תוספות',)),
            ("פטורות הנשים תוספת בפ' התכלת", ('תוספות',)), ('בעולה תוספת פרק השוחט', ('תוספות',)),
            ('כמה מפרשי', None), ('וכולהו הנך דמפרשי', None), ('כן פרשי', ('רש"י',)),
            ('דאמר רשב"א', None), ('דס"ל כרשב"א', None), ('כתב רשב"א', ('רשב"א',)), ('קיי"ל כרשב"א', ('רשב"א',)), ('ולא כרשב"א', ('רשב"א',)),
            ('בעא מר"ח', None), ('בעא מיניה דר"ח', None), ('אמר ר"ח', None), ('ר\' יוסי בר"ח', None),
            ('מצאתי בר"ח', ('רבינו חננאל',)), ('ועי\' בר"ח', ('רבינו חננאל',)), ('כתב ר"ח', ('רבינו חננאל',)),
        ):
            with self.subTest(lead=lead):
                owner = self.owner(f'{lead} (|שבת ז.) טקסט')
                self.assertEqual(owner and owner.names, names)

    def test_words_between_the_writer_and_the_address(self):
        for lead, names in (('שכתב הר"מ ז"ל בפירושו למשנה', None), ('הרמב"ם בפי\' משניות', ('רמב"ם',)),
                            ('ואמ"ו הגר"ע איגר בתוספותיו למשנה', ('תוספות רבי עקיבא איגר',)),
                            ('הגרעק"א במשניות', ('תוספות רבי עקיבא איגר',)), ('וראה עוד במפרשי המשניות', ())):
            with self.subTest(lead=lead):
                owner = self.owner(f'{lead} (|בכורות פ"ה מ"ב)')
                self.assertIsNotNone(owner)
                self.assertEqual(owner.names, names if names is not None else owner.names)
        self.assertEqual(self.owner('ולשון רבינו שלמה פרק ואלו מגלחין [|מו"ק כ"ד ע"א]').kind, 'work')
        for lead in ('הקשה על המשנה', 'כדאמרינן במשניות', 'וכמו ששנינו במשנה'):
            with self.subTest(lead=lead):
                self.assertIsNone(self.owner(f'{lead} (|בכורות פ"ה מ"ב)'))
        owner = self.owner('וכתבו התוס\' בפרק הגוזל בתרא (|ב"ק קיג.)')
        self.assertEqual((owner[0], owner[1], owner.clear), (3, "התוס'", True))
        for text in ('וכן פירש רש"י על פסוק (|בראשית ט, יד)', 'וכן פירש רש"י בפרשת נח בפסוק (|בראשית ט, יד)',
                     'וכמו שכתבו התוס\' בשבת בפרק כל כתבי (|שבת קטו.)', 'וכתב רש"י ז"ל להדיא (|שבת קטו.)'):
            self.assertTrue(self.owner(text).clear, text)
        owner = self.owner('וכתבו התוס\' דמותר לעשות כן (|ב"ק קיג.)')
        self.assertEqual((owner[0], owner.clear), (3, False))
        self.assertEqual(self.owner('הר"ן ז"ל בחי\' (|ב"ק קיג.)')[:2], (1, 'הר"ן'))
        owner = self.owner('רש"י ד"ה הכי גרסינן (|ב"ק קיג.)')
        self.assertEqual((owner.caption, owner.clear), (('הכי', 'גרסינן'), True))

    def test_the_owner_after_the_bracket(self):
        for tail, names, clear in (
            (' בתוס\' ד"ה הכי', ('תוספות',), True), (' ברש"י', ('רש"י',), True), (' הקשו התוס\' דהא', ('תוספות',), False),
            (' ד"ה הכי', ('רש"י', 'תוספות', 'רשב"ם', 'ר"ן'), True), (', בתוס\' ורא"ש', ('תוספות',), False), (' תוד"ה הכי', ('תוספות',), True),
        ):
            with self.subTest(tail=tail):
                owner = self.owner(f'ועיין (|שבת לא ע"א){tail}')
                self.assertEqual((owner.names, owner.clear), (names, clear))
        for tail in ('. בתוס\' ד"ה הכי', ' ובתוס\'', ' אמר רב נחמן', '', ' ע"ש'):
            with self.subTest(tail=tail):
                self.assertIsNone(self.owner(f'ועיין (|שבת לא ע"א){tail}'))

        owner = self.owner('מדברי רשב"ם משמע היפך דבריו, שכתב בגמרא [|פסחים קו:] ד"ה נטל')
        self.assertEqual((owner.kind, owner.names), ('caption', ('רשב"ם',)))

    def test_the_new_moon_after_the_bracket_is_no_writer(self):
        self.assertIsNone(self.owner('תנן בפ\' אבות [|שבת ל ע"ב] בר"ח קורין ובראשי חדשיכם'))
        self.assertEqual(self.owner('ועיין [|שבת ל ע"ב] בר"ח שפירש').names, ('רבינו חננאל',))

    def test_a_list_goes_on_with_its_owner(self):
        owner = self.owner('תוס\' (גיטין מא.) ו(|שבת ב:)')
        self.assertEqual((owner.kind, owner.names, owner.clear), ('list', ('תוספות',), False))
        self.assertEqual(self.owner('כתב הרמב"ן בפ"ק דמציעא [י"ד ע"א] ובפרק הספינה [|ב"ב ע"ז ע"א]').kind, 'list')
        self.assertIsNone(self.owner('כתב הרמב"ן בפ"ק דמציעא [י"ד ע"א] דאמרינן התם [|ב"ב ע"ז ע"א]'))

    def test_names_are_in_the_spelling_they_are_looked_up_by(self):
        for name in (*lb._PA_WRITERS, *lb._PA_ARTICLED_NAMES, *(n for names in lb._PA_WRITERS.values() for n in names)):
            self.assertEqual(lb._pa_name(name.split()), name)

    def test_odd_input_never_raises(self):
        for lead in ('', '(' * 900, ')' * 900, '<b' * 400, '"' * 900, 'רש"י ' * 400, '[רש"י] ' * 200, '<i class="footnote">' * 60,
                     '\U0001F600', '&', '-,.' * 300):
            for tail in ('', '<', '"', 'ד"ה', '(' * 300, '\U0001F600'):
                bracket = self.bracket(f'{lead}(|שבת ז.){tail}')
                lb._pa_owned_ref(bracket, lb._pa_owner(bracket), Ref('Shabbat 7a'))


class SharedNamesTest(OwnerCase):
    """One table of works' names, for the families and for the passes that read the tractate before the bracket."""

    def test_a_work_of_the_table_owns_the_address(self):
        for lead in ('ועיין בקהילות יעקב', 'כתב הקה"י', 'וכ"כ הכפו"ת', 'ובמל"מ', 'וכתב הכ"מ', 'של"ה', 'ילקוט יוסף', 'וע"ע חזון עובדיה',
                     'וה<b>מקנה</b>', 'ועיין צאן קדשים', 'והקשה הבית יעקב', '6. שמחת יו"ט', 'וההפלאה', 'כתב רב האי', 'וכן בהלכותיו', 'ובמאירי', 'כתבו עתוס\''):
            with self.subTest(lead=lead):
                self.assertEqual(self.owner(f'{lead} (|שבת ז.)')[0], 0)

    def test_the_sources_words_are_no_work(self):
        for lead in ('הזכירה בברכת המזון', 'משום מראית העין', 'מדברי סופרים', 'תנא דבי אליהו', 'משנה היא בסדר טהרות', 'כדאי\' בכ"מ',
                     'אמרו ז"ל', 'אמרו חכמינו ז"ל', 'ואמרו רז"ל', 'כדתנן', 'וכן במשנה', 'כדאיתא בס"פ המצניע',
                     # A name that is also a phrase owns only the address right after it.
                     'כפות תמרים כפת כתיב', 'פני משה כפני חמה', 'מוכרין צאן קדשים שנפל בה מום', 'הפלאה זו איני יודע מה היא', 'מדרבנן התירו משום שמחת יו"ט',
                     'ועוד דן החזו"א בגמ\'', 'הנקרא עץ חיים על שם'):
            with self.subTest(lead=lead):
                self.assertIsNone(self.owner(f'{lead} (|שבת ז.)'))
        self.assertIsNotNone(self.owner('וכתב הקרן אורה דמותר (|שבת ז.)'))  # no phrase: the clause is his
        self.assertIsNotNone(self.owner('דהנה ההפלאה על (|שבת ז.)'))
        self.assertIsNotNone(self.owner('ועי\' אור גדול במשניות (|שבת ז.)'))
        # A heading longer than the clause is still its writer's.
        self.assertIsNotNone(self.owner('תוס\' ד"ה וכי תימא בציר הוא כו\' והא בלבד קאמר בקונ\' (|שבת ז.)'))

    def test_the_names_are_spelled_as_they_are_looked_up(self):
        names, phrases = lb._pa_books()
        self.assertLessEqual(phrases, names)
        self.assertFalse(names & lb._PA_NOT_WORKS)
        for name in names:
            self.assertEqual(lb._pa_name(name.split()), name)
        self.assertFalse(names & set(lb._PA_MISHNAH_LOOKUP) | names & set(lb._PA_TANAKH_TITLES))

    def test_a_work_before_a_tractate(self):
        for clause, address, owned in (
            ('וכתב הקוב"ש', 'בשבת (דף ז.)', True), ('ועיין בצאן קדשים', 'במנחות (דף ז.)', True),
            ('ראיתי בחזון נחום בפ"א', 'דטבול יום (מ"א)', True), ('ובסדרי טהרות על', 'מסכת כלים (דף ז.)', True),
            ('תיבת גמא', '', False), ('', '', False),
            ('לפי שאינו בתורת גיטין', 'וקדושין (כג:)', False), ('כדאמרינן בסדר עולם', 'ובשבת (דף פ"ז)', False),
            ('מובא בחשוקי חמד פרק ב\' ומקורו בש"ס', 'נדרים (ט:)', False), ('לר\' יוסי ב"י', 'קידושין (דף י"ט)', False),
            ('הרי"ף דפ\' ר"א דמילה דאיתא שם', 'בשבת (דף ז.)', False), ('כמשנה אחרונה דסוף', 'נדרים (דף צ:)', False),
            ('ראיתי בשלמי', 'נדרים (יח.)', True), ('וע\' ראשית', 'ביכורים (לז:)', True), ('וכ"מ', 'שבת (דף ז.)', False),
            ('להך דרמי ב"ח', 'בכתובות (דף ז.)', False), ('ומשום ראב"ע', 'יבמות (ד.)', False), ('דמפרשי פ"ק', 'דכריתות (ד:)', False),
            ('ועתוס\'', 'בקדושין (דף ז.)', True), ('עי\' רע"ב', 'אבות (פ"א מט"ו)', True), ('מקשה על', 'שבת (דף ז.)', False),
            ('וה"ה', 'בכתובות (דף ז.)', False), ('גבי ברכת המזון', 'בברכות (דף ז.)', False),
            ('כן גי\' הערוך', 'בשבת (דף ז.)', False), ('בהיקש דר\' יונה', 'בשבת (דף ז.)', False), ('וכתב ר\' יונה', 'בשבת (דף ז.)', True),
        ):
            with self.subTest(clause=clause):
                self.assertEqual(lb._paren_daf_work_named(clause.split(), address), owned)


class OwnedRefTest(OwnerCase):
    def test_the_commentary_on_that_very_address(self):
        for text, base, target in (
            ('וכתב הריטב"א (|ב"ק קיג.) דמותר', 'Bava Kamma 113a', 'Ritva on Bava Kamma 113a'),
            ('ה<b>רשב"א</b> [|ב"ק קיג.]', 'Bava Kamma 113a', 'Rashba on Bava Kamma 113a'),
            ('וכ"כ התוס\' בפרק הגוזל בתרא (|ב"ק קיג.)', 'Bava Kamma 113a', 'Tosafot on Bava Kamma 113a'),
            ('הרמב"ן (|בראשית ט, יד)', 'Genesis 9:14', 'Ramban on Genesis 9:14'),
            ('חזקוני (|בראשית ט, יד)', 'Genesis 9:14', 'Chizkuni, Genesis 9:14'),
            ('פי\' ר"ח (|שבת עג:)', 'Shabbat 73b', 'Rabbeinu Chananel on Shabbat 73b'),
            ('מהרש"א ח"א (|שבת לא.)', 'Shabbat 31a', 'Chidushei Agadot on Shabbat 31a'),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.link(text, base), target)

    def test_not_proven_or_not_there(self):
        for text, base in (
            ('הרשב"א (|חולין צ.)', 'Chullin 90a'),  # no text there
            ('הרמב"ן (|שבת ז.)', 'Shabbat 7a'),  # not in the library
            ('תוס\' הרשב"א (|שבת ז.)', 'Shabbat 7a'),  # another work
            ('הגהות הב"ח על הרשב"א (|שבת ז.)', 'Shabbat 7a'),
            ('מהרש"א (|שבת לא.)', 'Shabbat 31a'),  # Halachot or Agadot
            ('הרשב"א (|בראשית ט, יד)', 'Genesis 9:14'),  # two works
            ('כמו שמביא רש"י הפסוק (|בראשית ט, יד)', 'Genesis 9:14'),  # the verse he quotes
            ('האלשיך (|בראשית ט, יד)', 'Genesis 9:14'),  # numbered by paragraphs
            ('בר"ח (|בראשית ט, יד)', 'Genesis 9:14'),  # the new moon
            ('להזכיר של ר"ח בראש השנה (|שבת עג:)', 'Shabbat 73b'),
            ('רש"י ותוס\' (|שבת ז.)', 'Shabbat 7a'),
            ('הריטב"א בשם רבו והרשב"א כתבו דמותר (|שבת ז.)', 'Shabbat 7a'),
            ('תוס\' ר"פ (|ב"ק מו.)', 'Bava Kamma 46a'),  # Rabbenu Peretz
            ('חשוקי חמד (|שבת ז.)', 'Shabbat 7a'),
            ('הריטב"א, (|שבת ז.)', 'Shabbat 7a'),
            ('שכתבתי (|שבת ז.)', 'Shabbat 7a'),
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.link(text, base))

    def test_a_sage_the_writer_brings_is_the_page(self):
        """"בתוס' ד"ה איבע"א וז"ל ... ואמר רב אשי (ביצה דף ד)": the writer brings the Gemara."""
        for text, his in (('כתבו בתוס\' ד"ה איבע"א וז"ל ואע"ג ואמר רב אשי (|שבת ז.)', False),
                          ('כתבו בתוס\' ד"ה איבע"א וז"ל ואע"ג וקאמר רבא (|שבת ז.)', False),
                          ('כתבו בתוס\' ד"ה איבע"א וז"ל ואע"ג דמותר (|שבת ז.)', True),
                          ('כתבו בתוס\' ד"ה איבע"א וז"ל ואע"ג לרב אשי (|שבת ז.)', True),
                          ('כתבו בתוס\' ד"ה איבע"א וז"ל ואע"ג ואמר בשם אשי (|שבת ז.)', True),
                          ('כתב וז"ל ובתוס\' ד"ה אמר רב אשי (|שבת ז.)', True), ('כתבו בתוס\' ד"ה אמר רבא (|שבת ז.)', True)):
            with self.subTest(text=text):
                self.assertEqual(self.owner(text) is not None, his)

    def test_an_owner_a_family_built_itself(self):
        bracket = self.bracket('במדרש (|בראשית ט, יד)')
        self.assertIsNone(lb._pa_owned_ref(bracket, (0, 'במדרש'), Ref('Genesis 9:14')))
        self.assertIsNone(lb._pa_owned_ref(bracket, lb._pa_owner(bracket), None))

    def test_a_heading_narrows_or_refutes(self):
        segment = NS(normal=lambda: 'Tosafot on Shabbat 31a:2:1')
        text = 'בתוס\' (|שבת לא.) ד"ה הכי גרסינן.'
        for result, expected in (((segment, 2, True), 'Tosafot on Shabbat 31a:2:1'), ((None, 0, False), None),
                                 ((None, 1, True), 'Tosafot on Shabbat 31a')):
            with mock.patch.object(lb, '_dh_segment_matches', return_value=result) as matches:
                self.assertEqual(self.link(text, 'Shabbat 31a'), expected)
                self.assertEqual(matches.call_args[0][:4], ('Tosafot on Shabbat', 31, ('א',), ['הכי', 'גרסינן']))


class NotHisTextTest(OwnerCase):
    """A writer named before an address that the words there say is not of his text."""

    def test_forms(self):
        for text, expected in (
            ('כתב רש"י (|שבת ז.)', 'Rashi on Shabbat 7a'),
            ('כתב רש"י [|על פי הגמרא בשבת ז.]', None),
            ('כתב רש"י [|ע"פ הגמ\' בשבת ז.]', None),
            ('כתב רש"י [|על פי שבת ז.]', 'Rashi on Shabbat 7a'),
            # What he says, that there the Gemara says; and his own words there.
            ('והקשו רש"י דבפרק המקבל [|שבת ז.] אמרינן גבי', None),
            ('וכתב רש"י דבפרק המקבל [|שבת ז.] דמותר', 'Rashi on Shabbat 7a'),
            ('דכוונת רש"י דבריש שבת (|שבת ז.) משמע', None),
            ('וכן ברש"י דבריש שבת (|שבת ז.) משמע', 'Rashi on Shabbat 7a'),
            # "it is plain there"
            ('וברש"י שם וקצרתי ומבואר (|שבת ז.) דאפי\'', None),
            ('ועוד ומבואר ברש"י (|שבת ז.) דאפי\'', 'Rashi on Shabbat 7a'),
            ('כתב רש"י וכ"כ וכמבואר (|שבת ז.) דאפי\'', None),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.link(text, 'Shabbat 7a'), expected)

    def test_a_caption_after_the_address_is_the_writers(self):
        for after, expected in ((' דאפי\'', True), (' תוד"ה תרי', False), (' ותד"ה תרי', False), (' בד"ה תרי', False)):
            with self.subTest(after=after):
                self.assertIs(lb._pa_not_his_text(self.bracket(f'כשר לכ"ע כמבואר בשבת (|דף ז ע"א){after}')), expected)

    def test_an_explanation_of_the_mishnah_is_not_the_rambams(self):
        for text, expected in (
            ('על פי זה אמרתי פירוש המשנה (|אבות', True), ("יובן פי' המשנה (|אבות", True),
            ("וכן כתב בפירוש המשנה (|אבות", False), ("כתב הרמב\"ם פירוש המשנה (|אבות", False),
            ("עיין פירוש המשניות (|אבות", False), ('פירוש המשנה הוא (|אבות', False),
        ):
            with self.subTest(text=text):
                self.assertIs(lb._pa_not_his_text(self.bracket(text + ' ב, א) דבר')), expected)


class OwnerInTheEngineTest(OwnerCase):
    """Through process_batch, with a toy family for a whole "שבת ז." address."""

    def links(self, text):
        def family(bracket, pos, prev):
            match = re.compile(r'שבת ז([.:])').match(bracket.text, pos, bracket.close)
            if match is None:
                return
            base = 'Shabbat 7' + ('a' if match[1] == '.' else 'b')

            def resolve():
                owner = lb._pa_owner(bracket)
                return lb._pa_owned_ref(bracket, owner, bracket.ref(base)) if owner else bracket.ref(base)
            yield match.end(), ('toy', base), resolve
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[])])
        with mock.patch.object(lb, '_PA_FAMILIES', (family,)):
            records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'אחיעזר חלק ג'), [(5, text, None)],
                                       lambda *_: None, context_ref_factory=Ref)[0]
        return [record.target_ref for record in records]

    def test_owned_free_and_dropped(self):
        self.assertEqual(self.links('כדאיתא בגמרא (שבת ז.) דמותר'), ['Shabbat 7a'])
        self.assertEqual(self.links('וכתב ה<b>ריטב"א</b> (שבת ז:) דמותר'), ['Ritva on Shabbat 7b'])
        self.assertEqual(self.links('וכתב החשוקי חמד (שבת ז:) דמותר'), [])
        self.assertEqual(self.links('ועיין צאן קדשים (שבת ז:) דמותר'), [])
        self.assertEqual(self.links('דהזכירה בברכת המזון (שבת ז:) היא'), ['Shabbat 7b'])


if __name__ == '__main__':
    unittest.main()
