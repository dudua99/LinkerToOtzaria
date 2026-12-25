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
        for line in ('מסכת בבא קמא כ"ז דינים', 'בבבא קמא דף אחד', 'בבא קמא דיני ממונות', 'זבחים הרבה דף'):
            self.assertEqual(sites(line), [], line)

    def test_the_history_bookkeeping_does_not_see_it(self):
        self.assertEqual(lb.paren_daf_sites('מבבא קמא דף כ"ז', BOOKS, lambda title, daf: True), [])


if __name__ == '__main__':
    unittest.main()
