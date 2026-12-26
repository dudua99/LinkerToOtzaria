"""Rules every printed address must obey, checked on generated books.

An example in a test closes that example only. Here random books are assembled from addresses whose
place is known, each printed in one of the many forms writers use, between neutral words, headings
and references that cannot be placed; and a resolver that, on each address, finds nothing, fails with
the word before the bracket glued to it, reads it rightly, adds another number to it, or reads it in the
work it saw last. Some addresses leave the tractate to the words around them, and some books are on one
tractate, whose pages they cite bare. The production path must satisfy, on each book:

- place: a link on an address is to that address, and nothing else on the page is linked; so a linked
  "שם" is the last address printed before it. Where that is a reference nobody placed, or stands before a
  heading, no rule links it, and after such a reference the resolver's link on a "(שם)" alone falls too; what the
  resolver links across a heading is not generated here;
- recall: an address printed in full is linked, whatever the resolver made of it;
- form: brackets, quotation marks, tags, niqqud and characters outside the BMP change no target;
- company: an address is read the same alone, in a list and between other lines;
- tags: what a tag's attribute says is not printed: it is never linked, and changes no other link;
- corrections: "(old) [new]" is the new address alone;
- transport: batch cuts and checkpoints change nothing;
- incremental: after an edit, the planned relink gives the links of the full one.

LINKER_RULE_BOOKS raises the number of generated books, and LINKER_RULE_SEED moves them, so several
processes can search different books.
"""
import collections
import contextlib
import functools
import itertools
import json
import os
import random
import re
import sys
import types
import unittest
from unittest import mock

from test_recovery_evidence import NS, citation, lb  # sets the import path
import line_baseline as baseline

BOOKS = int(os.environ.get('LINKER_RULE_BOOKS', '450'))
COSTLY = 3  # a test that links each book many times takes one of so many
SEED = int(os.environ.get('LINKER_RULE_SEED', '0'))
BOOK = lb.BookKey('DictaToOtzaria', 'ספר')

PAGES = {'Berakhot': 64, 'Shabbat': 157, 'Eruvin': 105, 'Yevamot': 122, 'Ketubot': 112, 'Sotah': 49, 'Bava Metzia': 119}
CHAPTERS = {'Mishnah Berakhot': 9, 'Mishnah Shabbat': 24, 'Mishnah Ketubot': 13, 'Mishnah Sotah': 9, 'Mishnah Kelim': 30,
            'Mishnah Terumot': 11, 'Mishnah Tamid': 7, 'Mishnah Negaim': 14, 'Pirkei Avot': 6}
CHAPTERS.update({f'{work} {title}': count for work in ('Jerusalem Talmud', 'Tosefta')
                 for title, count in (('Berakhot', 9), ('Shabbat', 24), ('Ketubot', 13), ('Sotah', 9))})
CHAPTERS.update({title: chapters for title, (chapters, _) in lb._PA_TANAKH_BOOKS.items()})
CHAPTERS.update({'Mishneh Torah, Repentance': 10, 'Mishneh Torah, Prayer and the Priestly Blessing': 15,
                 'Shulchan Arukh, Orach Chayim': 697, 'Shulchan Arukh, Yoreh De\'ah': 403})
LAST = 12  # units in every chapter: a verse, a mishnah, a halakhah, a se'if
LETTERS = 'אבגדהזחטיכלמנסעפצקשת'  # no ר: six random letters spelled "מבמדרש", which names a work


class InputError(Exception):
    pass


InputError.__module__ = 'sefaria.system.exceptions'


SHARED = {}  # {unit: its text}, where a test has two units hold one phrase


def words(unit):
    """The text of one unit: words no other unit has."""
    return SHARED.get(unit) or own_words(unit)


@functools.lru_cache(maxsize=None)
def own_words(unit):
    rng = random.Random(unit)
    return ' '.join(''.join(rng.choice(LETTERS) for _ in range(6)) for _ in range(8))


@functools.lru_cache(maxsize=None)
def index_of(title):
    top = ('Talmud', 'Bavli', 'Seder Nashim') if title in PAGES else ('Tanakh', 'Prophets') if title in lb._PA_TANAKH_BOOKS else (
        ('Halakhah',) if ', ' in title else (title.split()[0].replace('Pirkei', 'Mishnah'),))
    base = title.partition(' on ')[2]
    return NS(title=title, categories=list(top), dependence='Commentary' if base else None,
              base_text_titles=[base] if base else [], alt_structs=None)


class Ref:
    """A page, a chapter, a unit of one, or a range of them."""

    def __init__(self, text):
        title, _, place = (text, '', '') if text in PAGES or text in CHAPTERS else text.rpartition(' ')
        self.title, self.paged = title, title in PAGES
        if not self.paged and title not in CHAPTERS:
            raise InputError(text)
        if not place:  # the whole work
            self.index, self.text_, self.sections, self.toSections = index_of(title), text, [], []
            return
        first, dash, last = place.partition('-')
        self.sections, self.toSections = self.address(first, text)
        if dash:
            if ':' in first and ':' not in last:
                last = f"{first.split(':')[0]}:{last}"
            self.toSections = self.address(last, text)[1]
        if len(self.sections) != len(self.toSections) or self.sections > self.toSections:
            raise InputError(text)
        self.index, self.text_ = index_of(title), text
        self.index_node = NS(sectionNames=['Daf', 'Line'] if self.paged else ['Chapter', 'Verse'],
                             addressTypes=['Talmud', 'Integer'] if self.paged else ['Perek', 'Pasuk'])

    def address(self, place, text):
        if self.paged:
            match = re.fullmatch(r'(\d+)([ab]?)(?::(\d+))?', place)
            if match is None or not 2 <= int(match[1]) <= PAGES[self.title] or match[3] and not match[2]:
                raise InputError(text)
            low = 2 * int(match[1]) - 1
            unit = [int(match[3])] if match[3] else []
            if unit and unit[0] > 1:
                raise InputError(text)
            return [low + (match[2] == 'b')] + unit, [low + (match[2] != 'a')] + unit
        numbers = [int(n) for n in place.split(':')] if re.fullmatch(r'\d+(?::\d+)?', place) else [0]
        if not 1 <= numbers[0] <= CHAPTERS[self.title] or numbers[1:] and not 1 <= numbers[1] <= LAST:
            raise InputError(text)
        return numbers, numbers

    def units(self):
        if self.paged:
            return [f"{self.title} {(n + 1) // 2}{'a' if n % 2 else 'b'}:1"
                    for n in range(self.sections[0], self.toSections[0] + 1)]
        return [f'{self.title} {chapter}:{unit}' for chapter in range(self.sections[0], self.toSections[0] + 1)
                for unit in range(1, LAST + 1)
                if len(self.sections) == 1 or self.sections <= [chapter, unit] <= self.toSections]

    def normal(self):
        return self.text_

    def is_empty(self):
        return False

    def is_range(self):
        return self.sections != self.toSections

    def is_talmud(self):
        return self.paged

    def all_segment_refs(self):
        return [Ref(unit) for unit in self.units()]

    def starting_ref(self):
        return Ref(self.units()[0])

    def ending_ref(self):
        return Ref(self.units()[-1])

    def split_spanning_ref(self):
        if self.paged:
            return [Ref(unit[:-2]) for unit in self.units()]
        return [self] if len(self.sections) > 1 else [
            Ref(f'{self.title} {n}') for n in range(self.sections[0], self.toSections[0] + 1)]

    def top_section_ref(self):
        return Ref(self.units()[0].rsplit(':', 1)[0])

    def text(self, _lang='he'):
        if not self.sections:
            held = [[], [], *([words(f'{self.title} {page}{side}:1')] for page in range(2, PAGES[self.title] + 1) for side in 'ab')
                    ] if self.paged else [[words(f'{self.title} {chapter}:{unit}') for unit in range(1, LAST + 1)]
                                          for chapter in range(1, CHAPTERS[self.title] + 1)]
            return NS(text=held, as_string=lambda: ' '.join(map(' '.join, held)))
        held = [words(unit) for unit in self.units()]
        return NS(text=held if len(held) > 1 or len(self.sections) < 2 else held[0], as_string=lambda: ' '.join(held))

    def contains(self, other):
        return self.title == other.title and set(other.units()) <= set(self.units())

    def overlaps(self, other):
        return self.title == other.title and bool(set(other.units()) & set(self.units()))

    def to(self, other):
        return Ref(f"{self.text_}-{other.text_.rpartition(' ')[2]}")

    def __eq__(self, other):
        return isinstance(other, Ref) and other.text_ == self.text_

    def __hash__(self):
        return hash(self.text_)


@functools.lru_cache(maxsize=None)
def ref_factory(text):
    return Ref(text)


def within(target, place):
    """Is the link ``target`` the printed ``place``, or a part of it its quotation picked?

    Of a work whose editions number the units differently, the chapter will do."""
    place, target = ref_factory(place), ref_factory(target)
    return place.contains(target) or (
        place.title.startswith(('Tosefta ', 'Pirkei Avot')) and target.contains(place) and not target.is_range())


Address = collections.namedtuple('Address', 'title first second')
Address.__doc__ = """A page and its side (0, 'a', 'b'), or a chapter and a unit (0: none)."""


def normal(address):
    title, first, second = address
    return f"{title} {first}{second or ''}" if title in PAGES else f'{title} {first}:{second}' if second else f'{title} {first}'


def numeral(number, rng=None, *, bare=False):
    """17 -> 'י"ז' or 'יז'; a single letter sometimes with its geresh."""
    letters = spell(number)
    if bare or rng is not None and rng.random() < .35:
        return letters
    return letters[:-1] + '"' + letters[-1] if len(letters) > 1 else letters + "'"


