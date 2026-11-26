from contextlib import closing
from importlib import metadata
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from pypinyin import Style, phrases_dict, pinyin_dict
from pypinyin.style import convert


def toneless(syllable):
    return convert(syllable, Style.NORMAL, strict=True, default=syllable).replace('ü', 'v')


def main():
    destination = Path(__file__).resolve().parents[1] / 'src/gadget_msc_printer/intake'
    readings = {chr(codepoint): toneless(value.split(',')[0]) for codepoint, value in pinyin_dict.pinyin_dict.items()}
    readings.update({
        word: ' '.join(toneless(options[0]) for options in syllables)
        for word, syllables in phrases_dict.phrases_dict.items() if len(word) > 1
    })
    with TemporaryDirectory(dir=destination) as temporary:
        database_path = Path(temporary) / 'pinyin.sqlite3'
        with closing(sqlite3.connect(database_path)) as database:
            database.execute('CREATE TABLE readings (word TEXT PRIMARY KEY, syllables TEXT NOT NULL) WITHOUT ROWID')
            database.executemany('INSERT INTO readings VALUES (?, ?)', sorted(readings.items()))
            database.execute('CREATE TABLE dictionary_info (maximum INTEGER NOT NULL)')
            database.execute('INSERT INTO dictionary_info VALUES (?)', (max(map(len, readings)),))
            database.commit()
            database.execute('VACUUM')
        database_path.replace(destination / database_path.name)
    package = metadata.distribution('pypinyin')
    license_path = next(item for item in package.files if item.name == 'LICENSE.txt')
    (destination / 'pinyin-data-LICENSE.txt').write_bytes(license_path.locate().read_bytes())


if __name__ == '__main__':
    main()
