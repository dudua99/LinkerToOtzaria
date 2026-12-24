"""Addresses of Tanakh printed whole in a bracket, or right after their book's name.

"(ישעיה יז, ה)", "[שמות כ"א ב']", "(ש"א ב, ג)", "(בראשית א, כ; שם כד)" and "בישעיה (יז, ה)". A
wrong link is worse than none: every form that has a second reading, or that the words
beside it speak against, must stay unlinked.
"""
import re
import types
import unittest
from unittest import mock

from test_recovery_evidence import lb, citation

NS = types.SimpleNamespace

VERSES = {
    'Genesis 1:20': 'ויאמר אלהים ישרצו המים שרץ נפש חיה ועוף יעופף על הארץ על פני רקיע השמים',
    'Genesis 1:24': 'ויאמר אלהים תוצא הארץ נפש חיה למינה בהמה ורמש וחיתו ארץ למינה ויהי כן',
    'Genesis 37:2': 'אלה תלדות יעקב יוסף בן שבע עשרה שנה היה רעה את אחיו בצאן',
    'Exodus 21:2': 'כי תקנה עבד עברי שש שנים יעבד ובשבעת יצא לחפשי חנם',
    'Leviticus 26:23': 'ואם באלה לא תוסרו לי והלכתם עמי קרי',
    'Leviticus 26:25': 'והבאתי עליכם חרב נקמת נקם ברית',
    'Leviticus 26:27': 'ואם בזאת לא תשמעו לי והלכתם עמי בקרי',
    'Leviticus 26:28': 'והלכתי עמכם בחמת קרי ויסרתי אתכם אף אני',
    'Leviticus 27:28': 'אך כל חרם אשר יחרם איש ליהוה מכל אשר לו',
    'Deuteronomy 22:2': 'ואם לא קרוב אחיך אליך ולא ידעתו ואספתו אל תוך ביתך',
    'Deuteronomy 22:3': 'וכן תעשה לחמרו וכן תעשה לשמלתו',
    'Judges 15:1': 'ויהי מימים בימי קציר חטים ויפקד שמשון את אשתו בגדי עזים',
    'Judges 17:8': 'וילך האיש מהעיר מבית לחם יהודה לגור באשר ימצא',
    'I Samuel 2:3': 'אל תרבו תדברו גבהה גבהה יצא עתק מפיכם',
    'II Kings 9:20': 'ויגד הצפה לאמר בא עד אליהם ולא שב והמנהג כמנהג יהוא בן נמשי כי בשגעון ינהג',
    'I Kings 7:50': 'והספות והמזמרות והמזרקות והכפות והמחתות זהב סגור',
    'I Kings 8:12': 'אז אמר שלמה יהוה אמר לשכן בערפל',
    'II Kings 8:12': 'ויאמר חזאל מדוע אדני בכה ויאמר כי ידעתי',
    'I Chronicles 11:23': 'והוא הכה את האיש המצרי איש מדה חמש באמה',
    'I Chronicles 1:20': 'ויקטן ילד את אלמודד ואת שלף',
    'Isaiah 17:5': 'והיה כאסף קציר קמה וזרעו שבלים יקצור והיה כמלקט שבלים בעמק רפאים',
    'Isaiah 17:6': 'ונשאר בו עוללת כנקף זית שנים שלשה גרגרים בראש אמיר ארבעה חמשה בסעפיה פריה',
    'Isaiah 17:7': 'ביום ההוא ישעה האדם על עשהו ועיניו אל קדוש ישראל תראינה',
    'Isaiah 10:6': 'בגוי חנף אשלחנו ועל עם עברתי אצונו לשלל שלל ולבז בז',
    'Isaiah 25:4': 'כי היית מעוז לדל מעוז לאביון בצר לו',
    'Obadiah 1:21': 'ועלו מושעים בהר ציון לשפט את הר עשו והיתה ליהוה המלוכה',
    'Psalms 92:1': 'מזמור שיר ליום השבת',
    'Proverbs 25:10': 'פן יחסדך שמע ודבתך לא תשוב',
    'Proverbs 25:14': 'נשיאים ורוח וגשם אין איש מתהלל במתת שקר',
}
BOOKS = {key.rpartition(' ')[0] for key in VERSES}
PORTIONS = {'וישב': ('Genesis', (37, 1), (40, 23))}