def spell(number):
    out = ''
    for value, letter in ((400, 'ת'), (300, 'ש'), (200, 'ר'), (100, 'ק')):
        while number >= value:
            out, number = out + letter, number - value
    if number in (15, 16):
        return out + ('טו' if number == 15 else 'טז')
    if number >= 10:
        out, number = out + 'יכלמנסעפצ'[number // 10 - 1], number % 10
    return out + ('אבגדהוזחט'[number - 1] if number else '')


# title: its printed names. The first is the full one.
NAMES = {
    'Berakhot': ('ברכות',), 'Shabbat': ('שבת',), 'Eruvin': ('עירובין',), 'Yevamot': ('יבמות',), 'Ketubot': ('כתובות',),
    'Sotah': ('סוטה',), 'Bava Metzia': ('בבא מציעא', 'ב"מ'),
    'Genesis': ('בראשית',), 'Exodus': ('שמות',), 'Leviticus': ('ויקרא',), 'Deuteronomy': ('דברים',), 'Isaiah': ('ישעיה', 'ישעיהו'),
    'Psalms': ('תהלים', 'תהילים'), 'Proverbs': ('משלי',), 'I Samuel': ('שמואל א', 'ש"א'), 'II Kings': ('מלכים ב', 'מ"ב'),
    'Nehemiah': ('נחמיה',), 'Micah': ('מיכה',),
    'Mishnah Berakhot': ('ברכות',), 'Mishnah Ketubot': ('כתובות',), 'Mishnah Sotah': ('סוטה',), 'Mishnah Kelim': ('כלים',),
    'Mishnah Terumot': ('תרומות',), 'Mishnah Negaim': ('נגעים',), 'Pirkei Avot': ('אבות',),
    'Jerusalem Talmud Berakhot': ('ירושלמי ברכות',), 'Jerusalem Talmud Ketubot': ('ירושלמי כתובות',),
    'Tosefta Sotah': ('תוספתא סוטה',), 'Tosefta Ketubot': ('תוספתא כתובות',),
    'Shulchan Arukh, Orach Chayim': ('שו"ע או"ח', 'שולחן ערוך אורח חיים'), "Shulchan Arukh, Yoreh De'ah": ('שו"ע יו"ד',),
}
FAMILY = {title: ('page' if title in PAGES else 'verse' if title in lb._PA_TANAKH_BOOKS else
                  'halakhah' if title.startswith(('Jerusalem', 'Tosefta')) else 'seif' if ', ' in title else 'mishnah')
          for title in NAMES}


TRACTATES = {name: title.removeprefix('Mishnah ').removeprefix('Pirkei ') for title, names in NAMES.items()
             if title in PAGES or title.startswith(('Mishnah ', 'Pirkei ')) for name in names}


def page_forms(first, second, rng):
    number, bare = numeral(first), numeral(first, bare=True)
    if not second:
        return [f'דף {number}', f'דף {bare}']
    side, dot = 'א' if second == 'a' else 'ב', '.' if second == 'a' else ':'
    return [f'דף {number} ע"{side}', f'{number} ע"{side}', f'{bare} ע"{side}', f'דף {bare}{dot}', f'{bare}{dot}',
            f'דף {number}, ע"{side}', f'דף {bare} עמוד {side}', f"{bare} ע''{side}", f'{bare} ע״{side}']


def place_forms(address, rng):
    """The address without its book, as printed: [text]."""
    title, first, second = address
    a, b = numeral(first), numeral(second) if second and title not in PAGES else ''
    bare = functools.partial(numeral, bare=True)
    kind = FAMILY[title]
    if kind == 'page':
        return page_forms(first, second, rng)
    if kind == 'verse':
        return ([f'פרק {a} פסוק {b}', f'{bare(first)}, {bare(second)}', f'{bare(first)} {bare(second)}', f'{a} {b}',
                 f'{bare(first)}, פסוק {bare(second)}', f'{bare(first)}:{bare(second)}'] if second else [f'פרק {a}', f'פרק {bare(first)}'])
    perek = f'פ"{bare(first)}' if first < 10 else f'פרק {a}'
    if kind == 'mishnah':
        return [f'{perek} מ"{bare(second)}' if second < 10 else f'{perek} משנה {b}', f'פרק {a} משנה {b}'] if second else [perek]
    if kind == 'halakhah':
        return [f'{perek} ה"{bare(second)}' if second < 10 else f'{perek} הלכה {b}', f'פרק {a} הלכה {b}'] if second else [perek]
    return ([f"סי' {a} סעי' {b}", f'סימן {a} סעיף {b}', f"סי' {bare(first)} ס\"{bare(second)}" if second < 10 else f"סי' {a} סעיף {b}"]
            if second else [f"סי' {a}", f'סימן {a}'])


def random_address(rng, title=None):
    title = title or rng.choice(list(NAMES))
    if title in PAGES:
        return Address(title, rng.randint(2, PAGES[title]), rng.choice(('a', 'b', 'b', 'a', 0)))
    top = min(CHAPTERS[title], 14 if FAMILY[title] == 'mishnah' else 400)
    return Address(title, rng.randint(1, top), rng.randint(1, LAST) if rng.random() < .9 else 0)


Token = collections.namedtuple('Token', 'text address span kind led', defaults=('',))
Token.__doc__ = """One printed address: where in its line it is, what it is, and how it was printed.

kind: "full" names its work inside the bracket, "before" right before it (``led``: that name), "ibid" goes on
from an earlier one, "lost" is a reference nothing can place (address None), and "gone" a "(שם)" alone after one,
which is that same reference. "running" is a page in full with no bracket ("עיין סוטה דף ט ע"א"). Where the model leaves the tractate out: "chapter" has it right after ("בפ"ג דסוטה"),
"prose" in the sentence ("ובסוטה אמרו (כ"ט ע"ב)"), the words quoted tell an "untitled" Tosefta's, and an "own" page is
of the tractate the book is on.
"""
NEUTRAL = ('ועוד אמרו בזה', 'וכן מוכח בסוגיא', 'דבר זה מבואר היטב', 'ויש לומר בזה', 'אמנם נראה', 'הנה איתא', 'וכבר האריכו בזה')
LOST = ('עיין סוטה ט.', '(כ"ב ע"ב)', "(ירושלמי מכות)", '(שו"ת חלקת יואב סי\' ג)', '(תוספתא דמאי פ"ב)', 'וכתב בספר פלוני (סי\' ד)')
HEADINGS = ('<h2>פרק שני</h2>', '<h3>מחבר אחר</h3>')


class Writer:
    """Prints a book line by line and remembers what each address is."""

    def __init__(self, rng):
        self.rng, self.lines, self.tokens = rng, [], []
        self.place = None  # what "שם" stands for: an Address, or None where nothing certain precedes
        self.own = rng and rng.random() < .5 and rng.choice(list(PAGES)) or None  # the tractate the book is on

    def heading(self):
        self.place = None
        self.lines.append(self.rng.choice(HEADINGS))
        self.tokens.append([])

    def line(self):
        rng, text, tokens = self.rng, '', []
        for _ in range(rng.choice((0, 1, 1, 1, 2, 2, 3))):
            text += (' ' if text else '') + rng.choice(NEUTRAL)
            piece = rng.random()
            if piece < .1:
                lost = rng.choice(LOST)
                text += f' {lost}'
                tokens.append(Token(lost, None, (len(text) - len(lost), len(text)), 'lost'))
                known, self.place = self.place, None
                if known is not None and FAMILY[known.title] != 'seif' and rng.random() < .3:
                    text, token = self.printed(f'{text} {rng.choice(NEUTRAL)}', [('שם', None, 'gone')])
                    tokens += token
                continue
            if piece < .17:
                text, token = self.running(text)
            elif piece < .45 and self.place is not None:
                text, token = self.ibid(text)
            elif piece < .6:
                text, token = self.before(text)
            elif piece < .76:
                text, token = self.unnamed(text)
                tokens += token
                continue
            else:
                text, token = self.bracket(text)
            tokens += token
            if rng.random() < .3 and tokens[-1].address and tokens[-1].address.second:
                text += ' ' + self.quotation(tokens[-1].address)
                noted = f' {rng.choice(NEUTRAL)}'  # words right before a note are what the note's address has
            else:
                noted = ''
            if rng.random() < .15:
                text, token = self.note(text + noted)
                tokens += token
        if len(tokens) > 1 and tokens[-1].kind == 'ibid':
            text += ' ' + rng.choice(NEUTRAL)  # one that closes an extract may be of the extract's own source
        cut, text = len(text) - len(text.lstrip()), text.strip()
        if tokens and text in self.lines:
            return  # the resolver knows a line by its text
        self.lines.append(text or rng.choice(NEUTRAL))
        self.tokens.append([token._replace(span=(token.span[0] - cut, token.span[1] - cut)) for token in tokens])

    def note(self, text):
        """A footnote, which may cite; "שם" in the text after it goes on from the text before it."""
        place, tokens = self.place, []
        text += '<sup class="footnote-marker">1</sup><i class="footnote">' + self.rng.choice(NEUTRAL)
        if self.rng.random() < .8:
            text, tokens = self.bracket(text)
        self.place = place
        return text + '</i>', tokens

    def quotation(self, address):
        held = words(ref_factory(normal(address)).units()[0]).split()
        return ' '.join(held[1:6])

    def opened(self):
        return self.rng.choice(('()', '()', '[]'))

    def printed(self, text, parts):
        """``text`` with a bracket of ``parts`` [(printed, address, kind)] joined."""
        opening, closing = self.opened()
        text, tokens, joins = (text + ' ' if text else '') + opening, [], (', ', '; ', '; ')
        if parts[-1][2] == 'full' and self.rng.random() < .1 and all(FAMILY[address.title] != 'seif' for _, address, _ in parts):
            # A part nothing reads, between semicolons, says nothing of the others.
            parts, joins = [*parts], ('; ',)
            parts.insert(self.rng.randrange(len(parts)), ('ראה ערך הדחה', None, 'lost'))
        for at, (printed, address, kind) in enumerate(parts):
            if at:
                text += self.rng.choice(joins)
            tokens.append(Token(printed, address, (len(text), len(text) + len(printed)), kind))
            text += printed
        self.place = tokens[-1].address
        return text + closing, tokens

    def full(self, address=None):
        address = address or random_address(self.rng)
        name = self.rng.choice(NAMES[address.title])
        return f'{name} {self.rng.choice(place_forms(address, self.rng))}', address, 'full'

    def bracket(self, text):
        return self.printed(text, [self.full() for _ in range(self.rng.choice((1, 1, 1, 2, 3)))])

    def running(self, text):
        """A page in full in the sentence itself: "כדאיתא בסוטה דף ט ע"א"."""
        rng, title = self.rng, self.rng.choice(list(PAGES))
        address = Address(title, rng.randint(2, PAGES[title]), rng.choice('ab'))
        side = rng.choice((f'ע"{"אב"[address.second == "b"]}', f'עמוד {"אב"[address.second == "b"]}'))
        name, lead = rng.choice(NAMES[title]), rng.choice(('עיין ', 'כדאיתא ב', 'אמרו במסכת '))
        text += (' ' if text else '') + lead
        printed = f'{name} דף {numeral(address.first, rng)} {side}'
        self.place = address
        return text + printed, [Token(printed, address, (len(text), len(text) + len(printed)), 'running')]

    def before(self, text):
        """The work named right before the bracket: "בישעיה (י, ו)"."""
        address = random_address(self.rng)
        name = self.rng.choice(NAMES[address.title])
        text += (' ' if text else '') + self.rng.choice(('כדאיתא ב', 'איתא ב', 'ומבואר ב', 'ב')[:2 if name in ('שבת', 'ברכות') else 4]) + name  # "בשבת": the day
        text, [token] = self.printed(text, [(self.rng.choice(place_forms(address, self.rng)), address, 'before')])
        return text, [token._replace(led=name)]

    def unnamed(self, text):
        """An address whose tractate is not in what the model tags."""
        rng, text, kind = self.rng, text + ' ' if text else '', self.rng.choice(('chapter', 'untitled', 'page', 'page', 'page', 'page'))
        if kind == 'untitled' and 'תוספתא' in text:
            kind = 'chapter'  # the words quoted from the last one stand before it too
        if kind == 'page':
            kind, title = ('own', self.own) if self.own else ('prose', rng.choice(list(PAGES)))
            text += '' if self.own else f'וב{NAMES[title][0]} אמרו '
            address = Address(title, rng.randint(2, PAGES[title]), rng.choice('ab'))
            text, printed, tail = text + '(', rng.choice(page_forms(address.first, address.second, rng)), ')'
            tail += rng.choice(('', ' ' + self.quotation(address)))
        elif kind == 'untitled':
            address = Address(rng.choice([title for title in NAMES if title.startswith('Tosefta ')]), rng.randint(1, 9), rng.randint(1, LAST))
            printed, tail = f'בתוספתא ({rng.choice(place_forms(address, rng))}', ') ' + self.quotation(address)
        else:
            title, kind = rng.choice([title for title in NAMES if f'Mishnah {title}' in NAMES]), 'chapter'
            address = Address(f'Mishnah {title}', rng.randint(1, 9), 0)
            printed, tail = f'בפ"{spell(address.first)}', f' ד{NAMES[title][0]}.'  # of a second tractate in its sentence it is a doubt
        self.place = None
        return text + printed + tail, [Token(printed, address, (len(text), len(text) + len(printed)), kind)]

    def ibid(self, text):
        place, rng = self.place, self.rng
        address = random_address(rng, place.title)
        if rng.random() < .2:
            return self.printed(text, [('שם', place, 'ibid')])
        if address.title not in PAGES and address.second and rng.random() < .4:
            address = address._replace(first=place.first)
            word = {'verse': 'פסוק ', 'mishnah': 'משנה ', 'halakhah': 'הלכה ', 'seif': 'סעיף '}[FAMILY[address.title]]
            return self.printed(text, [(f'שם {word}{numeral(address.second)}', address, 'ibid')])
        return self.printed(text, [(f'שם {rng.choice(place_forms(address, rng))}', address, 'ibid')])


def random_book(rng):
    writer = Writer(rng)
    for _ in range(rng.randint(2, 7)):
        writer.heading() if rng.random() < .1 else writer.line()
    return writer


class Resolver:
    """Sefaria's side: what it makes of each printed address, drawn once per address.

    miss: nothing; fail: a citation glued to the word before, unresolved; read: the right place; count: the
    tractate printed, at a number that is not; stale: an address whose work is not in it, read in the work it
    resolved last.
    """
    WAYS = 'miss', 'fail', 'read', 'stale', 'count'

    def __init__(self, writer, rng, ways=WAYS):
        self.read_of = {}  # line text -> its citations
        self.ways, last, page = {}, None, Address(rng.choice(list(PAGES)), 2, 'a')  # cited before these lines
        for line, (text, tokens) in enumerate(zip(writer.lines, writer.tokens)):
            found = self.read_of[text] = []
            for at, token in enumerate(tokens):
                way = self.ways[line, at] = rng.choice(
                    ('miss', 'fail', 'read') if token.kind == 'running' else
                    ways if token.kind not in ('own', 'prose') or 'stale' not in ways else ('stale', 'stale', 'miss'))
                bare = token.kind in ('own', 'prose', 'before') and token.address.title in PAGES
                made = self.citation(text, token, way, page if bare else last)  # for a bare page it goes back to one
                if made is not None:
                    found.append(made)
                else:
                    self.ways[line, at] = 'miss'
                if way == 'read' and token.address is not None:
                    last, page = token.address, token.address if token.address.title in PAGES else page
        self._ref_resolver = NS(_ibid_history=NS(last_refs=()), reset_ibid_history=lambda: None)

    def bulk_link(self, texts, **_):
        return [NS(resolved_refs=[self.built(text, *made) for made in self.read_of.get(text, ())]) for text in texts]

    @staticmethod
    def citation(text, token, way, last):
        """(start, end, the kind of its first part, its target or None), or None."""
        start, end = token.span
        if token.kind == 'gone' and way in ('read', 'stale') and last is not None:
            return start, end, 'IBID', normal(last)
        if way == 'miss' or token.address is None and way != 'fail':
            return None
        if way == 'fail':
            opened = max(text.rfind(mark, 0, start + 1) for mark in '([') if token.address else start
            return text.rfind(' ', 0, max(0, opened - 1)) + 1, end, 'NAMED', None
        address = token.address
        if way == 'count' and address.title in PAGES and address.second and token.kind in ('full', 'before', 'ibid') and token.text != 'שם':
            first = address.first  # "פ"ב דגיטין [י"ט, ע"א]" was Gittin 59b
            address = address._replace(first=first + 40 if first + 40 <= PAGES[address.title] else 2 + first // 2)
        elif way == 'stale' and token.kind in ('chapter', 'untitled', 'own', 'prose'):
            address = Resolver.untitled(text, token, last)
            if address is None:
                return None
        elif way == 'stale' and token.kind != 'full':
            if last is None:
                return None
            # The numbers in the work resolved last: "(שם יט, כא)" of Job is Beitzah 19a.
            if (last.title in PAGES) != (address.title in PAGES):
                if re.search(r"פרק|פ[\"״']", token.text):
                    return None  # a page is no chapter
                address = address._replace(second='a' if last.title in PAGES else 0)
            address = address._replace(title=last.title)
        try:
            ref_factory(normal(address))
        except InputError:
            return None
        return start, end, {'ibid': 'IBID', 'full': 'NAMED', 'untitled': 'NAMED'}.get(token.kind, 'NUMBERED'), normal(address)

    @staticmethod
    def untitled(text, token, last):
        """The address in the tractate cited last, or None."""
        kind, address, (start, end) = token.kind, token.address, token.span
        if last is None or kind in ('own', 'prose') and last.title not in PAGES:
            return None
        if kind in ('own', 'prose'):  # that tractate named beside a bare page may be the one meant
            before, after = (re.sub(r'<[^>]*>', '', side) for side in (text[:start], text[end:]))
            near = before[-220:] + after[:80]
            return None if any(name in near for name in NAMES[last.title]) else address._replace(title=last.title)
        work, tractate = ('Mishnah', last.title) if last.title in PAGES else last.title.rsplit(' ', 1) if ' ' in last.title else ('', '')
        title = f"{'Tosefta' if kind == 'untitled' else work} {tractate}"
        return address._replace(title=title) if tractate in TRACTATES.values() and title in CHAPTERS else None

    @staticmethod
    def built(text, start, end, first, target):
        name = max((name for names in NAMES.values() for name in names if text.startswith(name + ' ', start)), key=len, default='')
        pieces = text[start + len(name):end].split()
        pieces[:0] = [name] if name else []
        parts = [(first, pieces[0])] + [('IBID' if piece == 'שם' else 'NUMBERED', piece) for piece in pieces[1:]]
        made = citation(' ' * start + text[start:], text[start:end], parts, [ref_factory(target)] if target else [],
                        failed=not target)
        span = made.raw_entity.span
        made.raw_entity.span = type(span)(text, *span.range)
        return made


@functools.lru_cache(maxsize=1)
def skeleton_index():
    return lb._skeleton_index_from({title: [
        (f'{title} {chapter}:{verse}', ' '.join(map(lb._skeleton_word, words(f'{title} {chapter}:{verse}').split())))
        for chapter in range(1, chapters + 1) for verse in range(1, LAST + 1)]
        for title, (chapters, _) in lb._PA_TANAKH_BOOKS.items() if title in CHAPTERS and f'I {title}' not in CHAPTERS})


NOTHING = NS(bulk_link=lambda texts, **_: [NS(resolved_refs=[]) for _ in texts],
             _ref_resolver=NS(_ibid_history=NS(last_refs=()), reset_ibid_history=lambda: None))


def open_to_doubt(token):
    """An address that may be another one, which the engine links only where its quotation proves it."""
    family, words = FAMILY[token.address.title], f'{token.led} {token.text}'.split()
    return (family == 'verse' and ('"' in words[0] or "פ'" in words)  # "(מ"ב יא, ג)": Mishnah Berurah; "(תהלים פ' ב)": chapter 2
            # "(סוטה פ"ב)": the Gemara's chapter, or Mishneh Torah's; "בתהלים (פרק ה)": the Midrash's.
            or not token.address.second and (family == 'mishnah' or family == 'verse' and token.kind == 'before')
            or family == 'page' and words[-2:-1] == ["ד'"])  # "(יבמות ד' ע"א)": "ד'" is "דף" too


def undecided(text, tokens):
    """The indices of the addresses that may stay unlinked: those open to doubt, and those a comma joins to a "מ"ב".

    A list without semicolons is read whole or not at all, and "(סוטה פ"ח מ"ה, מ"ב ב א)" ends in Kings, Mishnah
    Berurah or mishnah 42."""
    found, lists = set(), [[]]
    for at, token in enumerate(tokens):
        if at and text[tokens[at - 1].span[1]:token.span[0]] != ', ':
            lists.append([])
        lists[-1].append(at)
        if token.kind in ('full', 'before') and open_to_doubt(token):
            found.add(at)
    return found.union(*(run for run in lists if any(tokens[at].text.startswith('מ"ב ') for at in run)))


def tagged(_rng, text, at):
    return {'(': '<small>(', '[': '<b>[', ')': ')</small>', ']': ']</b>'}.get(text[at], text[at])


def pointed(rng, text, at):
    return text[at] + (rng.choice('\u05b0\u05b7\u05b8\u05bc') if 'א' <= text[at] <= 'ת' and rng.random() < .3 else '')


# How the same book may be printed: (rng, text, index) -> what stands for that character.
FORMS = {
    'square brackets': lambda _rng, text, at: {'(': '[', ')': ']'}.get(text[at], text[at]),
    'round brackets': lambda _rng, text, at: {'[': '(', ']': ')'}.get(text[at], text[at]),
    'Hebrew marks': lambda _rng, text, at: {'"': '״', "'": '׳'}.get(text[at], text[at]),
    'straight marks': lambda _rng, text, at: {'״': '"', '׳': "'"}.get(text[at], text[at]),
    'tags': tagged,
    'tags inside': lambda _rng, text, at: {'(': '(<b>', '[': '[<i>', ')': '</b>)', ']': '</i>]'}.get(text[at], text[at]),
    'niqqud': pointed,
    'direction marks': lambda rng, text, at: text[at] + ('\u200f' if text[at] in '([ ' and rng.random() < .5 else ''),
    'outside the BMP': lambda _rng, text, at: ('\U0001d11e ' if at == 0 else '') + text[at],
}


def rewritten(writer, form):
    """The same book, each character printed as ``form`` says; spans count UTF-16 units, as records do."""
    book = Writer(None)
    for text, tokens in zip(writer.lines, writer.tokens):
        if lb.is_heading_line(text):
            book.lines.append(text)
            book.tokens.append(tokens)
            continue
        markup = {at for tag in re.finditer(r'<[^>]*>', text) for at in range(*tag.span())}
        pieces, at = [text[index] if index in markup else form(text, index) for index in range(len(text))], [0]
        for piece in pieces:
            at.append(at[-1] + len(piece.encode('utf-16-le')) // 2)
        book.lines.append(''.join(pieces))
        book.tokens.append([token._replace(span=(at[token.span[0]], at[token.span[1]])) for token in tokens])
    return book


def noted(writer, rng):
    """The same book, with tags between its words whose attribute cites."""
    book = Writer(None)
    for text, tokens in zip(writer.lines, writer.tokens):
        depth, cuts = 0, []
        for at, char in enumerate(re.sub(r'<[^>]*>', lambda tag: '(' * (len(tag[0]) - 1) + ')', text)):
            depth += (char in '([') - (char in ')]')
            if char == ' ' and depth <= 0:
                cuts.append(at)
        pieces, at, put = [], [0] * (len(text) + 1), 0
        chosen = {} if lb.is_heading_line(text) else {cut: hidden(rng) for cut in cuts if rng.random() < .5}
        for index, char in enumerate(text):
            at[index] = put
            piece = chosen.get(index, '') + char
            pieces.append(piece)
            put += len(piece)
        at[len(text)] = put
        book.lines.append(''.join(pieces))
        # A token that ends at a tag ends before it.
        book.tokens.append([token._replace(span=(at[token.span[0]], at[token.span[1] - 1] + 1)) for token in tokens])
    return book


def hidden(rng):
    """An empty tag whose attribute holds an address, and the signs that would end the tag; or a comment."""
    address = random_address(rng)
    cited = f'{rng.choice(NAMES[address.title])} ({rng.choice(place_forms(address, rng))})' if rng.random() < .5 else (
        f'({rng.choice(NAMES[address.title])} {rng.choice(place_forms(address, rng))})')
    mark = rng.choice('"\'')
    cited = cited.replace('"', '&quot;') if mark == '"' else cited.replace("'", '&#39;')
    said = rng.choice(('', '> ', 'א > ב ', '<b>', 'x < y > ')) + cited + rng.choice(('', ' >', ' <'))
    if rng.random() < .3:
        return f' <!-- {said}-->'
    return f' <span class="x" {rng.choice(("title", "data-note"))}{rng.choice(("=", " = "))}{mark}{said}{mark}></span>'


def corrected(writer, rng):
    """The same book, each address right after its book's name printed as an editor's correction of another; and what
    the model reads there: {(line, address): (the book's name with the wrong address, that address)}."""
    book, rejected = Writer(None), {}
    for line, (text, tokens) in enumerate(zip(writer.lines, writer.tokens)):
        shift, moved = 0, []
        for at, token in enumerate(tokens):
            start, end = (offset + shift for offset in token.span)
            if token.kind == 'before' and rng.random() < .8:
                wrong = random_address(rng, token.address.title)
                forms = place_forms(token.address, rng)
                alike = [form for form, own in zip(place_forms(wrong._replace(second=wrong.second and token.address.second and wrong.second), rng), forms)
                         if own == token.text] if bool(wrong.second) == bool(token.address.second) else []
                old = (alike or [None])[0]
                if old and old != token.text and len(re.findall('[א-ת]', token.text)) > 1:
                    gap = rng.choice(('', ' ', '</small> <small>'))
                    before = text[:start - 1].rstrip()
                    name = max((name for name in NAMES[wrong.title] if before.endswith(name)), key=len)
                    rejected[line, at] = len(before) - len(name), start + len(old), 'NAMED', normal(wrong._replace(
                        second=wrong.second and token.address.second and wrong.second))
                    text = f'{text[:start - 1]}({old}){gap}[{text[start:end]}]{text[end + 1:]}'
                    added = len(old) + len(gap) + 2
                    shift, start, end = shift + added, start + added, end + added
            moved.append(token._replace(span=(start, end)))
        book.lines.append(text)
        book.tokens.append(moved)
    return book, rejected


def rows(lines):
    return [(index, text, None) for index, text in enumerate(lines)]


def clear_caches():
    for held in vars(lb).values():
        if callable(getattr(held, 'cache_clear', None)):
            held.cache_clear()
    for held in (lb._TARGET_TEXT_CACHE, lb._QUOTE_OCCURRENCE_CACHE, lb._QE_TOP_TEXT_CACHE, lb._QE_TARGET_CACHE,
                 lb._QE_SAME_ADDRESS_MISSES):
        held.clear()  # another test file's words for the same pages
    lb._QE_TARGET_CACHE_WORDS = 0
    SHARED.clear()


class Library(unittest.TestCase):
    book = BOOK

    def setUp(self):
        clear_caches()
        self.addCleanup(clear_caches)
        self.addCleanup(mock.patch.stopall)
        modules = {name: types.ModuleType(name) for name in (
            'sefaria', 'sefaria.model', 'sefaria.model.linker', 'sefaria.model.linker.ref_part',
            'sefaria.model.schema', 'sefaria.utils', 'sefaria.utils.hebrew')}
        modules['sefaria.model'].Ref = ref_factory
        modules['sefaria.model.linker.ref_part'].LEAF_TRIE_ENTRY = 'LEAF'
        modules['sefaria.model.linker.ref_part'].RawRef = object
        modules['sefaria.utils.hebrew'].get_prefixless_inds = lambda _text: []
        mock.patch.dict(sys.modules, modules).start()
        books = tuple((title, tuple(sorted({*NAMES[title]})), ()) for title in PAGES)
        for name, value in (
                ('_bavli_chapter_books', lambda: books), ('_book_chapters', lambda _title: ()),
                ('_index_he_aliases', lambda title: frozenset(NAMES.get(title, ()))), ('_pa_tanakh_portions', dict),
                ('_pa_yalkut_ranges', dict), ('_pa_zohar_dapim', dict), ('_commentaries_named', lambda _title: {}),
                ('_tractate_names', lambda: TRACTATES),
                ('_quote_sibling_titles', lambda title: tuple(PAGES) if title in PAGES else ()),
                ('_tanakh_quote_books', lambda: ()), ('_tanakh_skeleton_index', skeleton_index), ('clause_names_elsewhere', lambda *_a, **_k: False)):
            mock.patch.object(lb, name, value).start()

    @staticmethod
    def fail_log(message):
        raise AssertionError(message)

    def link(self, writer, resolver, size=100, lines=None):
        with mock.patch.object(lb, 'BATCH_LINES', size):
            records = lb.process_book(resolver, self.book, rows(lines or writer.lines), self.fail_log, lambda: None,
                                      context_ref_factory=ref_factory)[0]
        return [(r.line_index, r.start, r.end, r.target_ref) for r in records]

    @contextlib.contextmanager
    def generated(self, seed, **more):
        rng = random.Random(seed)
        writer = random_book(rng)
        self.book = BOOK if writer.own is None else lb.BookKey(BOOK.source_name, f'חידושים על {NAMES[writer.own][0]}')
        resolver = Resolver(writer, rng, **more)
        with self.subTest(seed=seed, book=writer.lines, ways=list(resolver.ways.values())):
            yield rng, writer, resolver

    @staticmethod
    def held(writer, record):
        """The tokens under a link: [(index, token)]."""
        line, start, end, _ = record
        return [(at, token) for at, token in enumerate(writer.tokens[line]) if token.span[0] < end and start < token.span[1]]

    def places(self, writer, links):
        """The links by the addresses under them. Whether the anchor holds the name before the bracket, and in which of
        the tractate's works a bare chapter is ("בפ"ז דברכות"), may turn on the model's last reading."""
        def place(record, held):
            chapter = any(token.kind == 'chapter' for _, token in held)
            return re.sub(r'^(?:Mishnah|Tosefta|Jerusalem Talmud) ', '', record[3]) if chapter else record[3]

        return [(record[0], [at for at, _ in held], place(record, held))
                for record in links for held in [self.held(writer, record)]]

    def read(self, writer, resolver=NOTHING):
        """{(line, token index): its targets}."""
        found = collections.defaultdict(set)
        for record in self.link(writer, resolver):
            for at, _ in self.held(writer, record):
                found[record[0], at].add(record[3])
        return dict(found)


    def all_printed(self, writer, links):
        for record in links:
            held = self.held(writer, record)
            self.assertTrue(any(token.address and (
                within(record[3], normal(token.address)) if token.kind != 'chapter' else
                # The chapter of that tractate in any of its works.
                re.fullmatch(rf"(?:.+ )?{token.address.title.split()[-1]} {token.address.first}", record[3]))
                for _, token in held), (record, held))


class PrintedRulesTest(Library):
    def test_a_link_is_the_printed_place(self):
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (_rng, writer, resolver):
                self.all_printed(writer, self.link(writer, resolver))

    def test_an_address_in_full_is_linked(self):
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (_rng, writer, resolver):
                found = self.read(writer, resolver)
                self.assertEqual([token for line, tokens in enumerate(writer.tokens) for at, token in enumerate(tokens)
                                  if (token.kind in ('full', 'before', 'running') or
                                      token.kind == 'untitled' and resolver.ways[line, at] not in ('miss', 'fail'))
                                  and (line, at) not in found
                                  and at not in undecided(writer.lines[line], tokens)], [])

    def test_the_form_changes_no_target(self):
        for seed in range(SEED, SEED + BOOKS // COSTLY):
            with self.generated(seed) as (rng, writer, _):
                plain = self.read(writer)
                for name, form in FORMS.items():
                    self.assertEqual(self.read(rewritten(writer, functools.partial(form, rng))), plain, name)

    def test_a_tag_says_nothing(self):
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (rng, writer, _):
                book, blank = noted(writer, rng), Writer(None)
                blank.tokens = book.tokens
                blank.lines = [re.sub(r"""(<span class="x" [a-z-]+ ?= ?)(["'])(.*?)(\2></span>)|<!--(.*?)-->""", lambda tag: ''.join(
                    (tag[1], tag[2], 'x' * len(tag[3]), tag[4])) if tag[1] else f"<!--{'x' * len(tag[5])}-->", line)
                               for line in book.lines]
                with self.subTest(noted=book.lines):
                    self.assertEqual(self.link(book, NOTHING), self.link(blank, NOTHING))
                    self.assertEqual([record for record in self.link(book, NOTHING) for tag in re.finditer(
                        r'<span class="x" .*?></span>|<!--.*?-->', book.lines[record[0]]) if record[1] < tag.end() and tag.start() < record[2]
                        and not record[1] <= tag.start() < tag.end() <= record[2]], [])

    def test_a_corrected_address_is_the_new_one(self):
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (rng, writer, _):
                book, rejected = corrected(writer, rng)
                expected = self.read(writer)
                with self.subTest(corrected=book.lines):
                    self.assertEqual(self.read(book), expected)
                # Nor is it another where the model read the rejected address.
                read = {text: [cite for (at, _), cite in sorted(rejected.items()) if at == line]
                        for line, text in enumerate(book.lines)}
                resolver = NS(_ref_resolver=NOTHING._ref_resolver, bulk_link=lambda batch, **_: [
                    NS(resolved_refs=[Resolver.built(text, *cite) for cite in read.get(text, ())]) for text in batch])
                with self.subTest(corrected=book.lines, read=read):
                    self.all_printed(book, self.link(book, resolver))
                    after = {(line, at) for line, at in expected  # after these, read by the model, "שם" is not linked
                             if book.tokens[line][at].kind == 'ibid' and book.tokens[line][at].address.title.startswith(('Tosefta', 'Pirkei'))}
                    self.assertLessEqual({*expected, *rejected} - after, set(self.read(book, resolver)))

    def test_company_changes_no_target(self):
        for seed in range(SEED, SEED + BOOKS):
            with self.generated(seed) as (_rng, writer, _):
                together = self.read(writer)
                for line, tokens in enumerate(writer.tokens):
                    left = undecided(writer.lines[line], tokens)
                    for at, token in enumerate(tokens):
                        if token.kind != 'full' or at in left:
                            continue
                        alone = Writer(None)
                        alone.lines, alone.tokens = [f'({token.text})'], [[token._replace(span=(1, 1 + len(token.text)))]]
                        [target], [other] = self.read(alone)[0, 0], together[line, at]
                        # A quotation after it may give the unit of a chapter, never another place.
                        self.assertTrue(target == other or ref_factory(target).contains(ref_factory(other)), (token, target, other))

    def resumed(self, writer, resolver, size):
        """The book in batches, each run by a new worker from the previous one's checkpoint."""
        book, state, links, previous = rows(writer.lines), None, [], None
        labels, headings = baseline.recurring_heading_labels(book), lb.heading_line_indices(book)
        with mock.patch.object(lb, 'BATCH_LINES', size):
            for start, batch in lb.transport_batches(book):
                context = lb.IbidContext()
                if state is not None:
                    context.restore_state(json.loads(state), ref_factory, self.book, *previous, 's')
                links += lb.process_batch(resolver, self.book, batch, self.fail_log, batch_start=start, ibid_context=context,
                                          context_ref_factory=ref_factory, heading_labels=labels, heading_lines=headings)[0]
                previous, state = (start, batch), json.dumps(context.state(self.book, start, batch, 's'))
        return [(r.line_index, r.start, r.end, r.target_ref) for r in links]

    def test_batches_and_checkpoints_change_nothing(self):
        for seed in range(SEED, SEED + BOOKS // COSTLY):
            with self.generated(seed) as (_rng, writer, resolver):
                # Without a "שם" in the book, each batch starts anew.
                seen = list if baseline.requires_book_context(rows(writer.lines)) else functools.partial(self.places, writer)
                whole = seen(self.link(writer, resolver))
                for size in (1, 2, 3):
                    self.assertEqual(seen(self.link(writer, resolver, size)), whole, size)
                    self.assertEqual(seen(self.resumed(writer, resolver, size)), whole, size)

    def relinked(self, old, new, resolver, size):
        """The links the incremental plan gives ``new``, reusing those of ``old``."""
        def cited(text):
            return bool(resolver.read_of.get(text)) and not lb.is_heading_line(text)
        old_rows, new_rows = rows(old.lines), rows(new.lines)
        flags = {line: cited(text) or baseline.moves_ibid_context(text) for line, text in enumerate(old.lines)}
        with mock.patch.object(lb, 'BATCH_LINES', size):
            delta = baseline.compute_line_delta(
                baseline.line_fingerprints(old_rows), new_rows, prior_artifact_sha256='a' * 64, old_entities=flags,
                old_book_context=baseline.requires_book_context(old_rows),
                old_ibid_seams=baseline.ibid_seam_counts(old_rows, list(flags.values()), lb.transport_seams(old_rows)),
                batch_seams=lb.transport_seams)
            sent = baseline.indices_from_ranges(delta.ner_ranges)
            if not delta.reuse or delta.context_ranges is not None and any(cited(new.lines[line]) for line in sent):
                return None  # the whole book is linked again
            moved, links = dict(delta.reuse), []
            links = [(moved[line], *rest) for line, *rest in self.link(old, resolver, size) if line in moved]
            labels, headings = baseline.recurring_heading_labels(new_rows), lb.heading_line_indices(new_rows)
            for start, batch in lb.transport_batches(new_rows, sent):
                links += [(r.line_index, r.start, r.end, r.target_ref) for r in lb.process_batch(
                    resolver, self.book, batch, self.fail_log, batch_start=start, context_ref_factory=ref_factory,
                    heading_labels=labels, heading_lines=headings)[0]]
        return sorted(links)

    def test_an_incremental_relink_gives_the_full_one(self):
        reused = 0
        for seed in range(SEED, SEED + BOOKS // COSTLY):
            with self.generated(seed) as (rng, writer, resolver):
                for _ in range(3):
                    at, edited = rng.randrange(len(writer.lines)), Writer(rng)
                    edited.lines, edited.tokens = list(writer.lines), list(writer.tokens)
                    kind = rng.choice(('replace', 'insert', 'delete', 'neutral'))
                    if kind == 'delete':
                        del edited.lines[at], edited.tokens[at]
                    else:
                        other = Writer(rng)
                        other.place = random_address(rng)  # its first address may be a "שם"
                        other.line()
                        line, tokens = (other.lines[0], other.tokens[0]) if kind != 'neutral' and other.lines else (
                            'הערה חדשה בלי מראה מקום', [])
                        edited.lines[at:at + (kind == 'replace')] = [line]
                        edited.tokens[at:at + (kind == 'replace')] = [tokens]
                        if line not in resolver.read_of:
                            resolver.read_of[line] = Resolver(NS(lines=[line], tokens=[tokens]), rng).read_of[line]
                    for size in (2, 100):
                        found = self.relinked(writer, edited, resolver, size)
                        if found is not None:
                            reused += 1
                            found, whole = (self.places(edited, links) for links in (found, sorted(self.link(edited, resolver, size))))
                            self.assertEqual(found, whole, (kind, at, edited.lines, size))
        self.assertGreater(reused, BOOKS // COSTLY // 4)  # the plans do reuse lines


class PrintedFormsTest(Library):
    """Forms the generator does not print, or whose reading turns on one word. ``{verse}`` stands for its text."""
    CASES = (
        # The line, and what is linked in it.
        ('איתא בשבת (צד עמוד א) ועוד', ['Shabbat 94a']),
        ('הנה [סי\' ד] איתא ביבמות [דף צד ע"א] ועוד', ['Yevamot 94a']),
        ('הנה (תהלים עד ד) ועוד', ['Psalms 74:4']),
        ('הנה (תהלים מפרק א עד ד) ועוד', []),
        ('איתא בברכות (ד ע"ב) ועוד', ['Berakhot 4b']),
        ('איתא בברכות (ד\' ע"ב) ועוד', []),  # or page 72
        ('איתא בברכות (דע"ב) ועוד', []),
        ('הנה (שמות לח, יב; מ"ב כב, ה) ועוד', ['Exodus 38:12']),  # Kings or Mishnah Berurah, never verse 42
        ('הנה (ירושלמי כתובות פ"ב ה"ג; אבות פ"ה; משלי יט, ה) ועוד',
         ['Jerusalem Talmud Ketubot 2:3', 'Pirkei Avot 5', 'Proverbs 19:5']),
        ('הנה (ראה ערך הדחה; שבת ח ב; ומקורות נוספים) ועוד', ['Shabbat 8b']),
        ('הנה (רמב"ם גזרות פ"ב; שבת ל ב; ועוד מקורות) ועוד', []),  # or Hilkhot Shabbat 30:2
        ('הנה (ראה רמב"ם גזרות פ"ב; וכן עיין שבת ח ב) ועוד', []), ('הנה (ראה רמב"ם גזרות פ"ב; ועיין גם שבת ח ב) ועוד', []),
        ('הנה (רמב"ם גזרות פ"ב; יבמות ל ב; ועוד מקורות) ועוד', ['Yevamot 30b']),  # there are no such hilkhot
        ('הנה (רמב"ם שם; ירושלמי ברכות פ"א ה"ב; ועוד) ועוד', ['Jerusalem Talmud Berakhot 1:2']),
        ('הנה (רמב"ם שם; עיין בראשית ה, ג; ועוד) ועוד', ['Genesis 5:3']),
        ('הנה (ראה ערך הדחה; רמ"א או"ח קכג ד) ועוד', ['Shulchan Arukh, Orach Chayim 123:4']),
        ('הנה (ראה ערך הדחה; רמ"א, ד) ועוד', []),  # 241
        # The Gemara named after another work of the tractate: the tractate goes on, the work does not.
        ('הנה (ירושלמי שבת ב ב, ובבלי שם ג א) ועוד', ['Jerusalem Talmud Shabbat 2:2', 'Shabbat 3a']),
        ('הנה (משנה שבת פ"ב מ"ב, ובגמ\' שם ל) ועוד', ['Mishnah Shabbat 2:2', 'Shabbat 30']),
        ('הנה (ירושלמי שבת ב ב, ושם ג א) ועוד', ['Jerusalem Talmud Shabbat 2:2', 'Jerusalem Talmud Shabbat 3:1']),
        ('הנה (ירושלמי שבת ב ב, ובבלי כתובות ג א) ועוד', ['Jerusalem Talmud Shabbat 2:2', 'Ketubot 3a']),
        ('הנה (יבמות ד ע"א; שמואל א ב:א, משלי ח ו) ועוד', ['Yevamot 4a', 'I Samuel 2:1', 'Proverbs 8:6']),
        ('הנה (ברכות פ"ד מ"ב, ש"א א ה) ועוד', ['Mishnah Berakhot 4:2', 'I Samuel 1:5']),  # no page 301
        ('הנה (תהלים פ\' ב\') ועוד', []),  # chapter 2, or 80:2
        # "שם"
        ('איתא בסוטה (דף כ"ט) ויש לומר בזה (שם דף לח) ועוד', ['Sotah 29', 'Sotah 38']),
        ('איתא בסוטה (דף כ"ט) תלמוד לומר (שם דף לח) ועוד', ['Sotah 29']),  # Scripture was cited on the way
        ('הנה (מיכה ג, ט) ועוד אמרו בזה (שם פרק ז\' פסוק א\') וכן', ['Micah 3:9', 'Micah 7:1']),
        ('הנה (סוטה כט ע"א) ועוד בתהלים (פרק ה) ויש לומר (שם פרק ג) ועוד', ['Sotah 29a']),
        ('הנה (סוטה כט ע"א) ועוד (כתובות פ"ו) ועוד (שם מ"ב) ועוד', ['Sotah 29a']),
        ('הנה (יבמות יז.)<sup class="footnote-marker">1</sup><i class="footnote">עיין (שבת נג.)</i> ועוד (שם יח.) וכן',
         ['Yevamot 17a', 'Shabbat 53a', 'Yevamot 18a']),
        ('הנה (מיכה ג, ט) ויש להבין (שם פרק ז) וכן', ['Micah 3:9']),  # of the book the extract is from
        ('הנה (מיכה ג, ט) ויש להבין (שם פרק ז) {Micah 7:4} וכן', ['Micah 3:9', 'Micah 7']),
        ('הנה (מיכה פרק ג) ויש להבין (שם פרק ז) וכן', ['Micah 3', 'Micah 7']),
        ('הנה (שמות ג, ח) {Exodus 3:8} (שם פרק ח) ועוד', ['Exodus 3:8']),
        ('הנה (תהלים פרק מב; מ"ב יד, פסוק ז) ועוד', ['Psalms 42']),
        ('הנה (דברים כח, ו; מ"ב יא, פסוק ה) ועוד', ['Deuteronomy 28:6']),
        ('הנה (ישעיה מ"א, ו; מ"ב, ג) ועוד', ['Isaiah 41:6', 'Isaiah 42:3']),
        ('הנה (ישעיה מ"א, ו; מ"ב יא, פסוק ה) ועוד', ['Isaiah 41:6']),  # or II Kings 11:5
        ('הנה (סוטה ח ע"א; מ"ב ז, ה) ועוד (שם ט) ועוד', ['Sotah 8a']),
        ('הנה (תוספתא סוטה פרק ט הלכה ה; ראה ערך הדחה; תוספתא סוטה פרק ט הלכה ד) ועוד',
         ['Tosefta Sotah 9:5', 'Tosefta Sotah 9:4']),  # halakhot are numbered otherwise elsewhere
        ('הנה (שבת דף ל"ד; מ"ב א, ב) ועוד', ['Shabbat 34']),  # both sides of 42, or II Kings 1:2
        # Words between two addresses are those of one of them.
        ('הנה (כלים פ"ז מ"ד) {Mishnah Kelim 7:4} ועוד (שם מ"ב) ועוד', ['Mishnah Kelim 7:4', 'Mishnah Kelim 7:2']),
        ('הנה (כלים פ"ז מ"ב) ועוד (שם) {Mishnah Kelim 7:4} אמנם נראה (שם מ"ח) ועוד', ['Mishnah Kelim 7:2']),
        ('הנה (משלי ה, ז) {Proverbs 5:7} ועוד (משלי ה, ט) ועוד', ['Proverbs 5:7', 'Proverbs 5:9']),
        ('הנה (כלים פ"ז מ"ח) {Mishnah Kelim 7:4} ועוד', ['Mishnah Kelim 7:4']),  # numbered otherwise in his edition
    )

    def test_forms(self):
        for line, targets in self.CASES:
            line = re.sub(r'{(.+?)}', lambda text: words(text[1]), line)
            with self.subTest(line=line):
                self.assertEqual([link[3] for link in self.link(NS(lines=[line]), NOTHING)], targets)


class UnreadNameTest(Library):
    def test_a_note_names_no_work_of_the_text_after_it(self):
        note = '<sup class="footnote-marker">1</sup><i class="footnote">עיין (ירושלמי כתובות פ"ח ה"ב)</i>'
        for line, others in ((f'הנה{note} איתא בכתובות (פ"ה) ועוד', False),
                             ('הנה (ירושלמי כתובות פ"ח ה"ב) איתא בכתובות (פ"ה) ועוד', True)):
            with self.subTest(line=line):
                found = lb.named_before_readings(line, Ref)
                titles = next(works for *_, works in found if works)
                self.assertEqual('Jerusalem Talmud Ketubot' in titles, others)


class OwnedAddressTest(Library):
    """A link the resolver made on an address with an owner is the link a text pass would make there."""

    def setUp(self):
        super().setUp()
        table = {'Genesis': {'רש"י': ('Rashi on Genesis',)}, 'Berakhot': {'מאירי': ('Meiri on Berakhot',)}}
        mock.patch.object(lb, '_pa_commentaries', lambda: (table, frozenset(), frozenset({'בראשית'}))).start()
        mock.patch.dict(CHAPTERS, {'Rashi on Genesis': 50}).start()
        mock.patch.dict(PAGES, {'Meiri on Berakhot': 64}).start()

    def links(self, *lines, **more):
        """The links of a book; "{print=>target}" is a citation as the resolver reads it, "{#...}" one of numbers alone;
        "{print=>target|target}" is one it could not decide."""
        texts, made = [], {}
        for line in lines:
            text, pos = '', 0
            for cite in re.finditer(r'\{([#@]?)(.*?)=>(.*?)\}', line):
                text += line[pos:cite.start()] + cite[2]
                kind = {'#': 'NUMBERED', '@': 'IBID'}.get(cite[1], 'NAMED')
                made.setdefault(len(texts), []).append((len(text) - len(cite[2]), len(text), kind, cite[3]))
                pos = cite.end()
            texts.append(text + line[pos:])
        read = {texts[at]: cites for at, cites in made.items()}

        def built(text, start, end, kind, targets):
            refs = [Ref(target) for target in targets.split('|')]
            rr = Resolver.built(text, start, end, kind, refs[0].normal())
            if len(refs) > 1:
                rr.is_ambiguous, rr.ref, rr.resolved_raw_refs = True, None, [NS(ref=ref, context_type=None) for ref in refs]
            return rr
        resolver = NS(bulk_link=lambda batch, **_: [
            NS(resolved_refs=[built(text, *cite) for cite in read.get(text, ())]) for text in batch],
            _ref_resolver=NOTHING._ref_resolver)
        return self.link(NS(lines=texts), resolver, *more.values())

    def targets(self, *lines):
        return [target for *_, target in self.links(*lines)]

    PIECES = (
        '({שבת לא ע"א=>Shabbat 31a})', '(סוטה ז.)', '({סוטה ז.=>Sotah 7a})', '(כתובות יג: ; שם יד.)', '({בראשית ו, ו=>Genesis 6:6})',
        '(תהלים ו ג)', '(משנה סוטה פ"ב מ"ג)', '({רש"י סוטה ח.=>Rashi on Sotah 8a})', '({רש"י בראשית ו ז=>Rashi on Genesis 6:7})',
        '(רמב"ם הלכות דעות פ"ג)', '(כ"ב ע"ב)', '(כל זה)', '(טו כד)', '(בתמיה)', '(סוטה פ"ב)', 'עיין סוטה דף ט ע"א', 'עיין סוטה ט.',
        '(שם)', '({@שם=>Shabbat 31a})', '({@שם=>Rashi on Sotah 7a})', '(שם ח.)', '({@שם ח.=>Sotah 8a})', '({@שם ח.=>Rashi on Sotah 8a})',
        '(שם ע"ב)', '(שם ז)', '({@שם ז=>Genesis 6:7})', '(שם, ז)', '(שם פ"ב מ"ג)', '(שם; סוטה ח.)', '(שם ט., {סוטה ח.=>Sotah 8a})',
        '{@שם (ח.)=>Shabbat 8a}', '{@שם (ח.)=>Sotah 8a}', 'רש"י {@שם (ח.)=>Shabbat 8a}', 'שם (ח.)', '(שם שם ז)', '({@שם שם ז=>Genesis 6:7})', '(שם, שם ח.)',
        '({@שם=>Shabbat 31a}; {סוטה ח.=>Sotah 8a})', '(שם ברש"י)', '(ושם פרק ב)', '[שם]', '(שם', 'שם)', 'רש"י', 'וכתב רש"י', 'הריטב"א שם', 'בתוס\'',
        'הרמב"ם', 'וה"ה', 'כסף משנה', '({תרומות ג ו=>Mishnah Terumot 3:6})', 'בגמ\'', 'במשנה', '<i class="footnote">', '</i>', 'ועוד אמרו בזה')

    def test_pieces_in_any_order(self):
        """No order of writers, addresses and "שם", linked or not, to a text or to a writer on it, raises, gives two links on
        one print, or depends on where the lines are cut. One exception loses a book."""
        tractates = [title for title in PAGES if ' on ' not in title]
        table = {title: {'רש"י': (f'Rashi on {title}',)} for title in (*tractates, 'Genesis')}
        mock.patch.object(lb, '_pa_commentaries', lambda: (table, frozenset(), frozenset({'בראשית'}))).start()
        mock.patch.dict(PAGES, {f'Rashi on {title}': PAGES[title] for title in tractates}).start()
        quotes = [' '.join(words(unit).split()[1:6]) for unit in ('Shabbat 8a:1', 'Sotah 8a:1', 'Genesis 6:7', 'Shabbat 31b:1')]
        chain = [piece for piece in self.PIECES if re.match(r'[(\[]\{?(?:@?שם|שבת|סוטה|רש"י סוטה)|^(?:רש"י )?\{@', piece)] + ['וכתב רש"י', 'פירש"י', 'וכן פירש"י']
        for seed in range(SEED, SEED + BOOKS):
            rng = random.Random(seed)
            lines = [' '.join(rng.choice(pieces) for _ in range(rng.randint(2, 9)))
                     for pieces in ((*self.PIECES, *quotes), (*chain, *quotes)) for _ in range(2)]
            with self.subTest(seed=seed):
                whole = self.links(*lines)
                spans = sorted(link[:3] for link in whole)
                self.assertFalse([pair for pair in zip(spans, spans[1:]) if pair[0][0] == pair[1][0] and pair[1][1] < pair[0][2]], lines)
                self.assertEqual(self.links(*lines, batch=rng.choice((1, 2, 3))), whole, lines)

    def same(self, *cases):
        for line, *expected in cases:
            with self.subTest(line=line):
                self.assertEqual(self.targets(line), expected)
                self.assertEqual(self.targets(re.sub(r'\{[#@]?(.*?)=>.*?\}', r'\1', line)), expected)

    def test_the_owners_text_on_that_address(self):
        self.same(
            ('וכתב רש"י ({בראשית ו, ו=>Genesis 6:6}) נחמה', 'Rashi on Genesis 6:6'),
            ('וכתב רש"י ({בראשית ו, ו=>Genesis 6:6}; {שם ז, ח=>Genesis 7:8})', 'Rashi on Genesis 6:6', 'Rashi on Genesis 7:8'),
            ('והמאירי [{ברכות ל ע"ב=>Berakhot 30b}] כתב', 'Meiri on Berakhot 30b'),
            ('שנאמר ({בראשית ו, ו=>Genesis 6:6})', 'Genesis 6:6'))

    def test_two_shams_are_the_chapter_cited_last(self):
        """The Gemara that expounds a verse holds its words too: "(שבת לא.) ... (בראשית ו, ו) ... (שם שם ב)"."""
        for unit in ('Shabbat 31b:1', 'Genesis 6:2'):
            for verse, more in itertools.product(('{בראשית ו, ו=>Genesis 6:6}', 'בראשית ו, ו'), ('', ' ועיין בסוטה')):
                with self.subTest(unit=unit, verse=verse, more=more):
                    self.assertEqual(self.targets(f'({{שבת לא ע"א=>Shabbat 31a}}) דבר מה כתיב ({verse}) דבר{more}, ועוד (שם שם ב) {words(unit)}')[2:],
                                     ['Genesis 6:2'] * (unit[0] == 'G' or not more))

    def test_a_writer_right_before_the_sham_is_no_other_place(self):
        table = {title: {'רש"י': (f'Rashi on {title}',)} for title in ('Sotah', 'Shabbat')}
        mock.patch.object(lb, '_pa_commentaries', lambda: (table, frozenset(), frozenset())).start()
        mock.patch.dict(PAGES, {f'Rashi on {title}': PAGES[title] for title in table}).start()
        for text, expected in (('(סוטה ז.) דבר ועוד. וכתב רש"י (שם ח.) דבר', 'Rashi on Sotah 8a'),
                               ('(סוטה ח.) ועיין (סוטה ז.) ועוד. וכתב רש"י (שם ח.) דבר', 'Rashi on Sotah 8a'),
                               ("תוס' (שבת ח.) דבר ועיין (סוטה ז.) ועוד. וכתב רש\"י (שם ח.) דבר", 'Sotah 7a'),  # of which tractate?
                               ('(סוטה ז.) דבר ובשבת אמרו. וכתב רש"י (שם ח.) דבר', 'Sotah 7a')):
            with self.subTest(text=text):
                self.assertEqual(self.targets(text)[-1], expected)

    def test_the_source_quoted_before_the_bracket_keeps_it(self):
        line = f'שהביא רש"י {words("Genesis 6:6")} ({{בראשית ו, ו=>Genesis 6:6}})'
        self.same((line, 'Genesis 6:6'))

    def test_a_word_that_is_no_work_moves_nothing(self):
        for lead in ('אומרם', 'וז"ל', 'בספר', 'כמ"ש', 'רש"י ורמב"ן'):
            self.assertEqual(self.targets(lead + ' ({בראשית ו, ו=>Genesis 6:6})'), ['Genesis 6:6'], lead)

    def test_an_owner_whose_text_is_not_here(self):
        """Decided policy (LinkerToOtzaria#48): the resolver's link to the base text stays."""
        self.assertEqual(self.targets('וכתב הספורנו ({בראשית ו, ו=>Genesis 6:6})'), ['Genesis 6:6'])
        self.assertEqual(self.targets('וכתב החשוקי חמד ({ברכות ל ע"ב=>Berakhot 30b})'), ['Berakhot 30b'])

    def test_numbers_of_the_owner_are_no_mishnah_and_no_page(self):
        self.same(('וכתב החזו"א ({שבת י ח=>Mishnah Shabbat 10:8}) דמותר',), ('והקוב"ש ({כתובות נד=>Ketubot 54}) ביאר',),
                  ('וכתב האור שמח ({תרומות ד ב=>Mishnah Terumot 4:2}) דמותר',), ('המשל"מ ({סוטה ב. א.=>Sotah 2a}) כתב',))
        # What the owner cites by its full name is not his own number.
        self.same(('וכתב החזו"א ({ירושלמי ברכות פרק ו\' הלכה י\'=>Jerusalem Talmud Berakhot 6:10}) דמותר',
                   'Jerusalem Talmud Berakhot 6:10'),)
        for line, target in (('והחזון איש ({קידושין טז.=>Sotah 16a}) הסתפק', 'Sotah 16a'),
                             ('אור שמח ({סוטה דף ד ע"ב=>Sotah 4b})', 'Sotah 4b'),
                             ('שנאמר לקטו לחם משנה ({שמות טז, ב=>Exodus 16:2})', 'Exodus 16:2')):
            self.assertEqual(self.targets(line), [target], line)

    def test_a_place_printed_in_one_item_is_of_no_other(self):
        cases = ('וכתב החזו"א ({שבת י ח=>Mishnah Shabbat 10:8}; {כתובות דף ל ע"א=>Ketubot 30a})',
                 'וכתב החזו"א ({כתובות דף ל ע"א=>Ketubot 30a}; {שבת י ח=>Mishnah Shabbat 10:8})')
        for line in cases:
            self.assertEqual(self.targets(line), ['Ketubot 30a'], line)
        self.assertEqual(self.targets('וכתב החזו"א ({כתובות דף ל ע"א=>Ketubot 30a}, {לא ע"ב=>Ketubot 31b})'),
                         ['Ketubot 30a', 'Ketubot 31b'])
        # "כה. ה." is siman and sub-siman; a lone "כה." shows a page.
        self.assertEqual(self.targets('וכתב החזו"א ({כתובות כה.=>Ketubot 25a} ה.) ועוד'), [])
        self.assertEqual(self.targets('וכתב החזו"א ({כתובות כה.=>Ketubot 25a}) ועוד'), ['Ketubot 25a'])

    def test_a_mishnah_cited_by_its_page(self):
        book = lb.BookKey('MoreBooks', 'מיקרופדיה תלמודית')
        printed = Ref.text
        heads = {'Shabbat 9b': 'גְּמָ׳ דבר מַתְנִי׳ '}  # and it runs on to 10a
        mock.patch.object(Ref, 'text', lambda ref, lang='he': NS(
            text=printed(ref, lang).text, as_string=lambda: heads.get(ref.normal(), '') + printed(ref, lang).as_string())).start()
        for line, *expected in (
                ('הנה ({משנה שבת ב א=>Mishnah Shabbat 2:1}, {@שם ח ב=>Mishnah Shabbat 8:2}) ועוד', 'Shabbat 2a', 'Shabbat 8b'),
                ('הנה (כן משמע ממשנה {שבת ב א=>Shabbat 2a}) ועוד', 'Shabbat 2a'),
                ('הנה (כן כתב {משנה שבת ב א=>Mishnah Shabbat 2:1}) ועוד', 'Shabbat 2a'),
                ('הנה ({משנה שבת ז א=>Mishnah Shabbat 7:1}, {@שם א ו=>Mishnah Shabbat 1:6}) ועוד', 'Mishnah Shabbat 7:1', 'Mishnah Shabbat 1:6'),
                ('הנה ({משנה שבת ט ב=>Mishnah Shabbat 9:2}) ועוד', 'Shabbat 9b'),
                ('הנה ({משנה שבת י א=>Mishnah Shabbat 10:1}) ועוד', 'Shabbat 10a'),
                ('הנה ({משנה שבת פ"ב מ"א=>Mishnah Shabbat 2:1}) ועוד', 'Mishnah Shabbat 2:1'),
                ('הנה ({משנה שבת ב ג=>Mishnah Shabbat 2:3}) ועוד', 'Mishnah Shabbat 2:3'),
                ('הנה ({משנה תמיד ד ב=>Mishnah Tamid 4:2}) ועוד', 'Mishnah Tamid 4:2'),
                ('הנה בספר ({משנה שבת ב א=>Mishnah Shabbat 2:1}) ועוד', 'Shabbat 2a'),
                ('הנה ({משנה כלים ב א=>Mishnah Kelim 2:1}) ועוד', 'Mishnah Kelim 2:1')):
            with self.subTest(line=line), mock.patch.object(self, 'book', book):
                self.assertEqual(self.targets(line), expected)
        self.assertEqual(self.targets('הנה ({משנה שבת ב א=>Mishnah Shabbat 2:1}) ועוד'), ['Mishnah Shabbat 2:1'])

    def test_a_verse_quoted_goes_on_past_the_gemara(self):
        quote = words("Genesis 6:7")
        self.same((f'נאמר ({{בראשית ו, ו=>Genesis 6:6}}) וכן ({{שבת לא ע"א=>Shabbat 31a}}) אף שנאמר {quote} ({{@שם ז=>Genesis 6:7}}) ועוד',
                   'Genesis 6:6', 'Shabbat 31a', 'Genesis 6:7'))
        self.assertEqual(self.targets('נאמר (בראשית ו, ו) וכן (שבת לא ע"א) אף שנאמר (שם ז) ועוד'), ['Genesis 6:6', 'Shabbat 31a'])
        self.assertEqual(self.targets(f'נאמר (בראשית ו, ו) וכן (שבת לא ע"א) והיה (טו כד) ונאמר {quote} (שם ז) ועוד'),
                         ['Genesis 6:6', 'Shabbat 31a'])
        self.assertEqual(self.targets(f'נאמר (בראשית ו, ו) וכן (שבת לא ע"א) והיה (כל זה) ונאמר {quote} (שם ז) ועוד'),
                         ['Genesis 6:6', 'Shabbat 31a', 'Genesis 6:7'])

    def test_a_sham_before_a_linked_item(self):
        self.assertEqual(self.targets('הנה ({שבת לא ע"א=>Shabbat 31a}) ועוד (שם; {בראשית ו, ו=>Genesis 6:6}) ועוד'),
                         ['Shabbat 31a', 'Genesis 6:6', 'Shabbat 31a'])
        self.assertEqual(self.targets('הנה ({שבת לא ע"א=>Shabbat 31a}) ועוד (שם {בראשית ו, ו=>Genesis 6:6}) ועוד'),
                         ['Shabbat 31a', 'Genesis 6:6'])

    def test_who_wrote_on_the_rambam_keeps_the_link_to_him(self):
        code = 'Mishneh Torah, Sabbath 6:3'
        mock.patch.dict(CHAPTERS, {'Mishneh Torah, Sabbath': 30}).start()
        for writer, kept in (('וה"ה', True), ('והכס"מ', True), ('והלחם משנה', True), ('ועוד', False), ('ורש"י', False)):
            line = f'הנה ({{שבת לא ע"א=>Shabbat 31a}}) וגם ({{שבת ו ג=>{code}}}) ועוד (בד"ה אמר) {writer} ({{@שם=>{code}}}) ועוד'
            self.assertEqual(self.targets(line), ['Shabbat 31a'] + [code] * (1 + kept), writer)

    def test_odd_signs_after_a_midrash(self):
        for odd in ('ח, ה, p', 'ח/ה', 'ח?', 'ח*', 'ח=ה', '8', 'ח, 5', 'ח\u200f'):
            self.targets(f'איתא בבראשית רבה ({odd}) ועוד')

    def test_a_page_beside_its_tractate_is_read_again(self):
        """The resolver's page is not the printed one, or of another tractate."""
        for line, target in (('כדאיתא בשבת ({דף ל=>Yevamot 40}) ועוד', 'Shabbat 30'),
                             ('כדאיתא בשבת ({#ל.=>Shabbat 40a}) ועוד', 'Shabbat 30a')):
            self.assertEqual(self.targets(line), [target], line)

    def test_a_page_that_may_be_two(self):
        self.assertEqual(self.targets('כדאיתא בברכות ({#ד\' ב\'=>Berakhot 2}) ועוד'), [])
        self.assertEqual(self.targets('כדאיתא בברכות ({דף ד\' ב\'=>Berakhot 2}) ועוד'), ['Berakhot 4b'])
        # The words are of the tractate printed, not of the one the resolver went on from.
        line = f'כדאיתא בשבת ({{#ד\' ב\'=>Ketubot 2}}) {words("Shabbat 4b:1")} ועוד'
        self.assertEqual(self.targets(line), ['Shabbat 4b'])

    def test_a_page_that_is_not_the_printed_one_and_no_tractate_beside_it(self):
        line = 'הנה ({שבת לא ע"א=>Shabbat 31a}) וראה ({#דף ל ע"א=>Shabbat 40b}) ועוד ({@שם=>Shabbat 40b})'
        self.assertEqual(self.targets(line), ['Shabbat 31a'])

    def test_the_reading_of_a_dropped_citation_does_not_come_back(self):
        for line, *expected in (
                ('הנה ({משלי כה ז=>Proverbs 25:7} {@וצט=>Proverbs 25:7}) ועוד בזה ({בקרא שם=>Proverbs 25:7})', 'Proverbs 25:7'),
                ('הנה ({תהלים פ\' ב\'=>Psalms 2}) ועוד בזה ({בקרא שם=>Psalms 2})',),
                ('וכתב החזו"א ({שבת י ח=>Mishnah Shabbat 10:8}) ועוד ({במשנה שם=>Mishnah Shabbat 10:8})',)):
            self.assertEqual(self.targets(line), expected, line)

    def test_a_mark_in_the_bracket_of_a_midrash_stops_nothing(self):
        for mark in ('*', 'א*', 'פרק 5', 'Vilna', '<', '…'):
            with self.subTest(mark=mark):
                line = f'ובבראשית רבה ({mark}) וכן (סוטה ל ע"א) ועוד (שם לא ע"א)'
                self.assertEqual(self.targets(line), ['Sotah 30a', 'Sotah 31a'])

    def test_the_model_read_the_rejected_address(self):
        """"(old) [new]": the link, over both, is to the new one; and so is what goes on from it."""
        for lines, expected in (
                (['{בסוטה (ח.=>Sotah 8a}) [ט:] ועוד [שם]', 'ועוד ({@שם ע"א=>Sotah 8a})'], ['Sotah 9b', 'Sotah 9b', 'Sotah 9a']),
                (['{בסוטה (ח.=>Sotah 8a}) [{#ט:=>Sotah 9b}] ועוד'], ['Sotah 9b']),  # the model read both
                (['{מאירי ברכות (ח ע"א=>Meiri on Berakhot 8a}) [ט ע"ב] ועוד'], ['Meiri on Berakhot 9b']),
                (['{בבראשית (ד\' ב\'=>Genesis 4:2}) [י"ז ז\'] ועוד ({@שם=>Genesis 4:2})', '({@שם ט=>Genesis 4:9})'],
                 ['Genesis 17:7', 'Genesis 17:7', 'Genesis 17:9']),
                (['{בתהלים (פ"ו ט\'=>Psalms 86:9}) [פ"ט ז\'] ועוד'], ['Psalms 89:7']),
                (['{בתהלים (פ\' ט\'=>Psalms 80:9}) [ל"ז ט\'] ועוד'], ['Psalms 37:9']),
                (['{בתהלים (פ"ו א\'=>Psalms 86:1}) [מ"ו ד\'] ועוד'], ['Psalms 46:4']),
                # The numbers of the link are not those corrected: which place it is is not known.
                (['{בבראשית (ד\' ב\'=>Genesis 5:2}) [י"ז ז\'] ועוד'], []),
                (['{בסוטה (ל ע"ב=>Sotah 30b}) [ע"א] ועוד'], ['Sotah 30a']),
                (['{סוטה (ל\' ע"ב) [ל"א ע"א]=>Sotah 30b} ועוד'], ['Sotah 31a']),  # the model read over both
                (['{סוטה (ל\' ע"ב) [ל"א ע"א]=>Sotah 31a} ועוד'], ['Sotah 31a']),
                (['{בשו"ע או"ח (סימן קפ"ב=>Shulchan Arukh, Orach Chayim 182}) [ס"ה] ועוד'], ['Shulchan Arukh, Orach Chayim 182']),
                (['{בשו"ע או"ח (קע"ד=>Shulchan Arukh, Orach Chayim 174}) [ס"ב] יין פוטר'], ['Shulchan Arukh, Orach Chayim 174']),
                (['{בשו"ע או"ח (קע"ד=>Shulchan Arukh, Orach Chayim 174}) [צ"ל ק"ד] ועוד'], ['Shulchan Arukh, Orach Chayim 104']),
                (['{בכתובות (ע"ג ע"ב=>Ketubot 73b}) [ת"ש] ועוד'], ['Ketubot 73b']),  # a word
                (['{בתהלים (קי"ט=>Psalms 119}) [קס"ה] ועוד'], ['Psalms 119']),  # no such psalm: the verse is added
                # Another citation, and a side added.
                (['({סוטה ח ע"א=>Sotah 8a}) [{שבת לא ע"א=>Shabbat 31a}]'], ['Sotah 8a', 'Shabbat 31a']),
                (['{בסוטה (ח=>Sotah 8}) [ע"ב] ועוד'], ['Sotah 8'])):
            with self.subTest(lines=lines):
                self.assertEqual(self.targets(*lines), expected)

    def test_a_correction_leaves_the_address_after_it(self):
        for line in ('הנזכרים מסוגיות כתובות (דמ"ב) [עב:] ויבמות (דף י"ב ע"ב), דהאומר',
                     'על דברי מהרימ"ט הנזכרים מסוגיות כתובות (דמ"ב) [עב:] ויבמות (דף י"ב ע"ב), דהאומר'):
            with self.subTest(line=line):
                self.assertIn('Yevamot 12b', [record[3] for record in self.link(NS(lines=[line]), NOTHING)])

    def test_a_line_does_not_link_to_itself(self):
        self.book = lb.BookKey('Sefaria', 'ספר')
        for own, line in (('Genesis 6:6', 'הנה (בראשית ו, ו) ועוד'), ('Berakhot 30a', 'הנה (ברכות ל ע"א) ועוד'),
                          ('Genesis 6:6', 'הנה בבראשית ({#ו, ו=>Exodus 6:6}) ועוד')):
            for place, expected in ((own, []), ('Genesis 9:9', [own])):
                with (self.subTest(line=line, place=place), mock.patch.object(
                        sys.modules[__name__], 'rows', lambda lines: [(at, text, place) for at, text in enumerate(lines)])):
                    self.assertEqual(self.targets(line), expected)

    def test_a_word_that_is_no_portion_moves_no_place(self):
        line = 'הנה ({שבת ל ע"א=>Shabbat 30a}) ועוד {שלח=>Numbers 13-15} ואמר (שם לא ע"א)'
        self.assertEqual(self.targets(line), ['Shabbat 30a', 'Shabbat 31a'])

    def scripture(self, verses):
        """Stand these verses (and the chapters they are of) in the library, with an index of their words."""
        texts = dict(verses)
        for normal, text in verses.items():
            chapter = normal.split(':')[0]
            texts[chapter] = f'{texts.get(chapter, "")} {text}'.strip()
        books = {}
        for normal, text in verses.items():
            books.setdefault(normal.rpartition(' ')[0], []).append((normal, ' '.join(map(lb._skeleton_word, text.split()))))
        index = lb._skeleton_index_from(books)
        mock.patch.object(lb, '_tanakh_ref_words', lambda normal: tuple(texts.get(normal, '').split())).start()
        mock.patch.object(lb, '_tanakh_skeleton_index', lambda: index).start()

    def test_a_quotation_of_the_target_is_stronger_than_a_doubt(self):
        self.scripture({
            'Proverbs 9:3': 'שלחה נערתיה תקרא על גפי מרמי קרת', 'Proverbs 9:14': 'וישבה לפתח ביתה על כסא מרמי קרת',
            'Exodus 21:33': 'וכי יכרה איש בר ולא יכסנו ונפל שמה שור או חמור', 'Exodus 21:34': 'בעל הבור ישלם והמת יהיה לו'})
        for text, expected in (
            ('{בפסוק ג\'=>Proverbs 9:3} כתיב "על גפי"', ['Proverbs 9:3']),
            ('{בפסוק ג\'=>Proverbs 9:3} כתיב עַל־גַּפֵּי וכו\'', ['Proverbs 9:3']),
            ('{בפסוק ג\'=>Proverbs 9:3} כתיב הכי', []),
            ('{שמות כ"א=>Exodus 21} והמת יהיה לו דדרשינן ליה [שם] מי שהמיתה שלו, ועוד דכתיב [{@שם=>Exodus 21}] ונפל שמה',
             ['Exodus 21', 'Exodus 21']),
            ('{שמות כ"א=>Exodus 21} דדרשינן ליה [שם] מי שהמיתה שלו, ועוד [שם]', ['Exodus 21']),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.targets(text), expected)

    def test_a_psalm_beside_another_book_marked_the_same_way(self):
        self.scripture({'Psalms 80:2': 'רעה ישראל האזינה נהג כצאן יוסף', 'Psalms 2:1': 'למה רגשו גוים',
                        'Psalms 1:1': 'אשרי האיש אשר לא הלך', 'Isaiah 1:3': 'ישראל לא ידע'})
        for text, expected in (
            ("בס' שמואל פ' א', בכתובים {בס' תלים פ' א'=>Psalms 1}, בתלמוד", ['Psalms 1']),
            ("{בתהלים פ' ב'=>Psalms 80:2}, ובישעיה פ' ה'", ['Psalms 2']),
            ("בס' שמואל פ' א' ועוד {בתהלים (פ' ב'=>Psalms 80:2}) רעה ישראל האזינה", ['Psalms 80:2']),
            # One common word of either psalm is no quotation.
            ("בס' שמואל פ' א', בכתובים {בס' תלים פ' א'=>Psalms 1}, לא מיבעי", ['Psalms 1']),
            ("בס' שמואל פ' א', בכתובים {בס' תלים פ' ב'=>Psalms 2}, ישראל קדושים", ['Psalms 2']),
            ("בס' שמואל פ' א' ועוד {בתהלים (פ' ב'=>Psalms 80:2}) כצאן יוסף", ['Psalms 80:2']),
            ("כמו שנאמר {בתהלים פ' ב'=>Psalms 80:2} ע\"ש", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.targets(text), expected)

    def pages_of(self, titles):
        """Stand the words of these tractates' pages, as quotations are looked for in a whole tractate."""
        held = {title: {2 * daf - (side == 'a'): [lb._page_word(word) for word in words(f'{title} {daf}{side}:1').split()]
                        for daf in range(2, PAGES[title] + 1) for side in 'ab'} for title in titles}
        mock.patch.object(lb, '_tractate_page_words', lambda title: (held.get(title, {}), {})).start()

    def test_a_quotation_proves_the_page_it_is_on_and_the_citation_it_is_beside(self):
        """An undecided "בבבלי (דף ל ע"א)" is the tractate that has the words beside it on that very side of the daf,
        unless another citation stands between them, or prints the same page and may own them."""
        titles = [title for title in PAGES if ' on ' not in title and title != 'Bava Metzia']
        self.pages_of(titles)
        for seed in range(SEED, SEED + BOOKS):
            rng = random.Random(seed)
            title, other = rng.sample(titles, 2)
            daf, side, name = rng.randint(3, 48), rng.choice('ab'), NAMES[title][0]
            page, back = f'{daf}{side}', f"{daf}{'ba'[side == 'b']}"
            form = lb._QUOTE_HTML_TAG_RE.sub('', rng.choice(page_forms(daf, side, rng)))
            open_, shut = rng.choice(('()', '[]'))
            cite = f'בבבלי {open_}{{#{form}=>' + '|'.join(rng.sample([f'{title} {page}', f'{other} {page}'], 2)) + f'}}{shut}'
            named = f'ב{name} {open_}{form}{shut}'
            far = f'ב{name} {open_}{numeral(daf + 1)} ע"א{shut}'

            def quote(place):
                held, size = words(f'{title} {place}:1').split(), rng.randint(3, 8)
                at = rng.randint(0, 8 - size)
                return ' '.join(held[at:at + size])
            for text, linked in (
                    (f'{cite} {quote(page)} ועוד', True), (f'{quote(page)} {cite} ועוד', True),
                    (f'<b>{cite}</b> {quote(page)} ועוד', True),
                    (f'{cite} (להאי) [בהאי] {quote(page)} ועוד', True), (f"{quote(page)} כדפי'[רשתי] {cite}", True),
                    (f'{cite} {quote(back)} ועוד', False), (f'{quote(back)} {cite} ועוד', False),
                    (f'{cite} {quote(f"{daf + 1}a")} ועוד', False),
                    (f'{cite} ועוד {named} {quote(page)}', False), (f'{cite} ועוד {far} {quote(page)}', False),
                    (f'{named} {quote(page)} וכן {cite}', False), (f'{quote(page)} {named} וכן {cite}', False)):
                with self.subTest(seed=seed, text=text):
                    start = text.index(cite.partition('{')[0])
                    found = [link for link in self.links(text) if start <= link[1] < start + len('בבבלי (') + len(form)]
                    self.assertEqual([link[3].partition(':')[0] for link in found], [f'{title} {page}'] * linked)

    def test_a_page_that_its_quotation_is_not_on(self):
        """"(ברכות י"ג ע"ב) היה קורא בתורה", which is on 13a, is linked to the page printed; one whose quotation is further off is not linked."""
        titles = [title for title in PAGES if ' on ' not in title and title != 'Bava Metzia']
        mock.patch.object(lb, '_book_chapters', lambda title: ((Ref(f'{title} 2a-{PAGES[title]}b'), frozenset()),)).start()
        self.pages_of(titles)
        for seed in range(SEED, SEED + BOOKS):
            rng = random.Random(seed)
            title, daf, side = rng.choice(titles), rng.randint(5, 46), rng.choice('ab')  # "ד' ע"ב" is 4b or 72
            at = 2 * daf - (side == 'a')
            pages = [f"{title} {(n + 1) // 2}{'a' if n % 2 else 'b'}" for n in (at - 1, at, at + 1)]
            back, here, over = (words(f'{page}:1') for page in pages)
            cite = f'({NAMES[title][0]} {rng.choice(page_forms(daf, side, rng))})'
            for quoted, linked in (
                    (here, [pages[1]]), ('', [pages[1]]), ('ועוד אמרו בזה', [pages[1]]), (back, [pages[1]]), (over, [pages[1]]),
                    (f'{here.split()[-1]} {over}', [pages[1]]), (f"{' '.join(here.split()[-3:])} {over}", [pages[1]]),
                    (' ועוד '.join(back.split()), [pages[1]]),  # retold, not quoted
                    (words(f'{title} {daf + 3}a:1'), [])):
                with self.subTest(seed=seed, cite=cite, quoted=quoted):
                    self.assertEqual([target.partition(':')[0] for target in self.targets(f'אמרו {cite} {quoted}')],
                                     linked)

    def test_an_extract_is_cited_by_the_page_it_begins_on(self):
        """A line that quotes from the end of one page into the next and closes with "(דף ל ע"א)" is of the first, in the
        tractate that has its opening; not where the line prints another source, or names one before the bracket."""
        titles = [title for title in PAGES if ' on ' not in title and title not in ('Bava Metzia', 'Shabbat', 'Berakhot')]
        self.pages_of(titles)
        for seed in range(SEED, SEED + BOOKS):
            rng = random.Random(seed)
            title, other, third = rng.sample(titles, 3)
            daf, side = rng.randint(5, 46), rng.choice('ab')
            page, over = f'{title} {daf}{side}', f"{title} {daf + (side == 'b')}{'ba'[side == 'b']}"
            form = lb._QUOTE_HTML_TAG_RE.sub('', rng.choice(page_forms(daf, side, rng)))
            cite = '({#%s=>%s})' % (form, '|'.join(rng.sample([page, f'{other} {daf}{side}'], 2)))
            extract = f"{' '.join(words(f'{page}:1').split()[rng.randint(0, 4):])} {words(f'{over}:1')}"
            for text, linked in (
                    (f'{extract}... {cite}', True), (f'{extract} {cite}.', True), (f'<b>{extract}</b>... {cite}, וראה שם עוד', True),
                    (f'{extract} וכן בבבלי {cite}', False), (f'{extract} וכן ב{NAMES[third][0]} {cite}', None),
                    (f'{extract}, ובירושלמי אמרו {words("Shabbat 9a:1")} {cite}', False)):
                with self.subTest(seed=seed, text=text):
                    self.assertEqual([target.partition(':')[0] for target in self.targets(text) if f' {daf}{side}' in target],
                                     [f'{third} {daf}{side}'] if linked is None else [page] * linked)

    def test_a_siman_with_a_seif_after_a_responsum(self):
        """"שו"ת חת"ס (או"ח סי' נ"ט) ... בסי' שי"ח סעיף י"ג": the siman after a responsum's is one too, but not with a se'if."""
        code = 'Shulchan Arukh, Orach Chayim'
        first = "בשו\"ת חת\"ס ({או\"ח סי' נ\"ט=>%s 59}) ועוד " % code
        self.assertEqual(self.targets(first + "({#סי' ס\"ב=>%s 62}) בזה" % code), [])
        self.assertEqual(self.targets(first + "({#סי' ס\"ב סעיף י\"א=>%s 62:11}) בזה" % code), [f'{code} 62:11'])

    def test_the_rashbam_wrote_on_no_other_tractate(self):
        mock.patch.dict(PAGES, {'Bava Batra': 176, 'Bava Kamma': 119, 'Rashbam on Bava Batra': 176}).start()
        mock.patch.dict(NAMES, {'Bava Batra': ('ב"ב', 'בבא בתרא'), 'Bava Kamma': ('ב"ק', 'בבא קמא')}).start()
        text = ('כתב {הרשב"ם ב"ב קיג:=>Rashbam on Bava Batra 113b} ועוד {ב"ק צ.=>Bava Kamma 90a} ופירש {הרשב"ם שם=>Rashbam on Bava Batra 113b} בזה')
        self.assertEqual(self.targets(text), ['Rashbam on Bava Batra 113b', 'Bava Kamma 90a', 'Rashbam on Bava Batra 113b'])

    def test_both_sides_of_a_daf(self):
        for text, expected in (
                ('אמרו ({שבת לא א=>Shabbat 31a} וב)', ['Shabbat 31']), ('אמרו ({שבת לא א=>Shabbat 31a} {#וב=>Shabbat 31b})', ['Shabbat 31']),
                ('אמרו ({שבת לא א=>Shabbat 31a} ובו)', ['Shabbat 31a']), ('אמרו ({שבת לא א=>Shabbat 31a} וב, ג)', ['Shabbat 31']),
                ('אמרו ({שבת לא א=>Shabbat 31a}) וב', ['Shabbat 31a'])):
            with self.subTest(text=text):
                self.assertEqual(self.targets(text), expected)

    def test_see_opens_another_source(self):
        """"ברש"י בסוף הדף וע' זבחים (קטז:)": the page after "see" is not the writer's."""
        for see in ("וע'", 'ועיין', 'וראה'):
            text = f'ועוד כתב המאירי בסוף הדף {see} {{ברכות (ל ע"ב=>Berakhot 30b}}) בזה'
            with self.subTest(text=text):
                self.assertEqual(self.targets(text), ['Berakhot 30b'])
        self.assertEqual(self.targets('ועוד כתב המאירי {ברכות (ל ע"ב=>Berakhot 30b}) בזה'), ['Meiri on Berakhot 30b'])

    def test_a_book_whose_name_is_what_the_verse_says(self):
        verse = {'Genesis 49:9': 'גור אריה יהודה מטרף בני עלית', 'Deuteronomy 33:25': 'ברזל ונחשת מנעלך', 'Genesis 6:6': 'וינחם',
                 'Psalms 19:8': 'תורת יהוה תמימה משיבת נפש'}
        names = {'גור אריה': ('Gur Aryeh on %s',), 'ברכת אשר': ('Birkat Asher on %s',), 'תורה תמימה': ('Torah Temimah on %s',)}
        table = {book: {name: tuple(one % book for one in titles) for name, titles in names.items()} for book in ('Genesis', 'Deuteronomy', 'Psalms')}
        mock.patch.object(lb, '_pa_commentaries', lambda: (table, frozenset(names), frozenset({'בראשית', 'דברים', 'תהלים'}))).start()
        mock.patch.dict(CHAPTERS, {one % book: 60 for titles in names.values() for one in titles for book in table}).start()
        mock.patch.object(lb, '_hebrew_ref_words', lambda normal: tuple(verse.get(normal, '').split())).start()
        mock.patch.object(lb, '_pa_books', lambda: (frozenset(names), frozenset())).start()
        for text, expected in (
                ('יהודה הנמשל לגור אריה ({בראשית מט, ט=>Genesis 49:9}) בזה', ['Genesis 49:9']),
                ('ולכך נקראת התורה תמימה ({תהלים יט, ח=>Psalms 19:8}) בזה', ['Psalms 19:8']),
                ('וכתב התורה תמימה ({תהלים יט, ח=>Psalms 19:8}) בזה', ['Torah Temimah on Psalms 19:8']),
                ('וכתב הגור אריה ({בראשית ו, ו=>Genesis 6:6}) בזה', ['Gur Aryeh on Genesis 6:6'])):
            with self.subTest(text=text):
                self.assertEqual(self.targets(text), expected)

    def shared_page(self, titles, rng):
        """Two pages of two tractates that hold one phrase, and a third page: the phrase and the three places."""
        clear_caches()
        title, other = rng.sample(titles, 2)
        daf, far, side = rng.randint(6, 24), rng.randint(26, 46), rng.choice('ab')  # "ד' ע\"ב" may be 72
        page, beside = f'{title} {daf}{side}', f'{other} {far}{rng.choice("ab")}'
        phrase = ' '.join(own_words(f'phrase {page}').split()[:6])
        for place in (page, beside):
            SHARED[f'{place}:1'] = f"{' '.join(own_words(f'{place}:1').split()[:4])} {phrase} {own_words(f'{place}:1').split()[-1]}"
        self.pages_of(titles)
        return phrase, page, beside

    def test_a_phrase_of_two_pages_is_of_the_source_it_stands_beside(self):
        """The words after "בבבלי (דף ל ע"א) ועוד בסוטה דף כב ע"ב" prove nothing of the first address, however the second
        is printed and whether or not the model read it; nor do words that the next citation's page holds as well."""
        titles = [title for title in PAGES if ' on ' not in title and title not in ('Bava Metzia', 'Shabbat', 'Berakhot')]
        for seed in range(SEED, SEED + BOOKS):
            rng = random.Random(seed)
            phrase, page, beside = self.shared_page(titles, rng)
            (title, place), (other, far) = page.split(), beside.split()
            daf, side, far, turn = int(place[:-1]), place[-1], int(far[:-1]), far[-1]
            third = rng.choice([one for one in titles if one not in (title, other)])
            form = lb._QUOTE_HTML_TAG_RE.sub('', rng.choice(page_forms(daf, side, rng)))
            cite = 'בבבלי ({#%s=>%s})' % (form, '|'.join(rng.sample([page, f'{third} {place}'], 2)))
            name, address = NAMES[other][0], rng.choice(page_forms(far, turn, rng))
            source = rng.choice((f'בסוף {name} {address}', f'ב{name} {address}', f'וב{name}, {address}', f'{name} {address}', f'ב{name} ({address})'))
            for text, linked in (
                    (f'{cite} {phrase} ועוד', True), (f'{phrase} {cite} ועוד', True),
                    (f'{cite} {phrase}. ועוד בירושלמי', True),
                    (f'{cite} ועוד {source} {phrase}', False), (f'{source} {phrase} וכן {cite}', False),
                    (f'{cite} {phrase} {source} ועוד', False), (f'{phrase} {source} וכן {cite}', False),
                    *((f'{cite} {source} {phrase}', False) for source in (
                        f'ועוד במסכת {name}', f'ובריש {name}', f"ובגמ' ד{name}", f'ועיין {name} {numeral(far, bare=True)}, ב', f'וב{name} אמרו',
                        "ובתוס' כתבו", 'וברמב"ם', 'ובב"ר', 'ובספרי', "ובמס' אבות")),
                    *((f'{phrase} {source} וכן {cite}', False) for source in (f'במסכת {name}', f"בפ\"ג ד{name}", f'דאמרינן ב{name}')),
                    (f'{cite} ובירושלמי {phrase}', False), (f"{cite} ובפ\"ב ד{name} {phrase}", False),
                    (f'{cite} ועיין ב{NAMES[third][0]} {phrase}', False)):
                with self.subTest(seed=seed, text=text):
                    start = text.index('בבבלי')
                    found = [link for link in self.links(text) if start <= link[1] < start + len('בבבלי (') + len(form)]
                    self.assertEqual([link[3].partition(':')[0] for link in found], [page] * linked)

    def test_a_printed_amud_is_not_moved_to_the_one_beside_it(self):
        """What is quoted beside "(ע"ז ו ע"ב)" may be on 7a: the page is the one the writer printed."""
        titles = [title for title in PAGES if ' on ' not in title and title not in ('Bava Metzia', 'Shabbat', 'Berakhot')]
        mock.patch.object(lb, '_book_chapters', lambda title: ((Ref(f'{title} 2a-{PAGES[title]}b'), frozenset()),)).start()
        for seed in range(SEED, SEED + BOOKS):
            rng = random.Random(seed)
            phrase, page, beside = self.shared_page(titles, rng)
            title, place = page.split()
            at = 2 * int(place[:-1]) - (place[-1] == 'a') + rng.choice((-1, 1))
            daf, side = (at + 1) // 2, 'a' if at % 2 else 'b'
            printed, name = f'{title} {daf}{side}', NAMES[title][0]
            cite = f'({name} {rng.choice(page_forms(daf, side, rng))})'
            other, far = beside.split()
            source = f'{NAMES[other][0]} {rng.choice(page_forms(int(far[:-1]), far[-1], rng))}'
            held = own_words(f'{printed}:1').split()
            for text, target in (
                    (f'אמרו {cite} {phrase} ועוד', printed), (f'אמרו {cite} {phrase}. ועוד ב{source}', printed),
                    (f'אמרו {cite} {phrase} (שם)', printed),
                    (f"{' '.join(held[2:5])} כדאיתא {cite} {phrase} ועוד", printed),
                    (f"{' '.join(held[:3])} {cite} ועוד {phrase}", printed),
                    (f'אמרו {cite} ועוד ב{source} {phrase}', printed), (f'אמרו {cite} ועוד {phrase} ({source})', printed),
                    (f'אמרו {cite} ובתוספתא {phrase}', printed), (f"אמרו {cite} ובפ\"ג ד{NAMES[other][0]} {phrase}", printed)):
                with self.subTest(seed=seed, text=text):
                    found = [link for link in self.links(text) if link[1] <= text.index(cite) + 1 < link[2]]
                    self.assertEqual([link[3].partition(':')[0] for link in found], [target])

    def test_the_quotation_after_the_next_source_as_printed(self):
        """A line of a book on Menachot, and "לעולם יעסוק אדם בתורה", which Shabbat 30a and Sotah 22b both hold."""
        clear_caches()
        phrase, learned = 'אם השבח יתר על ההוצאה נותן לו', 'לעולם יעסוק אדם בתורה ובמצות'
        SHARED.update({'Ketubot 6b:1': 'ויתיב נמי קמיה דרב הונא ואמר ליה', 'Ketubot 7a:1': f'{phrase} את ההוצאה',
                       'Yevamot 102a:1': f'{phrase} הוצאה', 'Shabbat 30a:1': f'{learned} קודם שימות',
                       'Sotah 22b:1': f'{learned} אף על פי שלא לשמה'})
        titles = ('Ketubot', 'Yevamot', 'Shabbat', 'Sotah')
        self.pages_of(titles)
        mock.patch.object(lb, '_book_chapters', lambda title: ((Ref(f'{title} 2a-{PAGES[title]}b'), frozenset()),)).start()
        books = tuple((title, names, lb._book_chapters(title) if title in titles else chapters)
                      for title, names, chapters in lb._bavli_chapter_books())
        mock.patch.object(lb, '_bavli_chapter_books', lambda: books).start()
        for text, linked in (
                (f"ויתיב נמי קמיה דרב הונא כדאיתא בכתובות [ו' ע\"ב] ובהגוזל קמא הל' {phrase} [יבמות ק\"ב ע\"א]", 'Ketubot 6b'),
                (f"כדאיתא בכתובות [ו' ע\"ב] {phrase} את ההוצאה", 'Ketubot 6b'),
                (f'בבבלי ({{#דף ל ע"א=>Shabbat 30a|Sotah 30a}}) ועוד בסוטה דף כב ע"ב {learned}', None),
                (f'בבבלי ({{#דף ל ע"א=>Shabbat 30a|Sotah 30a}}) ועוד בסוטה (דף כב ע"ב) {learned}', None),
                (f'בבבלי ({{#דף ל ע"א=>Shabbat 30a|Sotah 30a}}) {learned} קודם שימות', 'Shabbat 30a')):
            with self.subTest(text=text):
                found = [link[3].partition(':')[0] for link in self.links(text)]
                self.assertEqual([one for one in found if one not in ('Yevamot 102a', 'Sotah 22b')], [linked] if linked else [])

    def test_what_prints_a_source(self):
        for text, printed in (
                ('ירמיה הכה ואמר היו צריה', ''), ('שלחו לאבוה דשמואל הלין חורי', ''), ('קול קורא במדבר פנו דרך', ''),
                ('ולפ"ז שמואל שם אהא דמקשה', ''), ("ד' מאות זוז ושבת היא", ''), ('כמו שכתבתי בספרי הגדול', ''),
                # not a page, a chapter or a siman: "חו"ל", "ע"מ", "ריב"ז", "this chapter", "so-and-so", Rashi's commentary
                ('ערלה בחו"ל הלמ"מ', ''), ('נזיר ע"מ שאהא שותה', ''), ('וכשחלה ריב"ז נכנסו', ''), ("ואשנה פרק זה וכו'", ''),
                ('באמצע הפרק פוסק', ''), ('בין פרק לפרק שואל', ''),
                ("איש פ' בני בכורי", ''), ("האמור בפ' מכשף", ''), ("סגי בסימן א' לא", ''), ('קידושין פ"ה וחזרה בה', ''),
                ('בפ"ה מ"ד תנן', 'בפ"ה'), ("עיין בסימן ל' שם", "בסימן ל'"),
                ('ועוד בסוטה דף כב ע"ב לעולם', 'בסוטה דף כב ע"ב'), ('ובירושלמי אמרו', 'ובירושלמי'), ('וכן במשלי ט, ג אמר', 'במשלי ט, ג'),
                ("וכן בישעיה מ' ג' אמר", "בישעיה מ' ג'"), ('ועיין ברכות כז. אמרו', 'ברכות כז.'), ("ובספרי פ' ראה אמרו", "ובספרי פ' ראה")):
            with self.subTest(text=text):
                sources = lb._printed_sources(text, 0, len(text))
                self.assertEqual(text[sources[0].start:sources[-1].end] if sources else '', printed)

    def test_a_chapters_name_that_is_ordinary_words(self):
        chapters = frozenset(('יום טוב', 'יום הכפורים', 'תפלת השחר', 'במה מדליקין', 'כל כתבי'))
        with mock.patch.object(lb, '_printed_source_names', return_value=({}, chapters)):
            for text, printed in (
                    ('ביצה שנולדה ביום טוב בית שמאי אומרים', ''), ('שלא יתפלל בתפלת השחר אלא', ''),
                    ('וביום טוב מותר', ''), ('וביום הכפורים. דבר', ''), ('כדאיתא ביום הכפורים (דף פו)', 'ביום הכפורים (דף פו)'), ('כדאיתא ביום טוב (דף לב)', 'ביום טוב (דף לב)'),
                    ('ובתפלת השחר אמרינן הכי', 'ובתפלת השחר'), ('כדאיתא בבמה מדליקין דאמר', 'בבמה מדליקין')):
                with self.subTest(text=text):
                    sources = lb._printed_sources(text, 0, len(text))
                    self.assertEqual(text[sources[0].start:sources[-1].end] if sources else '', printed)

    def test_a_quotation_touches_its_address_past_the_talmuds_opening(self):
        page = lambda text: f" {' '.join(map(lb._page_word, lb.hebrew_quote_words(text)))} "
        own = page('בעי הלל יש מוקצה לחצי שבת או אין מוקצה, בית שמאי אומרים אין מוליכין את הטבח ואת הסכין אצל בהמה ולא בהמה אצל טבח')
        for after, touches in (
                ('יש מוקצה לחצי שבת', True), ('בעא מיניה הלל מרבה יש מוקצה לחצי שבת', True),
                ('בש"א אין מוליכין טבח וסכין אצל בהמה ולא בהמה', True), ('הלכה רווחת בידינו שאין יש מוקצה לחצי שבת', False),
                ('ועוד אמרו יש מוקצה לחצי שבת', False), ('ובתנא דבי אליהו יש מוקצה לחצי שבת', False),
                ('בעא מיניה הלל מרבה דבר אחר לגמרי ולא מצא יש מוקצה לחצי שבת', False)):
            with self.subTest(after=after):
                self.assertEqual(bool(lb._touching_runs((), lb.hebrew_quote_words(after), own)), touches)

    def test_a_quotation_in_marks_is_its_addresss_whole(self):
        address = '(סי\' ח\' ס"ק ח\')'
        for after, own in (
                (' – "ועיין סי\' י"ג שאם נסתבכו קצת ע"ש". ועיין סי\' ל\' שם', ' – "ועיין סי\' י"ג שאם נסתבכו קצת ע"ש". ועיין '),
                (' "ועיין סי\' י"ג שאם נסתבכו', ' "ועיין '),  # the mark is never closed
                (' ועיין סי\' י"ג "שאם נסתבכו קצת"', ' ועיין ')):
            with self.subTest(after=after):
                text = 'כתב ' + address + after
                self.assertEqual(text[4 + len(address):lb._own_words(text, 4, 4 + len(address))[1]], own)

    def test_what_a_writer_says_there_is_no_verse(self):
        """"רש"י ז"ל פירש בחומש (שם יב)" is Rashi there or nothing; "רש"י שנאמר (שם יב)" is the verse."""
        verse = {'Genesis 6:7': words('Genesis 6:7'), 'Genesis 6:6': words('Genesis 6:6')}
        self.scripture(verse)
        for name, reverent, verb, there, address in itertools.product(
                ('רש"י', 'הרי רש"י', 'וכן רש"י'), ('', ' ז"ל'), ('', ' פירש', ' כתב', ' ביאר', ' מפרש'),
                ('', ' שם', ' בחומש', ' בפירושו', ' עה"ת', ' על התורה', ' בפרשת נח'),
                ('בראשית ו ז', 'שם ז')):
            text = f'נאמר ({{בראשית ו, ו=>Genesis 6:6}}) ועוד {name}{reverent}{verb}{there} ({address}) דבר'
            with self.subTest(text=text):
                self.assertIn(self.targets(text), (['Genesis 6:6'], ['Genesis 6:6', 'Rashi on Genesis 6:7']))
            caption = ' '.join(verse['Genesis 6:7'].split()[2:5])
            text = f'נאמר ({{בראשית ו, ו=>Genesis 6:6}}) ועוד {name}{reverent}{verb} בד"ה {caption} ({address}) דבר'
            with self.subTest(text=text):
                self.assertIn(self.targets(text), (['Genesis 6:6'], ['Genesis 6:6', 'Rashi on Genesis 6:7']))
            for said in ('שנאמר', 'דכתיב', 'על הפסוק'):
                text = f'נאמר ({{בראשית ו, ו=>Genesis 6:6}}) ועוד {name}{reverent}{verb} {said} ({address}) {verse["Genesis 6:7"]}'
                with self.subTest(text=text):
                    self.assertEqual(self.targets(text)[1:], ['Genesis 6:7'])

    def test_what_follows_goes_on_from_the_verse(self):
        line = 'וכתב רש"י ({בראשית ו, ו=>Genesis 6:6}) בזה, ועוד נאמר ({@שם ז=>Genesis 6:7})'
        self.assertEqual(self.targets(line), ['Rashi on Genesis 6:6', 'Genesis 6:7'])
        line = 'וכתב המאירי ({ברכות ל ע"ב=>Berakhot 30b}) בזה, ועוד אמרו (שם לא ע"א)'
        self.assertEqual(self.targets(line), ['Meiri on Berakhot 30b', 'Berakhot 31a'])
        line = 'וכתב החזו"א ({שבת י ח=>Mishnah Shabbat 10:8}) בזה, ועוד כתב ({@שם=>Mishnah Shabbat 10:8})'
        self.assertEqual(self.targets(line), [])


if __name__ == '__main__':
    unittest.main()
