"""LinkerToOtzaria#49: a full address in running text is read like the bracketed one."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import link_books as lb  # noqa: E402

BOOKS = (('Bava Kamma', ('בבא קמא', 'ב"ק')), ('Zevachim', ('זבחים',)))


def sites(line):
    return [(line[start:end], title, daf, side) for start, end, title, daf, side, _ in
            lb.paren_daf_sites(line, BOOKS, lambda title, daf: daf < 180, running=True)]


class RunningDafTest(unittest.TestCase):
    def test_a_printed_daf_after_its_tractate(self):
        self.assertEqual(sites('וראיה לזה מבבא קמא דף כ"ז ממ"ד'),
                         [('מבבא קמא דף כ"ז', 'Bava Kamma', 27, None)])
        self.assertEqual(sites('מסוגיא דזבחים דף ע\' ע"ב שאמרו'),
                         [('דזבחים דף ע\' ע"ב', 'Zevachim', 70, 'ב')])

    def test_no_page_word_or_no_page(self):
        for line in ('בבבא קמא דף אחד', 'בבא קמא דיני ממונות', 'זבחים הרבה דף'):
            self.assertEqual(sites(line), [], line)

    def test_without_the_page_word_only_a_quotation_proves_it(self):
        for line, daf, side in (('מסכת בבא קמא כ"ז דינים', 27, None), ("בזבחים ט' דבר", 9, None), ('בזבחים לא ע"א', 31, 'א'),
                                ("בזבחים י\"ב ב' דבר", 12, 'ב'), ('בזבחים כ"ז. דבר', 27, 'א')):
            found = lb.paren_daf_sites(line, BOOKS, lambda title, daf: daf < 180, running=True)
            self.assertEqual([(site[3], site[4], site[5][3]) for site in found], [(daf, side, 'quote')], line)
        for line in ('זבחים לא נאכלין', 'זבחים של ציבור', 'זבחים לא.'):
            self.assertEqual(sites(line), [], line)

    def test_a_printed_amud_proves_the_page(self):
        """"ש"ס ערוך כתובות ק"ו ע"א", "זבחים ק"ט ב'": no chapter; "בזבחים לא ע"א נאמן" may be one witness."""
        for line, daf, side in (('בזבחים ל"ז ע"ב', 37, 'ב'), ('בזבחים ט\' ע"א דבר', 9, 'א'), ('בזבחים נ ע"א, דבר', 50, 'א'),
                                ('בזבחים לא ע"ב', 31, 'ב'), ("זבחים ק\"ט ב' דבר", 109, 'ב'), ('זבחים ל"א, א. דבר', 31, 'א')):
            found = lb.paren_daf_sites(line, BOOKS, lambda title, daf: daf < 180, running=True)
            self.assertEqual([(site[3], site[4], site[5][3]) for site in found], [(daf, side, False)], line)

    def test_the_first_letter_of_the_next_word_is_no_amud(self):
        """"גיטין מ"ח, א"כ שפיר", "דף מ"ח, א"כ": the amud is not printed."""
        for line in ('זבחים מ"ח, א"כ שפיר', 'זבחים דף מ"ח, א"כ שפיר', "זבחים דף מ\"ח, אם כן", "זבחים דף מ\"ח א'כ"):
            self.assertEqual([found[2:] for found in sites(line)], [(48, None)], line)

    def test_a_number_that_counts_what_follows_is_no_page(self):
        """"לריבועה של סוכה ד' אמות", "ומשך סוכה ז' טפחים", "נזיר ל' יום": the words are on that page too."""
        for line in ("לריבועה של זבחים ד' אמות", "ומשך זבחים ז' טפחים", "זבחים ג' חדשים", "זבחים ל' יום", 'זבחים י"ב שעות'):
            self.assertEqual(sites(line), [], line)
        for line in ('זבחים י"ב ב\' אמות', 'זבחים דף ז\' טפחים', "זבחים ז' יום הכפורים", "זבחים ז' ימיו"):
            self.assertEqual(len(sites(line)), 1, line)

    def test_a_tractate_that_looks_like_a_number_does_not_hide_the_address_after_it(self):
        """"גבי ע"ז בע"ז דף י"ט": "ע"ז בע"ז" is no address."""
        books = (*BOOKS, ('Avodah Zarah', ('עבודה זרה', 'ע"ז')))
        for line in ('גבי ע"ז בע"ז דף י"ט דשכרו', 'גבי ע"ז בע"ז י"ט דשכרו', 'גבי ע״ז ע״ז י״ט דשכרו'):
            found = lb.paren_daf_sites(line, books, lambda title, daf: daf < 77, running=True)
            self.assertEqual([(site[2], site[3]) for site in found], [('Avodah Zarah', 19)], line)
        self.assertEqual(lb.paren_daf_sites('גבי ע"ז בע"ז י"ט דשכרו', (), lambda title, daf: True, running=True), [])

    def test_an_address_in_brackets_is_read_once(self):
        for line in ('אמרו (בבא קמא דף כ"ז) שם', 'אמרו [ראה מבבא קמא דף כ"ז] שם', 'אמרו (בבא קמא דף כ"ז'):
            self.assertLessEqual(len(sites(line)), 1, line)

    def test_the_history_bookkeeping_does_not_see_it(self):
        self.assertEqual(lb.paren_daf_sites('מבבא קמא דף כ"ז', BOOKS, lambda title, daf: True), [])


if __name__ == '__main__':
    unittest.main()
