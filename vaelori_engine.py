"""Vælori Translator 2.0 — deterministic Russian ↔ Vælori engine.

The engine is dictionary-first. Russian inflection is resolved with pymorphy3;
Vælori tense, aspect, plural and function words are handled by explicit rules.
The large v1.1 dictionary contains automatically coined lexical placeholders;
see DATA_LICENSE_NOTICE.md and the README before public redistribution.
"""
from __future__ import annotations

import csv
import json
import logging
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Sequence

LOG = logging.getLogger(__name__)

TOKEN_RE = re.compile(
    r"[A-Za-zА-Яа-яЁёÆæ]+(?:[-'’][A-Za-zА-Яа-яЁёÆæ]+)*|"
    r"\d+(?:[.,]\d+)*|\s+|[^\w\s]",
    re.UNICODE,
)
WORD_RE = re.compile(r"^[A-Za-zА-Яа-яЁёÆæ]+(?:[-'’][A-Za-zА-Яа-яЁёÆæ]+)*$", re.UNICODE)
CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")

# Human-readable transliteration for unknown Russian names/words. This is not
# the Vælori orthography; it is an escape route for words absent from the lexicon.
RU_TO_LATIN = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e",
    "ё": "yo", "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "" , "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya",
}
LATIN_TO_RU = {
    "shch": "щ", "yo": "ё", "zh": "ж", "kh": "х", "ts": "ц",
    "ch": "ч", "sh": "ш", "yu": "ю", "ya": "я",
}
LATIN_TO_RU_SINGLE = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф",
    "g": "г", "h": "х", "i": "и", "j": "й", "k": "к", "l": "л",
    "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р",
    "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "x": "кс",
    "y": "ы", "z": "з",
}

# Pronouns are invariant in Vælori. Russian case is inferred from local syntax.
RU_PRONOUN_FORMS: dict[str, str] = {}
for _forms, _vaelori in [
    (("я", "меня", "мне", "мной", "мною"), "Na"),
    (("ты", "тебя", "тебе", "тобой", "тобою"), "Ta"),
    (("он", "она", "оно", "его", "него", "ему", "им", "ним", "ее", "её", "неё", "ей", "ней", "нею"), "Sa"),
    (("мы", "нас", "нам", "нами"), "Nara"),
    (("вы", "вас", "вам", "вами"), "Tara"),
    (("они", "их", "них", "им", "ими", "ними"), "Sara"),
]:
    for _form in _forms:
        RU_PRONOUN_FORMS[_form] = _vaelori

PREPOSITIONAL_PRONOUN_FORMS = {
    "na": "меня", "ta": "тебя", "sa": "него",
    "nara": "нас", "tara": "вас", "sara": "них",
}
PRONOUN_RU = {
    "na": {"nomn": "я", "accs": "меня", "gent": "меня", "datv": "мне", "ablt": "мной", "loct": "мне"},
    "ta": {"nomn": "ты", "accs": "тебя", "gent": "тебя", "datv": "тебе", "ablt": "тобой", "loct": "тебе"},
    "sa": {"nomn": "он", "accs": "его", "gent": "его", "datv": "ему", "ablt": "им", "loct": "нём"},
    "nara": {"nomn": "мы", "accs": "нас", "gent": "нас", "datv": "нам", "ablt": "нами", "loct": "нас"},
    "tara": {"nomn": "вы", "accs": "вас", "gent": "вас", "datv": "вам", "ablt": "вами", "loct": "вас"},
    "sara": {"nomn": "они", "accs": "их", "gent": "их", "datv": "им", "ablt": "ими", "loct": "них"},
}
POS_RU_TO_PYMORPHY = {
    "существительное": {"NOUN"}, "имя собственное": {"NOUN"}, "отчество": {"NOUN"},
    "глагол": {"VERB", "INFN"}, "прилагательное": {"ADJF", "ADJS"},
    "наречие": {"ADVB"}, "местоимение": {"NPRO", "ADJF", "ADJS"},
}
WH_WORDS = {"kei", "koi", "nove", "rime", "zane", "muri", "tave"}
MASS_NOUN_LEMMAS = {"вода", "еда", "молоко", "воздух", "мясо", "сахар", "время", "любовь", "информация"}
PREPOSITION_CASE = {
    "ve": "loct", "du": "datv", "ro": "gent", "mi": "ablt",
    "so": "gent", "lo": "loct", "ki": "ablt", "fo": "ablt",
    "za": "ablt", "re": "gent",
}
PREPOSITION_RU = {
    "ve": "в", "du": "к", "ro": "из", "mi": "с", "so": "для",
    "lo": "о", "ki": "под", "fo": "над", "za": "между", "re": "без",
}

# Narrow fallback only. It deliberately avoids guessing declension from suffixes:
# for full case/number recognition, install the required pymorphy3 dictionaries.
FALLBACK_NOUN_LEMMAS = {
    "дома": "дом", "доме": "дом", "дому": "дом", "домом": "дом",
    "вода": "вода", "воды": "вода", "воде": "вода", "водой": "вода", "воду": "вода",
    "планеты": "планета", "планете": "планета", "планетой": "планета", "планету": "планета",
    "кошки": "кошка", "кошке": "кошка", "кошкой": "кошка", "кошку": "кошка",
    "кошек": "кошка", "кошкам": "кошка", "кошками": "кошка", "кошках": "кошка",
    "друга": "друг", "другу": "друг", "другом": "друг", "друзья": "друг",
    "человека": "человек", "человеку": "человек", "человеком": "человек", "человеке": "человек",
    "звезды": "звезда", "звезде": "звезда", "звездой": "звезда", "звезду": "звезда",
}
FALLBACK_CASES = {
    "дом": {"nomn": "дом", "accs": "дом", "gent": "дома", "datv": "дому", "ablt": "домом", "loct": "доме"},
    "вода": {"nomn": "вода", "accs": "воду", "gent": "воды", "datv": "воде", "ablt": "водой", "loct": "воде"},
    "планета": {"nomn": "планета", "accs": "планету", "gent": "планеты", "datv": "планете", "ablt": "планетой", "loct": "планете"},
    "кошка": {"nomn": "кошка", "accs": "кошку", "gent": "кошки", "datv": "кошке", "ablt": "кошкой", "loct": "кошке"},
    "друг": {"nomn": "друг", "accs": "друга", "gent": "друга", "datv": "другу", "ablt": "другом", "loct": "друге"},
    "человек": {"nomn": "человек", "accs": "человека", "gent": "человека", "datv": "человеку", "ablt": "человеком", "loct": "человеке"},
    "звезда": {"nomn": "звезда", "accs": "звезду", "gent": "звезды", "datv": "звезде", "ablt": "звездой", "loct": "звезде"},
}
FALLBACK_VERB_FORMS: dict[str, tuple[str, str, str, str]] = {
    "люблю": ("любить", "pres", "1per", "sing"), "любишь": ("любить", "pres", "2per", "sing"),
    "любит": ("любить", "pres", "3per", "sing"), "любим": ("любить", "pres", "1per", "plur"),
    "любите": ("любить", "pres", "2per", "plur"), "любят": ("любить", "pres", "3per", "plur"),
    "вижу": ("видеть", "pres", "1per", "sing"), "видишь": ("видеть", "pres", "2per", "sing"),
    "видит": ("видеть", "pres", "3per", "sing"), "видим": ("видеть", "pres", "1per", "plur"),
    "видите": ("видеть", "pres", "2per", "plur"), "видят": ("видеть", "pres", "3per", "plur"),
    "говорю": ("говорить", "pres", "1per", "sing"), "говоришь": ("говорить", "pres", "2per", "sing"),
    "говорит": ("говорить", "pres", "3per", "sing"), "говорим": ("говорить", "pres", "1per", "plur"),
    "говорите": ("говорить", "pres", "2per", "plur"), "говорят": ("говорить", "pres", "3per", "plur"),
    "знаю": ("знать", "pres", "1per", "sing"), "знаешь": ("знать", "pres", "2per", "sing"),
    "знает": ("знать", "pres", "3per", "sing"), "знаем": ("знать", "pres", "1per", "plur"),
    "знаете": ("знать", "pres", "2per", "plur"), "знают": ("знать", "pres", "3per", "plur"),
    "хочу": ("хотеть", "pres", "1per", "sing"), "хочешь": ("хотеть", "pres", "2per", "sing"),
    "хочет": ("хотеть", "pres", "3per", "sing"), "хотим": ("хотеть", "pres", "1per", "plur"),
    "хотите": ("хотеть", "pres", "2per", "plur"), "хотят": ("хотеть", "pres", "3per", "plur"),
    "иду": ("идти", "pres", "1per", "sing"), "идешь": ("идти", "pres", "2per", "sing"),
    "идёт": ("идти", "pres", "3per", "sing"), "идет": ("идти", "pres", "3per", "sing"),
    "идем": ("идти", "pres", "1per", "plur"), "идём": ("идти", "pres", "1per", "plur"),
    "идете": ("идти", "pres", "2per", "plur"), "идёте": ("идти", "pres", "2per", "plur"),
    "идут": ("идти", "pres", "3per", "plur"),
    "живу": ("жить", "pres", "1per", "sing"), "живешь": ("жить", "pres", "2per", "sing"),
    "живёт": ("жить", "pres", "3per", "sing"), "живет": ("жить", "pres", "3per", "sing"),
    "живем": ("жить", "pres", "1per", "plur"), "живём": ("жить", "pres", "1per", "plur"),
    "живете": ("жить", "pres", "2per", "plur"), "живёте": ("жить", "pres", "2per", "plur"),
    "живут": ("жить", "pres", "3per", "plur"),
    "был": ("быть", "past", "3per", "sing"), "была": ("быть", "past", "3per", "sing"),
    "было": ("быть", "past", "3per", "sing"), "были": ("быть", "past", "3per", "plur"),
}


