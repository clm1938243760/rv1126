from contextlib import closing
from pathlib import Path
import re
import sqlite3


HAN_RUN = re.compile(r'[\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ffff\U00030000-\U000323af]+')
DICTIONARY = Path(__file__).with_name('pinyin.sqlite3').resolve()


def _convert_run(text: str, database: sqlite3.Connection, maximum: int, separator: str) -> str:
    position = 0
    parts = []
    while position < len(text):
        candidates = [text[position:end] for end in range(position + 1, min(position + maximum, len(text)) + 1)]
        placeholders = ','.join('?' for word in candidates)
        match = database.execute(
            f'SELECT word, syllables FROM readings WHERE word IN ({placeholders}) ORDER BY length(word) DESC LIMIT 1',
            candidates,
        ).fetchone()
        if match is None:
            parts.append(text[position])
            position += 1
        else:
            word, syllables = match
            parts.extend(syllables.split())
            position += len(word)
    return separator.join(parts)


def to_pinyin(text: str, spacing: str = 'joined') -> str:
    if not HAN_RUN.search(text):
        return text

    separator = ' ' if spacing == 'syllables' else ''
    with closing(sqlite3.connect(f'{DICTIONARY.as_uri()}?mode=ro', uri=True)) as database:
        maximum, = database.execute('SELECT maximum FROM dictionary_info').fetchone()
        return HAN_RUN.sub(lambda match: _convert_run(match.group(), database, maximum, separator), text)