class Ref:
    def __init__(self, normal):
        title, _, place = normal.rpartition(' ')
        if title not in BOOKS:
            raise ValueError(normal)
        first, _, last = place.partition('-')
        self.sections = [int(n) for n in first.split(':')]
        self.toSections = [*self.sections[:-1], int(last)] if last else list(self.sections)
        self.index = NS(title=title, categories=['Tanakh', 'Prophets'], dependence=None, base_text_titles=[])
        self.place = normal
        self.index_node = None

    def keys(self):
        return [key for key in VERSES if key.rpartition(' ')[0] == self.index.title
                and self.sections <= [int(n) for n in key.rpartition(' ')[2].split(':')][:len(self.sections)]
                <= self.toSections]

    def normal(self):
        return self.place

    def is_empty(self):
        return not self.keys()

    def is_range(self):
        return self.sections != self.toSections

    def is_talmud(self):
        return False

    def all_segment_refs(self):
        return [Ref(key) for key in self.keys()]

    def starting_ref(self):
        return Ref(self.keys()[0])

    def ending_ref(self):
        return Ref(self.keys()[-1])


def _words(normal):
    return lb.hebrew_quote_words(' '.join(VERSES[key] for key in Ref(normal).keys()))


def _index():
    books = {title: [] for title in BOOKS}
    for key, text in VERSES.items():
        books[key.rpartition(' ')[0]].append(
            (key, ' '.join(lb._skeleton_word(word) for word in lb.hebrew_quote_words(text))))
    return lb._skeleton_index_from(books)