@dataclass(slots=True)
class WordInfo:
    entry: dict[str, Any] | None
    parse: Any | None = None
    lemma: str | None = None
    source: str = "unknown"


@dataclass(slots=True)
class SimpleTag:
    POS: str | None = None
    tense: str | None = None
    number: str | None = None
    person: str | None = None
    gender: str | None = None
    case: str | None = None
    aspect: str | None = None
    mood: str | None = None


@dataclass(slots=True)
class SimpleParse:
    normal_form: str
    tag: SimpleTag


class VaeloriEngine:
    """Loads the shared language files and translates both directions."""

    def __init__(
        self,
        data_path: str | Path | None = None,
        csv_path: str | Path | None = None,
        *,
        require_morphology: bool = False,
    ) -> None:
        self.root = Path(__file__).resolve().parent
        def resolve_configured_path(value: str | Path | None) -> Path | None:
            if not value:
                return None
            candidate = Path(value).expanduser()
            if candidate.is_absolute() or candidate.is_file():
                return candidate
            rooted = self.root / candidate
            return rooted if rooted.is_file() else candidate

        self.data_path = resolve_configured_path(data_path) if data_path else self._find_file([
            self.root / "data" / "Vaelori_Language_Data_1.1.json",
            self.root / "Vaelori_Language_Data_1.1.json",
            Path.cwd() / "data" / "Vaelori_Language_Data_1.1.json",
            Path.cwd() / "Vaelori_Language_Data_1.1.json",
        ])
        self.csv_path = resolve_configured_path(csv_path) if csv_path else self._find_file([
            self.root / "data" / "Vaelori_Dictionary_1.1.csv",
            self.root / "Vaelori_Dictionary_1.1.csv",
            Path.cwd() / "data" / "Vaelori_Dictionary_1.1.csv",
            Path.cwd() / "Vaelori_Dictionary_1.1.csv",
        ])
        self.data: dict[str, Any] = {}
        if self.data_path and self.data_path.is_file():
            with self.data_path.open("r", encoding="utf-8") as file:
                self.data = json.load(file)
            self.dictionary = self.data.get("dictionary", [])
            self.function_words = self.data.get("function_words", [])
            self.numerals = self.data.get("numerals", [])
            self.grammar = self.data.get("grammar", {})
            self.data_source = str(self.data_path)
        elif self.csv_path and self.csv_path.is_file():
            with self.csv_path.open("r", encoding="utf-8-sig", newline="") as file:
                self.dictionary = list(csv.DictReader(file))
            self.function_words = []
            self.numerals = []
            self.grammar = {"tense": {"present": "ka", "past": "vo", "future": "zi"}, "plural": "noun + en"}
            self.data_source = str(self.csv_path)
            LOG.warning("JSON language data unavailable; CSV-only mode is active")
        else:
            raise FileNotFoundError(
                "Не найден словарь Vælori. Помести data/Vaelori_Language_Data_1.1.json "
                "рядом с bot.py или укажи VAELORI_DATA_FILE."
            )

        self._validate_dataset()
        self._build_indexes()
        self.morph: Any | None = None
        self.morph_available = False
        self.morph_error: str | None = None
        self._init_morphology()
        if require_morphology and not self.morph_available:
            raise RuntimeError(
                "Не удалось загрузить pymorphy3. Установи зависимости командой "
                "python -m pip install -r requirements.txt. Без морфологии бот не будет "
                "корректно понимать русские падежи и формы слов."
            )

    @staticmethod
    def _find_file(paths: Iterable[Path]) -> Path | None:
        return next((path for path in paths if path.is_file()), None)

    @staticmethod
    def _norm(text: str) -> str:
        return unicodedata.normalize("NFC", str(text)).casefold().replace("ё", "е").replace("æ", "ae").strip()

    @staticmethod
    def _aliases(value: str) -> list[str]:
        """Split compact dictionary glosses into searchable alternatives."""
        values = re.split(r"\s*;\s*|\s*/\s*", str(value or ""))
        # In the source vocabulary, question marks in Russian glosses denote
        # interrogative meaning, not literal punctuation in the word itself.
        return [re.sub(r"[?]+$", "", v.strip()).strip() for v in values if v.strip()]

    def _validate_dataset(self) -> None:
        if not isinstance(self.dictionary, list) or not self.dictionary:
            raise ValueError("Файл словаря пуст или имеет неверную структуру: нет массива dictionary.")
        bad = [i for i, row in enumerate(self.dictionary) if not row.get("lemma") or not row.get("ru")]
        if bad:
            raise ValueError(f"В словаре найдены записи без lemma/ru: {bad[:5]}")
        lemmas = [self._norm(str(row["lemma"])) for row in self.dictionary]
        duplicates = len(lemmas) - len(set(lemmas))
        if duplicates:
            LOG.warning("Dataset has %s repeated Vælori lemmas; canonical-first indexing is applied", duplicates)

    def _build_indexes(self) -> None:
        self.ru_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.ru_proper_name_index: dict[str, dict[str, Any]] = {}
        self.ru_phrase_index: dict[str, dict[str, Any]] = {}
        self.ru_function_phrase_index: dict[str, str] = {}
        self.vaelori_index: dict[str, dict[str, Any]] = {}
        self.proper_name_entries = 0
        self.ru_function_index: dict[str, str] = {}
        self.vaelori_function_index: dict[str, str] = {}
        self.ru_numeral_index: dict[str, str] = {}
        self.vaelori_numeral_index: dict[str, str] = {}

        for item in self.function_words:
            form = str(item.get("form", "")).strip()
            gloss = str(item.get("ru", "")).strip()
            if not form or not gloss:
                continue
            form_key = self._norm(form)
            self.vaelori_function_index[form_key] = self._aliases(gloss)[0]
            for alias in self._aliases(gloss):
                alias_key = self._norm(alias)
                if " " in alias_key:
                    self.ru_function_phrase_index.setdefault(alias_key, form)
                else:
                    self.ru_function_index.setdefault(alias_key, form)

        # Russian case forms of personal pronouns all map to the same invariant
        # Vælori pronoun. The reverse side restores case from sentence position.
        for form, vaelori in RU_PRONOUN_FORMS.items():
            self.ru_function_index[form] = vaelori

        for item in self.numerals:
            form = str(item.get("form", "")).strip()
            gloss = str(item.get("ru", "")).strip()
            if form and gloss:
                self.vaelori_numeral_index[self._norm(form)] = gloss
                for alias in self._aliases(gloss):
                    self.ru_numeral_index.setdefault(self._norm(alias), form)

        # Preserve hand-authored original words when generated rows collide.
        ordered = sorted(self.dictionary, key=lambda row: 0 if row.get("status") == "canonical-v1.0" else 1)
        for entry in ordered:
            vaelori = str(entry.get("lemma", "")).strip()
            gloss = str(entry.get("ru", "")).strip()
            if not vaelori or not gloss:
                continue
            entry_pos = str(entry.get("part_of_speech", "")).strip().lower()
            if entry_pos in {"имя собственное", "отчество"}:
                # Name appendix entries from the Russian orthographic source
                # are retained in the dataset but deliberately not treated as
                # semantic Vælori words; people’s names use transliteration.
                self.proper_name_entries += 1
                for alias in self._aliases(gloss):
                    name_key = self._norm(alias)
                    if " " not in name_key:
                        self.ru_proper_name_index.setdefault(name_key, entry)
                continue
            self.vaelori_index.setdefault(self._norm(vaelori), entry)
            for alias in self._aliases(gloss):
                key = self._norm(alias)
                if " " in key:
                    current = self.ru_phrase_index.get(key)
                    if current is None or (entry.get("status") == "canonical-v1.0" and current.get("status") != "canonical-v1.0"):
                        self.ru_phrase_index[key] = entry
                else:
                    rows = self.ru_index[key]
                    if entry not in rows:
                        rows.append(entry)

        self._ru_phrase_keys = sorted(self.ru_phrase_index, key=len, reverse=True)
        self._vowel_suffix = str(self.grammar.get("plural", "noun + en"))
        match = re.search(r"\+\s*([a-z]+)$", self._vowel_suffix, flags=re.IGNORECASE)
        self.plural_suffix = match.group(1).lower() if match else "en"

    def _init_morphology(self) -> None:
        try:
            import pymorphy3  # type: ignore
            self.morph = pymorphy3.MorphAnalyzer(lang="ru")
            self.morph_available = True
            LOG.info("Russian morphology enabled: pymorphy3")
        except Exception as exc:  # noqa: BLE001
            self.morph_error = f"{type(exc).__name__}: {exc}"
            LOG.warning("Russian morphology is unavailable: %s", self.morph_error)

    @lru_cache(maxsize=50000)
    def _parse_cached(self, word: str) -> tuple[Any, ...]:
        if self.morph is None:
            return ()
        try:
            return tuple(self.morph.parse(word))
        except Exception:  # noqa: BLE001
            LOG.debug("Morphological parsing failed for token %r", word, exc_info=True)
            return ()

    @staticmethod
    def _tag(parse: Any | None, name: str) -> str | None:
        if parse is None:
            return None
        value = getattr(getattr(parse, "tag", None), name, None)
        return str(value) if value is not None else None

    def _entry_matches_pos(self, entry: dict[str, Any], parse: Any | None) -> bool:
        if parse is None:
            return True
        explicit_pos = str(entry.get("part_of_speech", "")).strip().lower()
        allowed = POS_RU_TO_PYMORPHY.get(explicit_pos)
        return not allowed or self._tag(parse, "POS") in allowed

    def _select_entry(self, candidates: Sequence[Any]) -> tuple[dict[str, Any], Any, str] | None:
        for parse in candidates:
            lemma = self._norm(getattr(parse, "normal_form", ""))
            entries = self.ru_index.get(lemma, [])
            if not entries:
                continue
            for entry in entries:
                if self._entry_matches_pos(entry, parse):
                    return entry, parse, lemma
            # Generated source rows may not include POS. A matched lemma still
            # counts, but lower-ranked parses are tried first.
            return entries[0], parse, lemma
        return None

    def lookup_ru(self, token: str) -> WordInfo:
        key = self._norm(token)
        function = self.ru_function_index.get(key)
        if function:
            return WordInfo({"lemma": function, "ru": token, "part_of_speech": "служебное слово"}, None, key, "function")
        numeral = self.ru_numeral_index.get(key)
        if numeral:
            return WordInfo({"lemma": numeral, "ru": token, "part_of_speech": "числительное"}, None, key, "numeral")

        parses = self._parse_cached(key)
        # Try exact spelling and then the analyzer's normal form so declined
        # names and patronymics keep their base form during transliteration.
        # Exact proper-name headwords are recognized by spelling/capitalization;
        # declined forms are accepted only when the morphology analyzer tags
        # the parse as a personal name, surname or patronymic. This avoids
        # treating an ordinary common noun (e.g. "мира") as a name by accident.
        proper_entry = self.ru_proper_name_index.get(key) if token[:1].isupper() else None
        proper_lemma = key
        if proper_entry is None:
            for candidate_parse in parses:
                if not self._is_morphological_proper_name(candidate_parse):
                    continue
                candidate_lemma = self._norm(getattr(candidate_parse, "normal_form", ""))
                proper_entry = self.ru_proper_name_index.get(candidate_lemma)
                if proper_entry is not None:
                    proper_lemma = candidate_lemma
                    return WordInfo(proper_entry, candidate_parse, proper_lemma, "proper-name")
        if proper_entry is not None:
            exact_parse = next((p for p in parses if self._norm(getattr(p, "normal_form", "")) == key), None)
            base = self._norm(str(proper_entry.get("ru", token)))
            return WordInfo(proper_entry, exact_parse, base, "proper-name")

        selected = self._select_entry(parses)
        if selected:
            entry, parse, lemma = selected
            return WordInfo(entry, parse, lemma, "morphology" if lemma != key else "dictionary")

        # If token is a dictionary headword, retain it even if the analyser does
        # not know it (important for rare words, names, and technical terms).
        direct = self.ru_index.get(key)
        if direct:
            exact_parse = next((p for p in parses if self._norm(getattr(p, "normal_form", "")) == key), None)
            return WordInfo(direct[0], exact_parse, key, "dictionary")

        fallback_noun = FALLBACK_NOUN_LEMMAS.get(key)
        if fallback_noun:
            entries = self.ru_index.get(self._norm(fallback_noun), [])
            if entries:
                case = next((name for name, form in FALLBACK_CASES.get(fallback_noun, {}).items() if form == key), None)
                # Ambiguous forms such as "кошки" can be either nominative
                # plural or genitive singular; conservatively prefer singular.
                # Forms like "кошек" are unambiguously plural in this fallback.
                number = "plur" if key in {"кошек", "кошкам", "кошками", "кошках", "друзья"} else "sing"
                return WordInfo(entries[0], SimpleParse(fallback_noun, SimpleTag("NOUN", number=number, case=case)), fallback_noun, "fallback-noun")

        future_aux = {"буду": ("1per", "sing"), "будешь": ("2per", "sing"), "будет": ("3per", "sing"),
                      "будем": ("1per", "plur"), "будете": ("2per", "plur"), "будут": ("3per", "plur")}
        if key in future_aux:
            entries = self.ru_index.get("быть", [])
            if entries:
                person, number = future_aux[key]
                return WordInfo(entries[0], SimpleParse("быть", SimpleTag("VERB", "futr", number, person)), "быть", "fallback-future-aux")
        fallback = FALLBACK_VERB_FORMS.get(key)
        if fallback:
            lemma, tense, person, number = fallback
            entries = self.ru_index.get(self._norm(lemma), [])
            if entries:
                return WordInfo(entries[0], SimpleParse(lemma, SimpleTag("VERB", tense, number, person)), lemma, "fallback-verb")
        return WordInfo(None, parses[0] if parses else None, None, "unknown")

    @staticmethod
    def _is_morphological_proper_name(parse: Any | None) -> bool:
        tag = getattr(parse, "tag", None)
        if tag is None:
            return False
        try:
            return any(marker in tag for marker in ("Name", "Surn", "Patr"))
        except TypeError:
            return False

    def _pos(self, info: WordInfo) -> str:
        explicit = str((info.entry or {}).get("part_of_speech", "")).lower().strip()
        if explicit and explicit not in {"не указана", "служебное слово"}:
            return explicit
        tag = self._tag(info.parse, "POS") or ""
        return {
            "NOUN": "существительное", "NPRO": "местоимение", "VERB": "глагол",
            "INFN": "глагол", "ADJF": "прилагательное", "ADJS": "прилагательное",
            "ADVB": "наречие", "PRTF": "причастие", "PRTS": "причастие",
        }.get(tag, explicit)

    def _is_noun(self, info: WordInfo) -> bool:
        pos = self._pos(info)
        return "существ" in pos or pos in {"имя собственное", "отчество", "noun"}

    def _is_verb(self, info: WordInfo) -> bool:
        pos = self._pos(info)
        return "глагол" in pos or pos in {"verb", "причастие"}

    @staticmethod
    def _preserve_case(source: str, target: str) -> str:
        if not target:
            return target
        if source.isupper() and len(source) > 1:
            return target.upper()
        if source[:1].isupper():
            return target[:1].upper() + target[1:]
        return target

    @staticmethod
    def transliterate_ru_to_vaelori(word: str) -> str:
        converted = "".join(RU_TO_LATIN.get(char.lower(), char) for char in word)
        return VaeloriEngine._preserve_case(word, converted)

    @staticmethod
    def transliterate_vaelori_to_ru(word: str) -> str:
        """Best-effort decoding of the readable transliteration used for names."""
        lower = word.lower()
        result: list[str] = []
        i = 0
        multi = sorted(LATIN_TO_RU, key=len, reverse=True)
        while i < len(lower):
            matched = False
            for sequence in multi:
                if lower.startswith(sequence, i):
                    result.append(LATIN_TO_RU[sequence])
                    i += len(sequence)
                    matched = True
                    break
            if matched:
                continue
            char = lower[i]
            if char == "y":
                # In this transliteration, y is usually ы; after a vowel at the
                # end of a word it is more likely й (e.g. Alexey -> Алексей).
                prev = lower[i - 1] if i else ""
                nxt = lower[i + 1] if i + 1 < len(lower) else ""
                result.append("й" if not nxt and prev in "aeiou" else "ы")
            else:
                result.append(LATIN_TO_RU_SINGLE.get(char, char))
            i += 1
        return VaeloriEngine._preserve_case(word, "".join(result))

    def _tense_prefix(self, parse: Any | None) -> str | None:
        return {"pres": "ka", "past": "vo", "futr": "zi"}.get(self._tag(parse, "tense"))

    def _pluralize_vaelori(self, lemma: str) -> str:
        return lemma + self.plural_suffix

    @staticmethod
    def _next_word_index(tokens: Sequence[str], start: int) -> int | None:
        for idx in range(start, len(tokens)):
            if WORD_RE.match(tokens[idx]):
                return idx
            if tokens[idx].strip() and not tokens[idx].isspace():
                return None
        return None

    def _is_existential_possessive_pattern(self, tokens: Sequence[str], index: int) -> bool:
        first = self._next_word_index(tokens, index + 1)
        second = self._next_word_index(tokens, first + 1) if first is not None else None
        if first is None or second is None:
            return False
        pronoun = self._norm(tokens[first])
        second_word = self._norm(tokens[second])
        if second_word == "nu":
            third = self._next_word_index(tokens, second + 1)
            fourth = self._next_word_index(tokens, third + 1) if third is not None else None
            tense = self._norm(tokens[third]) if third is not None else ""
            verb = self._norm(tokens[fourth]) if fourth is not None else ""
        else:
            third = self._next_word_index(tokens, second + 1)
            tense = second_word
            verb = self._norm(tokens[third]) if third is not None else ""
        return pronoun in PRONOUN_RU and tense in {"ka", "vo", "zi"} and verb == "oren"

    def _next_word_analysis(self, tokens: Sequence[str], start: int) -> tuple[int | None, WordInfo | None]:
        for idx in range(start, len(tokens)):
            if tokens[idx].isspace():
                continue
            if WORD_RE.match(tokens[idx]) and CYRILLIC_RE.search(tokens[idx]):
                return idx, self.lookup_ru(tokens[idx])
            return idx, None
        return None, None

    def _function_phrase_match(self, tokens: Sequence[str], start: int) -> tuple[int, str] | None:
        """Longest match for multiword Russian equivalents of function words."""
        words = [tokens[start]]
        cursor = start + 1
        last_hit: tuple[int, str] | None = None
        while cursor < len(tokens) and len(words) < 6:
            if not tokens[cursor].isspace():
                break
            next_idx = cursor + 1
            while next_idx < len(tokens) and tokens[next_idx].isspace():
                next_idx += 1
            if next_idx >= len(tokens) or not WORD_RE.match(tokens[next_idx]) or not CYRILLIC_RE.search(tokens[next_idx]):
                break
            words.append(tokens[next_idx])
            form = self.ru_function_phrase_index.get(self._norm(" ".join(words)))
            if form:
                last_hit = (next_idx + 1, form)
            cursor = next_idx + 1
        return last_hit

    def _phrase_match(self, tokens: Sequence[str], start: int) -> tuple[int, dict[str, Any]] | None:
        # Longest exact phrase, max 5 words. Punctuation stops a phrase match.
        words = [tokens[start]]
        cursor = start + 1
        last_hit: tuple[int, dict[str, Any]] | None = None
        while cursor < len(tokens) and len(words) < 5:
            if cursor >= len(tokens) or not tokens[cursor].isspace():
                break
            next_idx = cursor + 1
            while next_idx < len(tokens) and tokens[next_idx].isspace():
                next_idx += 1
            if next_idx >= len(tokens) or not WORD_RE.match(tokens[next_idx]) or not CYRILLIC_RE.search(tokens[next_idx]):
                break
            words.append(tokens[next_idx])
            entry = self.ru_phrase_index.get(self._norm(" ".join(words)))
            if entry:
                last_hit = (next_idx + 1, entry)
            cursor = next_idx + 1
        return last_hit

    def translate_ru_to_vaelori(self, text: str) -> str:
        """Translate Russian text into Vælori, preserving layout and punctuation."""
        tokens = TOKEN_RE.findall(text)
        analyses: dict[int, WordInfo] = {}
        for idx, token in enumerate(tokens):
            if WORD_RE.match(token) and CYRILLIC_RE.search(token):
                analyses[idx] = self.lookup_ru(token)

        # Russian analytic future: "буду говорить" -> Vælori future + infinitive.
        skip_auxiliary: set[int] = set()
        force_future: set[int] = set()
        force_plural: set[int] = set()
        force_singular: set[int] = set()
        ambiguous_plural_forms = {"кошки", "дома", "планеты", "звезды", "друзья"}
        ambiguous_singular_genitives = {"кошки", "дома", "планеты", "звезды", "друга", "человека"}
        for idx, token in enumerate(tokens):
            if not CYRILLIC_RE.search(token) or self._norm(token) != "у":
                continue
            pronoun_idx = self._next_word_index(tokens, idx + 1)
            aux_idx = self._next_word_index(tokens, pronoun_idx + 1) if pronoun_idx is not None else None
            noun_idx = self._next_word_index(tokens, aux_idx + 1) if aux_idx is not None else None
            if aux_idx is None or noun_idx is None:
                continue
            aux_key = self._norm(tokens[aux_idx])
            noun_key = self._norm(tokens[noun_idx])
            if aux_key in {"были", "будут"}:
                # The auxiliary itself makes plural agreement unambiguous.
                force_plural.add(noun_idx)
            elif aux_key in {"был", "была", "было", "будет"}:
                force_singular.add(noun_idx)
            elif aux_key in {"есть", "имеется"} and noun_key in ambiguous_plural_forms and noun_key not in MASS_NOUN_LEMMAS:
                force_plural.add(noun_idx)
            elif aux_key == "нет" and noun_key in ambiguous_singular_genitives:
                force_singular.add(noun_idx)

        for idx, info in analyses.items():
            ru_headword = self._aliases(str((info.entry or {}).get("ru", "")))
            if not ru_headword or self._norm(ru_headword[0]) != "быть":
                continue
            if self._tag(info.parse, "tense") != "futr":
                continue
            next_idx, next_info = self._next_word_analysis(tokens, idx + 1)
            if next_idx is not None and next_info and (
                self._tag(next_info.parse, "POS") == "INFN"
                or (next_info.entry is not None and self._is_verb(next_info) and self._norm(tokens[next_idx]) == self._norm(str(next_info.entry.get("ru", ""))))
            ):
                skip_auxiliary.add(idx)
                force_future.add(next_idx)

        out: list[str] = []
        i = 0
        clause_start = 0
        while i < len(tokens):
            token = tokens[i]
            if not WORD_RE.match(token):
                if token == "?":
                    clause_words = [
                        self._norm(part) for part in TOKEN_RE.findall("".join(out[clause_start:]))
                        if WORD_RE.match(part)
                    ]
                    if not any(word in WH_WORDS for word in clause_words[:2]):
                        if not clause_words or clause_words[-1] != "ei":
                            out.append(" ei")
                    out.append(token)
                    clause_start = len(out)
                else:
                    out.append(token)
                    if token in {".", "!", ";"}:
                        clause_start = len(out)
                i += 1
                continue
            if i in skip_auxiliary:
                i += 1
                continue

            function_phrase = self._function_phrase_match(tokens, i) if CYRILLIC_RE.search(token) else None
            if function_phrase:
                end, form = function_phrase
                out.append(self._preserve_case(token, form.lower()))
                i = end
                continue

            phrase = self._phrase_match(tokens, i) if CYRILLIC_RE.search(token) else None
            if phrase:
                end, entry = phrase
                out.append(self._preserve_case(token, str(entry["lemma"])))
                i = end
                continue

            key = self._norm(token)
            if CYRILLIC_RE.search(token) and key == "у":
                pronoun_idx = self._next_word_index(tokens, i + 1)
                has_idx = self._next_word_index(tokens, pronoun_idx + 1) if pronoun_idx is not None else None
                existential_aux = {
                    "есть": ("ka", False), "имеется": ("ka", False), "нет": ("ka", True),
                    "был": ("vo", False), "была": ("vo", False), "было": ("vo", False), "были": ("vo", False),
                    "будет": ("zi", False), "будут": ("zi", False),
                }
                aux_key = self._norm(tokens[has_idx]) if has_idx is not None else ""
                pronoun_form = RU_PRONOUN_FORMS.get(self._norm(tokens[pronoun_idx])) if pronoun_idx is not None else None
                if pronoun_form and aux_key in existential_aux:
                    tense, negative = existential_aux[aux_key]
                    out.append(self._preserve_case(token, "ve"))
                    out.append(" ")
                    out.append(pronoun_form.lower())
                    out.append(" ")
                    if negative:
                        out.append("nu ")
                    out.append(f"{tense} oren")
                    i = has_idx + 1
                    continue
            possessives = {
                "мой": "Na", "моя": "Na", "моё": "Na", "мое": "Na", "мои": "Na", "моего": "Na", "моей": "Na", "моему": "Na", "моим": "Na", "моём": "Na", "моем": "Na", "моих": "Na", "моими": "Na",
                "твой": "Ta", "твоя": "Ta", "твоё": "Ta", "твое": "Ta", "твои": "Ta", "твоего": "Ta", "твоей": "Ta", "твоему": "Ta", "твоим": "Ta", "твоих": "Ta",
                "наш": "Nara", "наша": "Nara", "наше": "Nara", "наши": "Nara", "нашего": "Nara", "нашей": "Nara", "нашим": "Nara", "наших": "Nara",
                "ваш": "Tara", "ваша": "Tara", "ваше": "Tara", "ваши": "Tara", "вашего": "Tara", "вашей": "Tara", "вашим": "Tara", "ваших": "Tara",
                "его": "Sa", "ее": "Sa", "её": "Sa", "их": "Sara",
            }
            if CYRILLIC_RE.search(token) and key in possessives:
                next_idx, next_info = self._next_word_analysis(tokens, i + 1)
                if next_idx is not None and next_info and next_info.entry and self._is_noun(next_info):
                    noun_form = str(next_info.entry["lemma"])
                    if self._tag(next_info.parse, "number") == "plur":
                        noun_form = self._pluralize_vaelori(noun_form)
                    out.append(self._preserve_case(token, noun_form))
                    out.append(" de ")
                    out.append(possessives[key].lower())
                    i = next_idx + 1
                    continue
            info = analyses.get(i) if CYRILLIC_RE.search(token) else WordInfo(None)
            if CYRILLIC_RE.search(token) and key in self.ru_function_index:
                out.append(self._preserve_case(token, self.ru_function_index[key].lower()))
                i += 1
                continue
            if CYRILLIC_RE.search(token) and key in self.ru_numeral_index:
                out.append(self._preserve_case(token, self.ru_numeral_index[key]))
                i += 1
                continue

            if info and info.entry is None and self._is_morphological_proper_name(info.parse):
                name_lemma = str(getattr(info.parse, "normal_form", token))
                out.append(self._preserve_case(token, self.transliterate_ru_to_vaelori(name_lemma)))
                i += 1
                continue

            if info and info.entry:
                lemma = str(info.entry["lemma"])
                pos = self._pos(info)
                # Proper names and patronymics are never translated into an
                # automatically coined dictionary placeholder. They travel
                # through the readable transliteration bridge instead.
                if pos in {"имя собственное", "отчество"}:
                    name_lemma = info.lemma or self._entry_gloss(info.entry)
                    out.append(self._preserve_case(token, self.transliterate_ru_to_vaelori(name_lemma)))
                    i += 1
                    continue
                if pos == "служебное слово":
                    lemma = lemma.lower()
                is_plural = (self._tag(info.parse, "number") == "plur" or i in force_plural) and i not in force_singular
                if self._norm(info.lemma or "") in MASS_NOUN_LEMMAS:
                    is_plural = False
                if self._is_noun(info) and is_plural:
                    lemma = self._pluralize_vaelori(lemma)

                prefix: str | None = None
                if self._is_verb(info):
                    mood = self._tag(info.parse, "mood")
                    if mood == "impr":
                        prefix = "ha"
                    elif i in force_future:
                        prefix = "zi"
                    else:
                        prefix = self._tense_prefix(info.parse)
                if prefix:
                    out.append(prefix + " ")
                out.append(self._preserve_case(token, lemma))
            else:
                out.append(self.transliterate_ru_to_vaelori(token))
            i += 1

        result = "".join(out)
        result = re.sub(r"[ \t]{2,}", " ", result)
        # A yes/no Vælori question uses ei at the end. Wh-questions already
        # carry an interrogative word and do not receive the yes/no marker.
        if re.search(r"\?\s*[\"'»)]*$", result):
            words = [self._norm(t) for t in TOKEN_RE.findall(result) if WORD_RE.match(t)]
            if not any(w in WH_WORDS for w in words[:2]):
                trimmed = result.rstrip()
                trailing = ""
                while trimmed and trimmed[-1] in "\"'»)]":
                    trailing = trimmed[-1] + trailing
                    trimmed = trimmed[:-1]
                q = trimmed.rfind("?")
                before = trimmed[:q].rstrip()
                if not before.casefold().endswith(" ei"):
                    result = before + " ei" + trimmed[q:] + trailing
        return result

    def _entry_gloss(self, entry: dict[str, Any]) -> str:
        aliases = self._aliases(str(entry.get("ru", "")))
        return aliases[0] if aliases else str(entry.get("ru", ""))

    def _morph_parse_for(self, word: str, pos: str | None = None) -> Any | None:
        parses = self._parse_cached(self._norm(word))
        if not parses:
            return None
        if pos == "NOUN":
            return next((p for p in parses if self._tag(p, "POS") == "NOUN"), parses[0])
        if pos == "INFN":
            return next((p for p in parses if self._tag(p, "POS") == "INFN"), parses[0])
        if pos == "ADJF":
            return next((p for p in parses if self._tag(p, "POS") == "ADJF"), parses[0])
        return parses[0]

    def _inflect_verb(
        self,
        base: str,
        tense: str | None,
        subject: str | None,
        *,
        imperative: bool = False,
        subject_gender: str | None = None,
    ) -> str:
        subject = subject or "sa"
        person, number = {
            "na": ("1per", "sing"), "ta": ("2per", "sing"), "sa": ("3per", "sing"),
            "nara": ("1per", "plur"), "tara": ("2per", "plur"), "sara": ("3per", "plur"),
        }.get(subject, ("3per", "sing"))
        parse = self._morph_parse_for(base, "INFN")
        if parse is None:
            # Exact, deliberately small fallback for the core words.
            fallback = {
                "быть": {"pres": ["есть", "есть", "есть", "есть", "есть", "есть"], "past": "был", "past_pl": "были"},
                "любить": {"pres": ["люблю", "любишь", "любит", "любим", "любите", "любят"], "past": "любил", "past_pl": "любили"},
                "видеть": {"pres": ["вижу", "видишь", "видит", "видим", "видите", "видят"], "past": "видел", "past_pl": "видели"},
                "говорить": {"pres": ["говорю", "говоришь", "говорит", "говорим", "говорите", "говорят"], "past": "говорил", "past_pl": "говорили"},
                "знать": {"pres": ["знаю", "знаешь", "знает", "знаем", "знаете", "знают"], "past": "знал", "past_pl": "знали"},
                "хотеть": {"pres": ["хочу", "хочешь", "хочет", "хотим", "хотите", "хотят"], "past": "хотел", "past_pl": "хотели"},
                "идти": {"pres": ["иду", "идёшь", "идёт", "идём", "идёте", "идут"], "past": "шёл", "past_pl": "шли"},
                "жить": {"pres": ["живу", "живёшь", "живёт", "живём", "живёте", "живут"], "past": "жил", "past_pl": "жили"},
                "мочь": {"pres": ["могу", "можешь", "может", "можем", "можете", "могут"], "past": "мог", "past_pl": "могли"},
            }
            forms = fallback.get(self._norm(base))
            if not forms:
                return base
            idx = [("1per", "sing"), ("2per", "sing"), ("3per", "sing"), ("1per", "plur"), ("2per", "plur"), ("3per", "plur")].index((person, number))
            if imperative:
                return {"идти": "иди", "говорить": "говори", "любить": "люби", "жить": "живи"}.get(self._norm(base), base)
            if tense == "pres":
                return forms["pres"][idx]
            if tense == "past":
                if number == "plur":
                    return forms["past_pl"]
                if subject_gender == "femn":
                    return {"быть": "была", "любить": "любила", "видеть": "видела", "говорить": "говорила", "знать": "знала", "хотеть": "хотела", "идти": "шла", "жить": "жила"}.get(self._norm(base), forms["past"])
                if subject_gender == "neut":
                    return {"быть": "было", "любить": "любило", "видеть": "видело", "говорить": "говорило", "знать": "знало", "хотеть": "хотело", "идти": "шло", "жить": "жило"}.get(self._norm(base), forms["past"])
                return forms["past"]
            if tense == "futr":
                auxiliary = {
                    ("1per", "sing"): "буду", ("2per", "sing"): "будешь", ("3per", "sing"): "будет",
                    ("1per", "plur"): "будем", ("2per", "plur"): "будете", ("3per", "plur"): "будут",
                }[(person, number)]
                return auxiliary if self._norm(base) == "быть" else f"{auxiliary} {base}"
            return base

        try:
            if imperative:
                inflected = parse.inflect({"impr", "plur" if number == "plur" else "sing"})
                return inflected.word if inflected else base
            if tense == "pres":
                inflected = parse.inflect({"pres", person, number})
                if inflected:
                    return inflected.word
                # Perfective verbs have future forms where imperfectives have present.
                inflected = parse.inflect({"futr", person, number})
                return inflected.word if inflected else base
            if tense == "past":
                if number == "plur":
                    tags = {"past", "plur"}
                else:
                    # Noun gender can be inferred for lexical subjects. A
                    # genderless personal pronoun defaults to masculine Russian.
                    tags = {"past", subject_gender if subject_gender in {"masc", "femn", "neut"} else "masc"}
                inflected = parse.inflect(tags)
                return inflected.word if inflected else base
            if tense == "futr":
                if self._norm(base) == "быть":
                    return {
                        ("1per", "sing"): "буду", ("2per", "sing"): "будешь", ("3per", "sing"): "будет",
                        ("1per", "plur"): "будем", ("2per", "plur"): "будете", ("3per", "plur"): "будут",
                    }[(person, number)]
                if self._tag(parse, "aspect") == "perf":
                    inflected = parse.inflect({"futr", person, number})
                    return inflected.word if inflected else base
                auxiliary = {
                    ("1per", "sing"): "буду", ("2per", "sing"): "будешь", ("3per", "sing"): "будет",
                    ("1per", "plur"): "будем", ("2per", "plur"): "будете", ("3per", "plur"): "будут",
                }[(person, number)]
                return f"{auxiliary} {base}"
        except Exception:  # noqa: BLE001
            LOG.debug("Could not inflect verb %r", base, exc_info=True)
        return base

    def _inflect_noun(self, base: str, case: str | None = None, number: str | None = None) -> str:
        if not self.morph:
            fallback = FALLBACK_CASES.get(self._norm(base))
            if fallback and case:
                return fallback.get(case, base)
            if fallback and number == "plur":
                plural = {"дом": "дома", "вода": "воды", "планета": "планеты", "кошка": "кошки", "друг": "друзья", "человек": "люди", "звезда": "звезды"}
                return plural.get(self._norm(base), self._pluralize_ru(base))
            return base
        try:
            parse = self._morph_parse_for(base, "NOUN")
            if not parse:
                return base
            tags: set[str] = set()
            if case:
                tags.add(case)
            elif number == "plur":
                tags.add("nomn")
            if number:
                tags.add(number)
            if tags:
                inflected = parse.inflect(tags)
                return inflected.word if inflected else base
        except Exception:  # noqa: BLE001
            LOG.debug("Could not inflect noun %r", base, exc_info=True)
        return base

    def _agree_adjective(self, adjective: str, noun_form: str, *, fallback_case: str = "nomn") -> str:
        if not self.morph:
            norm_noun = self._norm(noun_form)
            noun_lemma = FALLBACK_NOUN_LEMMAS.get(norm_noun, norm_noun)
            noun_lemma = {v: k for k, v in FALLBACK_NOUN_LEMMAS.items()}.get(norm_noun, noun_lemma)
            case = fallback_case
            for lemma, forms in FALLBACK_CASES.items():
                if norm_noun == self._norm(lemma):
                    noun_lemma = lemma
                elif norm_noun in {self._norm(v) for v in forms.values()}:
                    noun_lemma = lemma
                    case = next((k for k, v in forms.items() if self._norm(v) == norm_noun), fallback_case)
            feminine = noun_lemma.endswith(("а", "я"))
            neuter = noun_lemma.endswith(("о", "е"))
            if adjective.endswith(("ый", "ой", "ий")):
                stem = adjective[:-2]
                if feminine:
                    ending = "ую" if case == "accs" else "ой" if case in {"gent", "datv", "ablt", "loct"} else "ая"
                elif neuter:
                    ending = "ое"
                else:
                    ending = "ые" if case == "plur" else adjective[-2:]
                return stem + ending
            return adjective
        try:
            noun_parse = self._morph_parse_for(noun_form, "NOUN")
            adj_parse = self._morph_parse_for(adjective, "ADJF")
            if not noun_parse or not adj_parse:
                return adjective
            tags = {self._tag(noun_parse, "gender") or "masc", self._tag(noun_parse, "number") or "sing"}
            case = self._tag(noun_parse, "case") or fallback_case
            tags.add(case)
            inflected = adj_parse.inflect(tags)
            return inflected.word if inflected else adjective
        except Exception:  # noqa: BLE001
            LOG.debug("Could not agree adjective %r with %r", adjective, noun_form, exc_info=True)
            return adjective

    def _agree_determiner(
        self, key: str, noun_form: str, *, number: str | None = None,
        case: str | None = None, animate: bool = False,
    ) -> str:
        """Inflect Vælori demonstratives di/do to agree with the following noun."""
        base = "этот" if key == "di" else "тот"
        if self.morph:
            noun_parse = self._morph_parse_for(noun_form, "NOUN")
            determiner_parse = self._morph_parse_for(base, "ADJF")
            if noun_parse and determiner_parse:
                tags = {
                    self._tag(noun_parse, "gender") or "masc",
                    self._tag(noun_parse, "number") or number or "sing",
                    self._tag(noun_parse, "case") or case or "nomn",
                }
                noun_animacy = self._tag(noun_parse, "animacy")
                if noun_animacy in {"anim", "inan"}:
                    tags.add(noun_animacy)
                elif animate:
                    tags.add("anim")
                inflected = determiner_parse.inflect(tags)
                if inflected:
                    return inflected.word

        # Conservative fallback: enough to keep common singular/plural forms
        # grammatical when the full morphology package is not installed.
        noun_key = self._norm(noun_form)
        root = FALLBACK_NOUN_LEMMAS.get(noun_key, noun_key)
        if root not in FALLBACK_CASES:
            for lemma, forms in FALLBACK_CASES.items():
                if noun_key in {self._norm(v) for v in forms.values()}:
                    root = lemma
                    if case is None:
                        case = next((name for name, value in forms.items() if self._norm(value) == noun_key), None)
                    break
        number = number or "sing"
        case = case or "nomn"
        gender = "femn" if root.endswith(("а", "я")) else "neut" if root.endswith(("о", "е")) else "masc"
        forms = {
            "di": {
                ("masc", "sing", "nomn"): "этот", ("masc", "sing", "accs"): "этого" if animate else "этот",
                ("masc", "sing", "gent"): "этого", ("masc", "sing", "datv"): "этому",
                ("masc", "sing", "ablt"): "этим", ("masc", "sing", "loct"): "этом",
                ("femn", "sing", "nomn"): "эта", ("femn", "sing", "accs"): "эту",
                ("femn", "sing", "gent"): "этой", ("femn", "sing", "datv"): "этой",
                ("femn", "sing", "ablt"): "этой", ("femn", "sing", "loct"): "этой",
                ("neut", "sing", "nomn"): "это", ("neut", "sing", "accs"): "это",
                ("neut", "sing", "gent"): "этого", ("neut", "sing", "datv"): "этому",
                ("neut", "sing", "ablt"): "этим", ("neut", "sing", "loct"): "этом",
                ("masc", "plur", "nomn"): "эти", ("femn", "plur", "nomn"): "эти",
                ("neut", "plur", "nomn"): "эти", ("masc", "plur", "accs"): "эти" if not animate else "этих",
                ("femn", "plur", "accs"): "эти" if not animate else "этих", ("neut", "plur", "accs"): "эти",
                ("masc", "plur", "gent"): "этих", ("femn", "plur", "gent"): "этих", ("neut", "plur", "gent"): "этих",
                ("masc", "plur", "datv"): "этим", ("femn", "plur", "datv"): "этим", ("neut", "plur", "datv"): "этим",
                ("masc", "plur", "ablt"): "этими", ("femn", "plur", "ablt"): "этими", ("neut", "plur", "ablt"): "этими",
                ("masc", "plur", "loct"): "этих", ("femn", "plur", "loct"): "этих", ("neut", "plur", "loct"): "этих",
            },
            "do": {
                ("masc", "sing", "nomn"): "тот", ("masc", "sing", "accs"): "того" if animate else "тот",
                ("masc", "sing", "gent"): "того", ("masc", "sing", "datv"): "тому",
                ("masc", "sing", "ablt"): "тем", ("masc", "sing", "loct"): "том",
                ("femn", "sing", "nomn"): "та", ("femn", "sing", "accs"): "ту",
                ("femn", "sing", "gent"): "той", ("femn", "sing", "datv"): "той",
                ("femn", "sing", "ablt"): "той", ("femn", "sing", "loct"): "той",
                ("neut", "sing", "nomn"): "то", ("neut", "sing", "accs"): "то",
                ("neut", "sing", "gent"): "того", ("neut", "sing", "datv"): "тому",
                ("neut", "sing", "ablt"): "тем", ("neut", "sing", "loct"): "том",
                ("masc", "plur", "nomn"): "те", ("femn", "plur", "nomn"): "те",
                ("neut", "plur", "nomn"): "те", ("masc", "plur", "accs"): "те" if not animate else "тех",
                ("femn", "plur", "accs"): "те" if not animate else "тех", ("neut", "plur", "accs"): "те",
                ("masc", "plur", "gent"): "тех", ("femn", "plur", "gent"): "тех", ("neut", "plur", "gent"): "тех",
                ("masc", "plur", "datv"): "тем", ("femn", "plur", "datv"): "тем", ("neut", "plur", "datv"): "тем",
                ("masc", "plur", "ablt"): "теми", ("femn", "plur", "ablt"): "теми", ("neut", "plur", "ablt"): "теми",
                ("masc", "plur", "loct"): "тех", ("femn", "plur", "loct"): "тех", ("neut", "plur", "loct"): "тех",
            },
        }
        return forms[key].get((gender, number, case), base)

    def _possessive_for_noun(self, pronoun: str, noun: str | None) -> str:
        forms = {
            "na": ("мой", "моя", "моё", "мои"), "ta": ("твой", "твоя", "твоё", "твои"),
            "sa": ("его", "его", "его", "его"), "nara": ("наш", "наша", "наше", "наши"),
            "tara": ("ваш", "ваша", "ваше", "ваши"), "sara": ("их", "их", "их", "их"),
        }
        choices = forms.get(pronoun, ("мой", "моя", "моё", "мои"))
        if self.morph and noun:
            parse = self._morph_parse_for(noun, "NOUN")
            if parse:
                if self._tag(parse, "number") == "plur":
                    return choices[3]
                gender = self._tag(parse, "gender")
                return choices[1] if gender == "femn" else choices[2] if gender == "neut" else choices[0]
        if noun and self._norm(noun) in {"кошка", "вода", "планета", "звезда"}:
            return choices[1]
        if noun and self._norm(noun) in {"люди", "дома", "друзья"}:
            return choices[3]
        return choices[0]

    def _is_entry_noun(self, entry: dict[str, Any]) -> bool:
        pos = str(entry.get("part_of_speech", "")).lower()
        if "существ" in pos or pos in {"имя собственное", "отчество", "noun"}:
            return True
        if pos and pos != "не указана":
            return False
        info = self.lookup_ru(self._entry_gloss(entry))
        return self._is_noun(info)

    def _next_vaelori_is_noun(self, tokens: Sequence[str], start: int) -> bool:
        for candidate in tokens[start:]:
            if candidate.isspace():
                continue
            if not WORD_RE.match(candidate):
                return False
            key = self._norm(candidate)
            entry = self.vaelori_index.get(key)
            if entry is None and key.endswith(self.plural_suffix):
                entry = self.vaelori_index.get(key[:-len(self.plural_suffix)])
            if entry is None:
                return False
            pos = str(entry.get("part_of_speech", "")).lower()
            return self._is_entry_noun(entry)
        return False

    def _next_noun_agreement(self, tokens: Sequence[str], start: int) -> tuple[str, str | None]:
        """Infer person/number and gender of a following noun for existential past tense."""
        for candidate in tokens[start:]:
            if candidate.isspace():
                continue
            if not WORD_RE.match(candidate):
                return "sa", None
            key = self._norm(candidate)
            entry = self.vaelori_index.get(key)
            plural = False
            if entry is None and key.endswith(self.plural_suffix):
                entry = self.vaelori_index.get(key[:-len(self.plural_suffix)])
                plural = entry is not None
            if entry is None or not self._is_entry_noun(entry):
                return "sa", None
            base = self._entry_gloss(entry)
            info = self.lookup_ru(base)
            number = "plur" if plural or self._tag(info.parse, "number") == "plur" else "sing"
            gender = self._tag(info.parse, "gender")
            if gender not in {"masc", "femn", "neut"}:
                gender = "femn" if base.endswith(("а", "я")) else "neut" if base.endswith(("о", "е")) else "masc"
            return ("sara" if number == "plur" else "sa"), gender
        return "sa", None

    def _pronoun_case(self, pronoun: str, pending_preposition: str | None, verb_seen: bool) -> str:
        if pending_preposition == "possessive":
            return PREPOSITIONAL_PRONOUN_FORMS.get(pronoun, PRONOUN_RU.get(pronoun, {}).get("gent", pronoun))
        elif pending_preposition:
            case = PREPOSITION_CASE.get(pending_preposition, "accs")
        else:
            case = "accs" if verb_seen else "nomn"
        return PRONOUN_RU.get(pronoun, {}).get(case, PRONOUN_RU.get(pronoun, {}).get("nomn", pronoun))

    def translate_vaelori_to_ru(self, text: str) -> str:
        """Translate Vælori using clause-level tense, argument and case context."""
        tokens = TOKEN_RE.findall(text)
        out: list[str] = []
        pending_tense: str | None = None
        pending_negative = False
        pending_progressive = False
        pending_imperative = False
        pending_modal: str | None = None
        pending_preposition: str | None = None
        possessive_construction_pending = False
        possessive_pending = False
        held_noun: str | None = None
        subject: str | None = None
        subject_noun: str | None = None
        subject_gender: str | None = None
        verb_seen = False
        pending_copula = False
        pending_copula_case: str | None = None
        pending_adjectives: list[int] = []
        pending_determiners: list[tuple[int, str]] = []
        pending_question_marker = False

        for token_index, token in enumerate(tokens):
            if not WORD_RE.match(token):
                if token in {".", "!", "?", ";"}:
                    if pending_question_marker:
                        out.append("?")
                        pending_question_marker = False
                    else:
                        out.append(token)
                    pending_tense = None
                    pending_negative = False
                    pending_progressive = False
                    pending_imperative = False
                    pending_modal = None
                    pending_preposition = None
                    possessive_construction_pending = False
                    possessive_pending = False
                    held_noun = None
                    subject = None
                    subject_noun = None
                    subject_gender = None
                    verb_seen = False
                    pending_copula = False
                    pending_copula_case = None
                    pending_adjectives = []
                    pending_determiners = []
                else:
                    out.append(token)
                continue
            key = self._norm(token)

            if key in {"ka", "vo", "zi"}:
                pending_tense = {"ka": "pres", "vo": "past", "zi": "futr"}[key]
                continue
            if key == "nu":
                pending_negative = True
                continue
            if key == "sha":
                pending_progressive = True
                continue
            if key == "ha":
                pending_imperative = True
                continue
            if key == "ei":
                pending_question_marker = True
                continue
            if key in {"da", "un"}:
                continue
            if key == "de":
                possessive_pending = True
                # The canonical Vælori order is noun + de + possessor; Russian
                # prefers the possessive before the noun, so hold the noun back.
                while out and isinstance(out[-1], str) and out[-1].isspace():
                    out.pop()
                if out and isinstance(out[-1], str) and re.search(r"[А-Яа-яЁё]$", out[-1]):
                    held_noun = out.pop()
                continue
            if key in {"kan", "mus"}:
                pending_modal = key
                continue

            if key in self.vaelori_numeral_index:
                out.append(self._preserve_case(token, self.vaelori_numeral_index[key]))
                continue

            if key in self.vaelori_function_index:
                if key in PRONOUN_RU:
                    ru_pronoun = self._pronoun_case(key, pending_preposition, verb_seen)
                    # A pronoun after a preposition is not sentence-initial in
                    # Russian, even if its Vælori token was capitalized by the
                    # source sentence: "Ve Na ..." -> "У меня ...".
                    if pending_preposition:
                        out.append(ru_pronoun.lower())
                    else:
                        out.append(self._preserve_case(token, ru_pronoun))
                    if not verb_seen and subject is None:
                        subject = key
                    if possessive_pending:
                        possessive = self._possessive_for_noun(key, held_noun)
                        sentence_start = not any(re.search(r"[А-Яа-яЁёA-Za-z]", part) for part in out[:-1])
                        if sentence_start and possessive:
                            possessive = possessive[:1].upper() + possessive[1:]
                        out[-1] = possessive
                        if held_noun:
                            held_noun = held_noun[:1].lower() + held_noun[1:]
                            out.append(" ")
                            out.append(held_noun)
                        held_noun = None
                        possessive_pending = False
                    pending_preposition = None
                    continue
                if key in PREPOSITION_RU:
                    ru_prep = PREPOSITION_RU[key]
                    if key == "ve" and self._is_existential_possessive_pattern(tokens, token_index):
                        ru_prep = "у"
                        pending_preposition = "possessive"
                        possessive_construction_pending = True
                    elif key == "ve":
                        ru_prep = "в"
                        pending_preposition = key
                    else:
                        pending_preposition = key
                    out.append(self._preserve_case(token, ru_prep))
                    continue
                ru_word = self.vaelori_function_index[key]
                out.append(self._preserve_case(token, ru_word))
                if key in {"di", "do"}:
                    pending_determiners.append((len(out) - 1, key))
                continue

            entry = self.vaelori_index.get(key)
            plural = False
            if entry is None and key.endswith(self.plural_suffix) and len(key) > len(self.plural_suffix) + 1:
                candidate = key[:-len(self.plural_suffix)]
                possible = self.vaelori_index.get(candidate)
                if possible and self._is_entry_noun(possible):
                    entry = possible
                    plural = True

            if entry:
                base = self._entry_gloss(entry)
                info = self.lookup_ru(base)
                pos = str(entry.get("part_of_speech", "")).lower()
                if pos == "не указана":
                    pos = self._pos(info)

                if "прилаг" in pos:
                    next_is_noun = self._next_vaelori_is_noun(tokens, token_index + 1)
                    if pending_copula and not next_is_noun:
                        adjective = self._agree_adjective(base, subject_noun) if subject_noun else base
                        out.append(self._preserve_case(token, adjective))
                        pending_copula = False
                    else:
                        out.append(self._preserve_case(token, base))
                        if next_is_noun:
                            pending_adjectives.append(len(out) - 1)
                    continue

                if "существ" in pos or pos in {"имя собственное", "отчество"}:
                    case = PREPOSITION_CASE.get(pending_preposition)
                    if pending_copula:
                        case = pending_copula_case
                    elif case is None and verb_seen:
                        case = "accs"
                    number = "plur" if plural else ("plur" if self._tag(info.parse, "number") == "plur" else "sing")
                    noun_ru = self._inflect_noun(base, case=case, number=number)
                    if plural and noun_ru == base:
                        noun_ru = self._pluralize_ru(base)
                    out.append(self._preserve_case(token, noun_ru))
                    for adj_index in pending_adjectives:
                        out[adj_index] = self._preserve_case(out[adj_index], self._agree_adjective(out[adj_index], noun_ru))
                    pending_adjectives.clear()
                    animacy = self._tag(info.parse, "animacy") == "anim"
                    for det_index, det_key in pending_determiners:
                        out[det_index] = self._preserve_case(
                            out[det_index], self._agree_determiner(det_key, noun_ru, number=number, case=case, animate=animacy)
                        )
                    pending_determiners.clear()
                    if not verb_seen and subject is None:
                        subject_noun = noun_ru
                        subject = "sara" if number == "plur" else "sa"
                        subject_parse = self._morph_parse_for(noun_ru, "NOUN") if self.morph else None
                        subject_gender = self._tag(subject_parse, "gender")
                    elif pending_copula and subject_noun is None:
                        subject_noun = noun_ru
                    pending_copula = False
                    pending_copula_case = None
                    pending_preposition = None
                    possessive_construction_pending = False
                    continue

                if "глагол" in pos:
                    tense = pending_tense
                    if self._norm(base) == "быть" and possessive_construction_pending:
                        if pending_negative:
                            out.append("нет")
                            pending_copula_case = "gent"
                        elif tense == "pres":
                            out.append("есть")
                            pending_copula_case = None
                        elif tense == "past":
                            existential_subject, existential_gender = self._next_noun_agreement(tokens, token_index + 1)
                            out.append(self._inflect_verb(base, tense, existential_subject, subject_gender=existential_gender))
                            pending_copula_case = None
                        else:
                            existential_subject, existential_gender = self._next_noun_agreement(tokens, token_index + 1)
                            out.append(self._inflect_verb(base, tense, existential_subject, subject_gender=existential_gender))
                            pending_copula_case = None
                        pending_negative = False
                        pending_tense = None
                        pending_copula = True
                        verb_seen = True
                        continue
                    # The present copula is zero-marked in natural Russian.
                    if self._norm(base) == "быть" and tense == "pres":
                        if pending_negative:
                            out.append("не ")
                        pending_negative = False
                        pending_progressive = False
                        pending_tense = None
                        verb_seen = True
                        pending_copula = True
                        pending_copula_case = None
                        continue

                    if pending_modal:
                        modal_lemma = "мочь" if pending_modal == "kan" else "должен"
                        if pending_modal == "kan":
                            modal_word = self._inflect_verb(modal_lemma, tense, subject, subject_gender=subject_gender)
                        else:
                            modal_word = self._inflect_adjective_modal(modal_lemma, subject)
                            if tense == "futr":
                                future_aux = {"na": "буду", "ta": "будешь", "sa": "будет", "nara": "будем", "tara": "будете", "sara": "будут"}.get(subject or "sa", "будет")
                                modal_word = f"{future_aux} {modal_word}"
                        if pending_negative:
                            out.append("не ")
                        out.append(modal_word)
                        out.append(" ")
                        out.append(base)
                        pending_modal = None
                    else:
                        verb_word = self._inflect_verb(base, tense, subject, imperative=pending_imperative, subject_gender=subject_gender)
                        if pending_negative:
                            out.append("не ")
                        if pending_progressive:
                            out.append("сейчас ")
                        out.append(verb_word)
                    pending_negative = False
                    pending_progressive = False
                    pending_imperative = False
                    pending_tense = None
                    pending_preposition = None
                    verb_seen = True
                    if self._norm(base) == "быть":
                        pending_copula = True
                        pending_copula_case = "ablt"
                    continue

                if pos == "наречие":
                    out.append(self._preserve_case(token, base))
                    continue

                # Unknown POS in a generated row: keep its dictionary mapping.
                out.append(self._preserve_case(token, base))
                pending_preposition = None
                continue

            # Unknown Latin token is most likely a transliterated proper name.
            out.append(self.transliterate_vaelori_to_ru(token))

        if pending_question_marker:
            out.append("?")
        result = "".join(out)
        result = re.sub(r"[ \t]+([,.;:!?])", r"\1", result)
        result = re.sub(r"[ \t]{2,}", " ", result)
        result = re.sub(r"\s+([»])", r"\1", result).strip()
        return result

    def _inflect_adjective_modal(self, base: str, subject: str | None) -> str:
        # Vælori mus is modal obligation. Russian defaults to masculine singular
        # because grammatical gender is absent in Vælori; plural subjects use plural.
        if not self.morph:
            return "должны" if subject in {"nara", "tara", "sara"} else "должен"
        parse = self._morph_parse_for(base, "ADJF")
        if not parse:
            return base
        try:
            tags = {"plur" if subject in {"nara", "tara", "sara"} else "masc", "nomn"}
            inflected = parse.inflect(tags)
            return inflected.word if inflected else base
        except Exception:  # noqa: BLE001
            return base

    @staticmethod
    def _pluralize_ru(base: str) -> str:
        # A safety fallback only; full plural inflection uses pymorphy3.
        if base.endswith(("а", "я")):
            return base[:-1] + ("ы" if base.endswith("а") else "и")
        if base.endswith(("о", "е")):
            return base[:-1] + ("а" if base.endswith("о") else "я")
        return base + "ы"

    def describe(self, term: str) -> dict[str, Any] | None:
        """Return a compact dictionary record for /lookup."""
        key = self._norm(term)
        entry = self.vaelori_index.get(key)
        if entry:
            return {
                "term": term, "vaelori": entry.get("lemma"), "russian": entry.get("ru"),
                "part_of_speech": entry.get("part_of_speech", "не указана"),
                "status": entry.get("status", "unknown"), "source_pages": entry.get("source_pages", ""),
            }
        info = self.lookup_ru(term)
        if info.entry:
            entry_pos = str(info.entry.get("part_of_speech", "")).strip().lower()
            if entry_pos in {"имя собственное", "отчество"}:
                return {
                    "term": term, "vaelori": self.transliterate_ru_to_vaelori(info.lemma or str(info.entry.get("ru", term))),
                    "russian": info.entry.get("ru"), "part_of_speech": entry_pos,
                    "status": "transliteration", "source_pages": info.entry.get("source_pages", ""),
                }
            return {
                "term": term, "vaelori": info.entry.get("lemma"), "russian": info.entry.get("ru"),
                "part_of_speech": self._pos(info) or "не указана",
                "status": info.entry.get("status", "unknown"), "source_pages": info.entry.get("source_pages", ""),
            }
        return None

    def stats(self) -> dict[str, Any]:
        statuses: dict[str, int] = defaultdict(int)
        for entry in self.dictionary:
            statuses[str(entry.get("status", "unknown"))] += 1
        return {
            "dictionary_entries": len(self.dictionary),
            "canonical_entries": statuses.get("canonical-v1.0", 0),
            "coined_entries": statuses.get("coined-v1.1", 0),
            "proper_name_entries": self.proper_name_entries,
            "function_words": len(self.function_words),
            "numerals": len(self.numerals),
            "morphology": "pymorphy3" if self.morph_available else "degraded",
            "morphology_error": self.morph_error,
            "version": self.data.get("language", {}).get("version", "1.1"),
            "data_source": self.data_source,
        }

