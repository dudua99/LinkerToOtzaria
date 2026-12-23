"""No regular expression of the engine may take exponential time: one such line would stop a whole run."""
import random
import re
import signal
import time
import unittest

from test_recovery_evidence import lb

UNITS = ('א', 'אב ', 'וְאָמַר ', 'וְ', 'ד"ה ', 'פ"ב ', 'שם ', 'דף י ', "ב' ", '(', '(א) ', '[א] ', '<b>', '</b>', '<b>א</b> ',
         '<i class="footnote">', '<sup class="footnote-marker">1</sup>', '&lrm;', '&quot;', '\u200f', ' ', ', ', '; ', '. ', '-',
         '"', "'", 'א"', "א'", 'רש"י ', 'שבת לא ע"א ', 'תהלים ה, ז ', '1:2 ', 'ירושלמי ברכות פ"ב ')
OPENINGS = ('', '(', '[', 'שבת (', '<i class="footnote">')
ENDINGS = ('', '<', 'ת!', ')', '(', ']')


def patterns():
    for name, value in vars(lb).items():
        for at, one in enumerate(value if isinstance(value, (tuple, list)) else (value,)):
            for part in one if isinstance(one, tuple) else (one,):
                if isinstance(part, re.Pattern):
                    yield f'{name}[{at}]', part


class TooSlow(Exception):
    pass


def slow(regex, texts, seconds):
    """The first of ``texts`` that ``regex`` does not finish in ``seconds``, or None."""
    def stop(*_):
        raise TooSlow
    before = signal.signal(signal.SIGALRM, stop)
    text = None
    try:
        for text in texts:
            signal.setitimer(signal.ITIMER_REAL, seconds)
            for _ in regex.finditer(text):
                pass
        return None
    except TooSlow:
        return text
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


@unittest.skipUnless(hasattr(signal, 'setitimer'), 'needs a POSIX timer')
class RegexTimeTest(unittest.TestCase):
    def test_every_pattern_is_fast_on_repeated_text(self):
        rng = random.Random(1)
        texts = ['(' + 'וְאָמַר ' * 20 + '<br>', '(' + '&lrm;' * 30 + '<br>']
        for _ in range(350):
            core = ''.join(rng.choice(UNITS) for _ in range(rng.randint(1, 3)))
            texts.append(rng.choice(OPENINGS) + (core * 150)[:rng.choice((90, 150))] + rng.choice(ENDINGS))
        for name, regex in patterns():
            self.assertIsNone(slow(regex, texts, 2), name)

    def test_the_check_sees_exponential_time(self):
        self.assertIsNotNone(slow(re.compile(r'\((?:[^)]|א+)*\)'), ['(' + 'א' * 60], .2))

    def test_a_bracket_of_vowelled_words_that_never_closes(self):
        start = time.perf_counter()
        lb._paren_daf_letters('(' + 'וְאָמַר ' * 5000 + '<br>')
        self.assertLess(time.perf_counter() - start, 2)


if __name__ == '__main__':
    unittest.main()