class PrintedTanakhAddressTest(unittest.TestCase):
    def setUp(self):
        lb._TARGET_TEXT_CACHE.clear()
        self.addCleanup(lb._TARGET_TEXT_CACHE.clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(lb, '_tanakh_ref_words', _words).start()
        mock.patch.object(lb, '_hebrew_ref_words', _words).start()
        mock.patch.object(lb, '_tanakh_skeleton_index', _index).start()
        mock.patch.object(lb, '_pa_tanakh_portions', lambda: PORTIONS).start()

    def printed(self, text):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.printed_address_citations(text, (), Ref)]

    def named(self, text):
        return [(text[s:e], ref.normal()) for s, e, ref in lb.tanakh_name_before_citations(text, (), Ref)]

    def batch(self, text, ner=()):
        cits = [citation(text, anchor, parts, [Ref(r) for r in refs], failed=not refs) for anchor, parts, refs in ner]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'אחיעזר חלק ג'), [(5, text, None)],
                                   lambda *_: None, context_ref_factory=Ref)[0]
        units = text.encode('utf-16-le')
        return [(units[2 * r.start:2 * r.end].decode('utf-16-le'), r.target_ref) for r in records]

    def check(self, read, cases):
        for text, expected in cases:
            with self.subTest(text):
                self.assertEqual(read(text), expected)

    def test_one_address(self):
        self.check(self.printed, (
            ('כדכתיב (ישעיה יז, ה) והיה', [('ישעיה יז, ה', 'Isaiah 17:5')]),
            ('כדכתיב [ישעי\' י״ז ה׳] והיה', [('ישעי\' י״ז ה׳', 'Isaiah 17:5')]),
            ('כדכתיב <small>(ישעיה  יז, ה.)</small> והיה', [('ישעיה  יז, ה', 'Isaiah 17:5')]),
            ('(ישעיה <b>יז</b>, ה)', [('ישעיה <b>יז</b>, ה', 'Isaiah 17:5')]),
            ('(ישעיה פרק יז פסוק ה)', [('ישעיה פרק יז פסוק ה', 'Isaiah 17:5')]),
            ('(ישעיה פי"ז)', [('ישעיה פי"ז', 'Isaiah 17')]),
            ('(ישעיה יז)', [('ישעיה יז', 'Isaiah 17')]),
            ('(משלי כה יו"ד)', [('משלי כה יו"ד', 'Proverbs 25:10')]),
            ('(עובדיה כא)', [('עובדיה כא', 'Obadiah 1:21')]),
            ('(ש"א ב, ג)', [('ש"א ב, ג', 'I Samuel 2:3')]),
            ('(שמואל-א ב, ג)', [('שמואל-א ב, ג', 'I Samuel 2:3')]),
            ('(דברי הימים א יא, כג)', [('דברי הימים א יא, כג', 'I Chronicles 11:23')]),
        ))

    def test_a_final_letter_is_its_number(self):
        self.check(self.printed, (
            ('כדכתיב (תהלים צב, א; משלי ך"ה, י\') דבר', [('תהלים צב, א', 'Psalms 92:1'), ('משלי ך"ה, י\'', 'Proverbs 25:10')]),
            ('כדכתיב (משלי ךה, יד) דבר', [('משלי ךה, יד', 'Proverbs 25:14')]),
            ('כדכתיב (משלי שם) דבר', []), ('כדכתיב (משלי ארץ) דבר', []), ('כדכתיב (משלי כך) דבר', []),
        ))

    def test_lists_and_ranges(self):
        self.check(self.printed, (
            ('(ישעיה יז, ה-ז)', [('ישעיה יז, ה-ז', 'Isaiah 17:5-7')]),
            ('(ישעיה יז, ה. ז)', [('ישעיה יז, ה', 'Isaiah 17:5'), ('ז', 'Isaiah 17:7')]),
            ('(ישעיה י, ו; יז, ה)', [('ישעיה י, ו', 'Isaiah 10:6'), ('יז, ה', 'Isaiah 17:5')]),
            ('(בראשית א, כ; ישעיה יז, ה)',
             [('בראשית א, כ', 'Genesis 1:20'), ('ישעיה יז, ה', 'Isaiah 17:5')]),
            ('(ישעיה י, ו; שם יז, ה)', [('ישעיה י, ו', 'Isaiah 10:6'), ('שם יז, ה', 'Isaiah 17:5')]),
            ('(ישעיה י, ו; כ"ה, ד)', [('ישעיה י, ו', 'Isaiah 10:6'), ('כ"ה, ד', 'Isaiah 25:4')]),
            ('(דברים כב ב וג)', [('דברים כב ב', 'Deuteronomy 22:2'), ('וג', 'Deuteronomy 22:3')]),
            # The bare space parts only what a family says it may.
            ('(בראשית א כ ישעיה יז ה)', [('בראשית א כ', 'Genesis 1:20'), ('ישעיה יז ה', 'Isaiah 17:5')]),
        ))

    def test_a_second_reading_is_not_linked(self):
        self.check(self.printed, (
            # Verses 27 and 28 of chapter 26, not 27:28.
            ('[ויקרא כ"ו כ"ג, ושם כ"ז כ"ח]', [('ויקרא כ"ו כ"ג', 'Leviticus 26:23')]),
            # "א'" is the book's part: I Chronicles 20:6.
            ('[דה"א, י"א, כ"ג; א\', כ\', ו\']', [('דה"א, י"א, כ"ג', 'I Chronicles 11:23')]),
            ('(בראשית כ"ב ע"ב)', []),  # some book's page
            ('(ישעיה פו)', []),  # a page, not "פרק ו"
            ('(ישעי\' ה"א)', []),
            ('(תהלים מזמור צב)', []),  # Midrash Tehillim
            ('(ישעיה יז פרק י)', []),
            ('(ישעיה יז ה, פרק י)', [('ישעיה יז ה', 'Isaiah 17:5')]),
            ('(תהלים צב ע"א) שנאתי השומרים', []),
            ('(משפטים טו)', []),  # the portion, not "from שפטים"
            ('(שופטים יז, ח)', []),  # or Deuteronomy 17:8, in the portion
            ('(מ"ב ט)', []),  # Mishnah Berurah
            ('שנאמר בבבלי (מ"ב ט) משוגע', []),  # a page of the tractate being discussed
            ('שנאמר בפרק הזהב (מ"ב ט) משוגע', []),
            ('(דה"א א, יא, ב)', []),  # the part again: I Chronicles 11:2
            ('(מלכים א ז נ ושם ח יב)', [('מלכים א ז נ', 'I Kings 7:50'), ('ושם ח יב', 'I Kings 8:12')]),
            ('(מלכים א ז נ ושם ב ט)', [('מלכים א ז נ', 'I Kings 7:50')]),  # or II Kings 9
            ('והיה כבר בארנו (ישעיה סימן יז) קמה וזרעו', []),  # a section of the commentary
            ('(תהלים צב, א; ע"ז יט)', [('תהלים צב, א', 'Psalms 92:1')]),  # tractate Avodah Zarah, not 77:19
            ('(מלכים ח, יב)', []),  # which part?
        ))
        self.check(self.printed, (
            ('שנאמר (מ"ב ט) כי בשגעון ינהג', [('מ"ב ט', 'II Kings 9')]),
            ('אז אמר שלמה ה\' אמר לשכן בערפל (מלכים ח, יב)', [('מלכים ח, יב', 'I Kings 8:12')]),
            ('וילך האיש מהעיר (שופטים יז, ח)', [('שופטים יז, ח', 'Judges 17:8')]),
        ))

    def test_what_does_not_exist_or_does_not_parse(self):
        for text in ('(ישעיה יז, מ)', '(ישעיה עז, ה)', '(ישעיה יז, הי)', '(ישעיה יז, ה וצריך עיון)',
                     '(רש"י ישעיה יז, ה)', '(קהלת רבה א, ב)', '(ישעיה)', '(ישעיה ,)', '(', ')', '[]', '(\'")',
                     '(ישעיה יז, ה', '(ישעיה ' + 'א ' * 300 + ')'):
            with self.subTest(text[:40]):
                self.assertEqual(self.printed(text), [])
                self.assertEqual(self.named(text), [])

    def test_the_quoted_verse_contradicts_the_numeral(self):
        self.assertEqual(self.printed('כדכתיב (ישעיה יז, ז) והיה כאסף קציר קמה וזרעו שבלים יקצור'), [])
        self.assertEqual(self.printed('כדכתיב (ישעיה יז, ה) והיה כאסף קציר קמה וזרעו שבלים יקצור'),
                         [('ישעיה יז, ה', 'Isaiah 17:5')])
        # The colon after the bracket opens its quotation.
        self.assertEqual(self.printed('וקשר ונשאר בו עוללות. (ישעיה יז, ה ז): והיה כאסף קציר קמה'),
                         [('ישעיה יז, ה', 'Isaiah 17:5'), ('ז', 'Isaiah 17:7')])
        # A list of verses, and a range: the quotation is of none of their chapters.
        quotation = 'והיה כאסף קציר קמה וזרעו שבלים יקצור'
        for printed in ('ויקרא כו, כג כה', 'ויקרא כו, כג-כח'):
            self.assertEqual(self.printed(f'{quotation} ({printed})'), [])
        self.assertEqual(self.printed(f'{quotation} (ישעיה יז, ה ו)'),
                         [('ישעיה יז, ה', 'Isaiah 17:5'), ('ו', 'Isaiah 17:6')])
        self.assertEqual(self.printed(f'{quotation} (ישעיה י, ו; יז, ה)'),
                         [('ישעיה י, ו', 'Isaiah 10:6'), ('יז, ה', 'Isaiah 17:5')])

    def test_another_work_owns_the_address(self):
        for lead in ('ועיין במדרש', 'וכדפירש"י בחומש', 'וראה בספר רינת יצחק', 'וכן כתב רבינו בחיי',
                     'ראיתי <b>בבעל הטורים</b>', 'במדרש שוחר טוב'):
            with self.subTest(lead):
                self.assertEqual(self.printed(f'{lead} (ישעיה יז, ה).'), [])
        # The verse itself is quoted, or its book is named.
        self.assertEqual(self.printed('ופירש"י והיה כאסף קציר קמה (ישעיה יז, ה)'), [('ישעיה יז, ה', 'Isaiah 17:5')])
        self.assertEqual(self.printed('וכתוב בספר ישעיה (ישעיה יז, ה).'), [('ישעיה יז, ה', 'Isaiah 17:5')])
        self.assertEqual(self.printed('זש"ה [ישעיה יז, ה] אמרו'), [('ישעיה יז, ה', 'Isaiah 17:5')])
        self.assertEqual(self.printed('ונאמר להלן (ישעיה יז, ה) מה'), [('ישעיה יז, ה', 'Isaiah 17:5')])
        self.assertEqual(self.printed('וכן פירש רש"י לעיל (ישעיה יז, ה).'), [])
        self.assertEqual(self.printed('במדרש שוחר טוב [תהלים סימן צ"ב], בכל המוספין'), [])

    def test_a_work_known_by_its_two_words(self):
        def named(_linker, words, _tractate=None):
            return words in (['העמק', 'דבר'], ['דברי', 'הימים'])
        with mock.patch.object(lb, 'clause_names_a_work', side_effect=named):
            self.check(self.printed, (
                ('וכתב העמק דבר [ישעיה יז, ה].', []),
                ('והיה כאסף קציר קמה וגו\' העמק דבר (ישעיה יז, ה).', []),
                ('עיין דברי הימים (דברי הימים א יא, כג)', [('דברי הימים א יא, כג', 'I Chronicles 11:23')]),
            ))

    def test_a_work_of_the_shared_names(self):
        self.check(self.printed, (
            ('ועיין במנחת שי (ישעיה יז, ה).', []),
            ('ועיין עבד המלך לעיל (ישעיה יז, ה).', []),
            ('ובבית הלוי עה"ת (ישעיה יז, ה).', []),
            ('ועיין בתורה תמימה (ישעיה יז, ה).', []),
            ('וכי אין לנו תורה תמימה (עפ"י ישעיה יז, ה).', [('ישעיה יז, ה', 'Isaiah 17:5')]),
            ('בניו יקראו על שבט הלוי (ישעיה יז, ה).', [('ישעיה יז, ה', 'Isaiah 17:5')]),
        ))
        self.check(self.named, (
            ('ועיין מנחת שי בישעיה (יז, ה).', []),
            ('יבואו מקראי קודש בישעיה (יז, ה).', [('בישעיה (יז, ה)', 'Isaiah 17:5')]),
            ('כמ"ש רמב"ם ריש פ"א שם וכמ"ש בישעיה (יז, ה).', [('בישעיה (יז, ה)', 'Isaiah 17:5')]),
            ('ועיין בישעיה (יז, ה).', [('בישעיה (יז, ה)', 'Isaiah 17:5')]),
        ))

    def test_a_portion_and_its_verse(self):
        self.check(self.printed, (
            ('כתיב (וישב ל"ז ב\') אלה תולדות יעקב', [('וישב ל"ז ב\'', 'Genesis 37:2')]),
            ('ועיין (וישב ל"ז ב\')', []),
            ('כתיב (וישב א\' כ\')', []),  # not in the portion
            ('במדרש (וישב ל"ז ב\')', []),
        ))

    def test_the_book_before_the_bracket(self):
        self.check(self.named, (
            ('כדכתיב בישעיה (יז, ה) והיה', [('בישעיה (יז, ה)', 'Isaiah 17:5')]),
            ('במשלי [כה, יד]', [('במשלי [כה, יד]', 'Proverbs 25:14')]),
            ('במשלי <small>[כ״ה, י״ד]</small>', [('במשלי <small>[כ״ה, י״ד]', 'Proverbs 25:14')]),
            ('ובמלכים (א\' ז\' נ\') ואת', [('ובמלכים (א\' ז\' נ\')', 'I Kings 7:50')]),
            ('עיין ישעיה (י, ו; יז, ה)', [('ישעיה (י, ו', 'Isaiah 10:6'), ('יז, ה', 'Isaiah 17:5')]),
            ('רד"ק ישעיה (יז, ה)', []),
            ('ורש"י בישעיה (יז, ה)', []),
            ('במדרש ישעיה (יז, ה)', []),
            ('בישעיה (יז עד פסוק ה)', []),  # "until", not 74
            ('ובהיכל דישעיה (יז ה) ד"ה ההוא נהורא', []),
            ('בישעיה (יז, ה), ד"ה (ב\' א\')', [('בישעיה (יז, ה)', 'Isaiah 17:5')]),
            ('בישעיה (יז)', []),  # may be a note's number
            ('בישעיה (יז, ה וצ"ע)', []),
            ('בישעיה הנביא (יז, ה)', []),
            ('ממשפטים (טו, א)', []),
            # Pages of the Zohar under the names of the portions they are on.
            ('ר"פ בחקתי (קי"ב סע"א) שמות (כ"א ב\')', []),
            ('שמות (כ"א ב\') חקת (קפ"א ע"ב)', []),
            ('נאמר שמות (כ"א ב\') כי תקנה עבד עברי', [('שמות (כ"א ב\')', 'Exodus 21:2')]),
        ))

    def test_taken_spans_and_the_missing_library(self):
        text = 'כדכתיב (ישעיה יז, ה) והיה'
        self.assertEqual(lb.printed_address_citations(text, [(8, 18)], Ref), [])
        text = 'כדכתיב בישעיה (יז, ה) והיה'
        self.assertEqual(lb.tanakh_name_before_citations(text, [(8, 18)], Ref), [])
        self.assertEqual(lb.tanakh_name_before_citations(text, (), None), [])
        with mock.patch.object(lb, '_tanakh_skeleton_index', side_effect=ModuleNotFoundError):
            self.assertEqual(self.printed('(ישעיה יז, ה)'), [])

    def test_a_recurring_heading(self):
        ref = Ref('Isaiah 17:5')

        def linked(label, text, found=None):
            at = text.index('ישעיה')
            with mock.patch.object(lb, 'labeled_commentary_ref', return_value=found):
                return lb._pa_tanakh_under_heading(label, ref, text, at, text.index(')'), Ref)
        closing = 'לשון אסיפה. (ישעיה יז, ה)'
        self.assertIsNone(linked('רד"ק', closing, False))
        self.assertEqual(linked('רד"ק', closing, 'segment'), 'segment')
        for label in ('מדרש רבה', 'זהר', 'עקדה', 'תורה תמימה'):  # the place is the work's own
            self.assertIsNone(linked(label, closing))
            self.assertIsNone(linked(label, 'לשון אסיפה... <small>(ישעיה יז, ה)</small>.'))
            self.assertIs(linked(label, 'והיה כאסף קציר (ישעיה יז, ה).'), ref)
            self.assertIs(linked(label, 'אמר. (ישעיה יז, ה) והיה כאסף'), ref)
        for label in (None, 'פסוק ב', 'סימן יא', 'כ"ג', 'יד'):
            self.assertIs(linked(label, closing), ref)

    def test_an_ibid_under_a_heading_is_the_works_own_page(self):
        """What a "שם" of several works settles on is still the work of its heading (last_cited_ibid_ref)."""
        text = 'כדכתיב (ישעיה יז, ה) והיה כאסף, ועוד (שם) דבר'
        cits = [citation(text, 'ישעיה יז, ה', [('NAMED', 'ישעיה'), ('NUMBERED', 'יז'), ('NUMBERED', 'ה')], [Ref('Isaiah 17:5')]), citation(text, 'שם', [('IBID', 'שם')], [Ref('Isaiah 17:5'), Ref('Genesis 1:20')])]
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=cits)])
        mock.patch.object(lb.IbidContext, 'resolve', lambda self, linker, invoke: invoke()).start()
        context, seen = lb.IbidContext(), []
        for found, expected in ((lambda ref: ref, ['Isaiah 17:5']), (lambda ref: Ref('Isaiah 17:6'), ['Isaiah 17:6']), (lambda ref: None, [])):
            def under(label, ref, content, start, end, _):
                seen.append((ref.normal(), content[start:end]))
                return found(ref)
            with self.subTest(expected=expected), mock.patch.object(lb, 'last_cited_ibid_ref', lambda *_: Ref('Isaiah 17:5')), \
                    mock.patch.object(lb, 'quoted_daf_candidate', lambda *_: None), \
                    mock.patch.object(lb, 'printed_ibid_citations', lambda *_, **_k: ([], [], None)), \
                    mock.patch.object(lb, '_pa_tanakh_under_heading', under):
                records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'אחיעזר חלק ג'), [(5, text, None)],
                                           lambda *_: None, context_ref_factory=Ref, ibid_context=context)[0]
                self.assertEqual([record.target_ref for record in records if text[record.start:record.end] == 'שם'], expected)
        self.assertEqual(seen, [('Isaiah 17:5', 'שם')] * 3)

    def read_on(self, text, *cits, context=None):
        """The targets of the citations given, each (anchor, parts, targets), in one line."""
        mock.patch.object(lb.IbidContext, 'resolve', lambda self, linker, invoke: invoke()).start()
        mock.patch.object(lb, 'printed_ibid_citations', lambda *_, **_k: ([], [], None)).start()
        linker = NS(bulk_link=lambda *_a, **_k: [NS(resolved_refs=[citation(text, anchor, parts, [Ref(ref) for ref in refs]) for anchor, parts, refs in cits])])
        records = lb.process_batch(linker, lb.BookKey('DictaToOtzaria', 'אחיעזר חלק ג'), [(5, text, None)], lambda *_: None,
                                   context_ref_factory=Ref, ibid_context=context or lb.IbidContext())[0]
        return [(text[record.start:record.end], record.target_ref) for record in records]

    def test_the_next_number_of_a_list_that_goes_on_from_several_books(self):
        """"(הושע יב ג ויג)", where the "שם" that the NER hears in "ויג" may go on from three books."""
        first = ('ויקרא כו, כג', [('NAMED', 'ויקרא'), ('NUMBERED', 'כו'), ('NUMBERED', 'כג')], ['Leviticus 26:23'])
        for word, expected in (('וכה', [('וכה', 'Leviticus 26:25')]), ('וכט', [])):  # the toy chapter has no verse 29
            with self.subTest(word=word), mock.patch.object(lb, 'last_cited_ibid_ref', lambda *_: Ref('Leviticus 26:23')), \
                    mock.patch.object(lb, 'quoted_daf_candidate', lambda *_: None):
                found = self.read_on(f'כדכתיב (ויקרא כו, כג {word}) בזה', first, (word, [('IBID', word)], ['Leviticus 26:23', 'Genesis 1:20']))
                self.assertEqual(found, [('ויקרא כו, כג', 'Leviticus 26:23'), *expected])

    def test_the_verse_before_a_list_again(self):
        """"(שם שם כ וכב) ... (שם שם כ)": 28:20 again, and not the 28:22 that the list went on to."""
        for parts, anchor, expected in (([('IBID', 'שם'), ('IBID', 'שם'), ('NUMBERED', 'ה')], 'שם שם ה', 'Isaiah 17:5'), ([('IBID', 'שם')], 'שם', 'Isaiah 17:7')):
            context = lb.IbidContext()
            context.misread_place = Ref('Isaiah 17:5'), Ref('Isaiah 17:7')
            with self.subTest(anchor=anchor), mock.patch.object(lb, 'resolved_biblical_ibid_is_supported', lambda *_: True):
                self.assertEqual(self.read_on(f'ועוד ({anchor}) דבר', (anchor, parts, ['Isaiah 17:5']), context=context), [(anchor, expected)])

    def test_through_process_batch(self):
        self.assertEqual(self.batch('כדכתיב (ישעיה יז, ה) והיה, ובישעיה (י, ו) בגוי חנף'),
                         [('ישעיה יז, ה', 'Isaiah 17:5'), ('ובישעיה (י, ו)', 'Isaiah 10:6')])
        # Offsets count UTF-16 units.
        self.assertEqual(self.batch('\U0001F4D6 כדכתיב (ישעיה יז, ה) ובישעיה (י, ו)'),
                         [('ישעיה יז, ה', 'Isaiah 17:5'), ('ובישעיה (י, ו)', 'Isaiah 10:6')])
        # What the model resolved keeps its link.
        self.assertEqual(self.batch('כדכתיב בישעיה (יז, ה)', [
            ('בישעיה (יז, ה)', [('NAMED', 'ישעיה'), ('NUMBERED', 'יז'), ('NUMBERED', 'ה')], ['Isaiah 17:5'])]),
            [('בישעיה (יז, ה)', 'Isaiah 17:5')])

    def test_the_book_before_the_bracket_governs_the_models_numbers(self):
        """"בישעיה (י, ו)", of which the model tagged "(י, ו)" and the resolver read it in the book cited last."""
        mock.patch.object(lb, '_qe_target', lambda ref: lb._QuoteTarget(
            [(key, lb.hebrew_quote_words(VERSES[key])) for key in ref.keys()])).start()

        def cited(anchor, *refs, sham=()):
            numbers = [('NUMBERED', number) for number in re.findall('[א-ת]+', anchor) if number not in sham]
            return anchor, [*(('IBID', word) for word in sham), *numbers], list(refs)
        here = [('בישעיה (י, ו)', 'Isaiah 10:6')]
        for text, refs, expected in (
                ('כמבואר בישעיה (י, ו) ועיין', ['I Kings 8:12'], here),
                ('כמבואר בישעיה (י, ו) בגוי חנף אשלחנו', ['Proverbs 25:10'], here),
                ('כמבואר בישעיה (י, ו) ועיין', ['Genesis 1:20', 'I Kings 8:12'], here),  # the resolver could not choose
                ('כמבואר בישעיה (י, ו) ועיין', ['Isaiah 17:6'], [('(י, ו)', 'Isaiah 17:6')]),  # the same book
                ('כמבואר בישעיה (י, ו) מזמור שיר ליום השבת', ['Psalms 92:1'], [('(י, ו)', 'Psalms 92:1')]),
                ('כמבואר בסימן (י, ו) ועיין', ['I Kings 8:12'], [('(י, ו)', 'I Kings 8:12')])):
            with self.subTest(text=text, refs=refs):
                self.assertEqual(self.batch(text, [cited('(י, ו)', *refs)]), expected)
        self.assertEqual(self.batch('כמבואר בישעיה (יז, ה; י, ו) דבר', [
            cited('(יז, ה', 'Judges 17:8'), cited('י, ו)', 'I Kings 8:12')]),
            [('בישעיה (יז, ה', 'Isaiah 17:5'), ('י, ו', 'Isaiah 10:6')])
        # The next "שם" goes on from the printed book, whether the resolver left it or read it in the refuted one.
        text, first = 'כמבואר בישעיה (יז, ה) דבר, ועוד (שם ז) דבר', cited('(יז, ה)', 'Judges 17:8')
        self.assertEqual(self.batch(text, [first]), [('בישעיה (יז, ה)', 'Isaiah 17:5'), ('שם ז', 'Isaiah 17:7')])
        self.assertEqual(self.batch(text, [first, cited('(שם ז)', 'Judges 17:7', sham=['שם'])]),
                         [('בישעיה (יז, ה)', 'Isaiah 17:5'), ('(שם ז)', 'Isaiah 17:7')])

    def test_a_run_after_a_verse_is_of_verses_or_of_chapters(self):
        """"(ויקרא כו, כג; שם כה-כז)": verses 26:25-27, or a run of chapters: the quoted words choose."""
        first = ('ויקרא כו, כג', 'Leviticus 26:23')
        for item in ('שם כה-כז', 'כה-כז'):
            with self.subTest(item=item):
                self.assertEqual(self.printed(f'(ויקרא כו, כג; {item}) והבאתי עליכם חרב נקמת'), [first, (item, 'Leviticus 26:25-27')])
                self.assertEqual(self.printed(f'(ויקרא כו, כג; {item}) אך כל חרם אשר יחרם'), [first, (item, 'Leviticus 25-27')])
                self.assertEqual(self.printed(f'(ויקרא כו, כג; {item}) דבר אחר'), [first])
        # Chapter 26 has no verse 21 here: a run of chapters, as in a first address.
        self.assertEqual(self.printed('(ויקרא כו, כג; שם כא-כו) דבר'), [first, ('שם כא-כו', 'Leviticus 21-26')])

    def test_an_abbreviated_deuteronomy_is_not_genesis(self):
        """"ודבר' (י, ז)" is no "וד" before "בר'"."""
        self.assertEqual(self.named("כמבואר ודבר' (א, כ) ויאמר"), [])
        self.assertEqual(self.printed("(ודבר' א, כ)"), [])
        self.assertEqual(self.named("כמבואר ובבר' (א, כ) ויאמר"), [("ובבר' (א, כ)", 'Genesis 1:20')])
        self.assertEqual(self.printed("(ודבר' כב, ב)"), [("ודבר' כב, ב", 'Deuteronomy 22:2')])

    def test_an_address_that_ends_in_an_entity(self):
        self.assertEqual(self.named('בישעיה (י&#39; ו&#39;; י&#34;ז ה&#39;)'),
                         [('בישעיה (י&#39; ו&#39;', 'Isaiah 10:6'), ('י&#34;ז ה&#39;', 'Isaiah 17:5')])


if __name__ == '__main__':
    unittest.main()
