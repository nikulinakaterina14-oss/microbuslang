from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from vaelori_engine import VaeloriEngine

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "Vaelori_Language_Data_1.1.json"
CSV = ROOT / "data" / "Vaelori_Dictionary_1.1.csv"


def engine() -> VaeloriEngine:
    return VaeloriEngine(data_path=DATA, csv_path=CSV)


def test_loads_complete_dictionary_and_metadata() -> None:
    e = engine()
    stats = e.stats()
    assert stats["dictionary_entries"] == 62392
    assert stats["canonical_entries"] == 1000
    assert stats["coined_entries"] == 61392
    assert stats["function_words"] == 53
    assert e.vaelori_index["maren"]["ru"] == "видеть"


def test_russian_core_sentence() -> None:
    e = engine()
    assert e.translate_ru_to_vaelori("Я люблю тебя.") == "Na ka selen ta."


def test_russian_question_and_function_word_case() -> None:
    e = engine()
    assert e.translate_ru_to_vaelori("Ты видишь меня?") == "Ta ka maren na ei?"
    assert e.translate_ru_to_vaelori("Я и ты.") == "Na u ta."


def test_russian_analytic_future() -> None:
    e = engine()
    assert e.translate_ru_to_vaelori("Я буду говорить.") == "Na zi varel."


def test_russian_grammatical_possessive_reordering() -> None:
    e = engine()
    assert e.translate_ru_to_vaelori("Мой дом.") == "Kira de na."
    assert e.translate_vaelori_to_ru("Kira de na.") == "Мой дом."


def test_unknown_name_uses_readable_transliteration() -> None:
    e = engine()
    latin = e.transliterate_ru_to_vaelori("Ксюша")
    assert latin == "Ksyusha"
    assert e.transliterate_vaelori_to_ru(latin) == "Ксюша"


def test_dictionary_proper_names_are_transliterated_not_coined() -> None:
    e = engine()
    # The source orthographic book has a personal-name appendix. Those entries
    # are not translated to automatically generated pseudo-words.
    assert e.translate_ru_to_vaelori("Анна") == "Anna"
    assert e.translate_ru_to_vaelori("Иван") == "Ivan"
    name_card = e.describe("Анна")
    assert name_card is not None
    assert name_card["vaelori"] == "anna"
    assert name_card["status"] == "transliteration"
    assert "vuzifo" not in e.vaelori_index


def test_russian_mass_noun_genitive_is_not_plural_in_fallback() -> None:
    e = engine()
    # With no morphological library installed, exact known fallback forms are
    # deliberately conservative rather than guessing that вода/воды is plural.
    assert e.translate_ru_to_vaelori("Ты хочешь воды?") == "Ta ka kaven luma ei?"


def test_reverse_basic_sentence() -> None:
    e = engine()
    assert e.translate_vaelori_to_ru("Na ka selen ta.") == "Я люблю тебя."


def test_reverse_zero_copula() -> None:
    e = engine()
    assert e.translate_vaelori_to_ru("Na ka oren nemi.") == "Я человек."
    assert e.translate_vaelori_to_ru("Di kira ka oren mera.") == "Этот дом большой."


def test_reverse_tense_negation_and_question() -> None:
    e = engine()
    assert e.translate_vaelori_to_ru("Na nu ka doren.") == "Я не знаю."
    assert e.translate_vaelori_to_ru("Na zi varel.") == "Я буду говорить."
    assert e.translate_vaelori_to_ru("Kei ka varel ei?") == "Кто говорит?"


def test_reverse_preposition_case_and_modal() -> None:
    e = engine()
    assert e.translate_vaelori_to_ru("Nara vo zaren ve kira.") == "Мы жили в доме."
    assert e.translate_vaelori_to_ru("Ta ka kan ruvan du kira ei?") == "Ты можешь идти к дому?"


def test_reverse_adjective_agrees_with_object_noun_in_fallback() -> None:
    e = engine()
    assert e.translate_vaelori_to_ru("Na ka maren liri vora.") == "Я вижу красивую планету."


def test_reverse_plural_and_possessive() -> None:
    e = engine()
    assert e.translate_vaelori_to_ru("Falenen de na.") == "Мои друзья."
    assert e.translate_vaelori_to_ru("kiraen") == "дома"


def test_russian_existential_patterns_cover_negative_past_and_plural() -> None:
    e = engine()
    assert e.translate_ru_to_vaelori("У меня нет кошки.") == "Ve na nu ka oren nika."
    assert e.translate_ru_to_vaelori("У меня была кошка.") == "Ve na vo oren nika."
    assert e.translate_ru_to_vaelori("У меня будут кошки.") == "Ve na zi oren nikaen."


def test_reverse_existential_possessive_and_pronoun_case() -> None:
    e = engine()
    assert e.translate_vaelori_to_ru("Ve Na ka oren nika.") == "У меня есть кошка."
    assert e.translate_vaelori_to_ru("Ve Ta ka oren kira ei?") == "У тебя есть дом?"
    assert e.translate_vaelori_to_ru("Ve Sara ka oren luma.") == "У них есть вода."
    assert e.translate_vaelori_to_ru("Ve Na nu ka oren nika.") == "У меня нет кошки."
    assert e.translate_vaelori_to_ru("Ve Na vo oren nika.") == "У меня была кошка."
    assert e.translate_vaelori_to_ru("Ve Na zi oren nikaen.") == "У меня будут кошки."


def test_ru_unknown_name_and_punctuation_are_preserved() -> None:
    e = engine()
    value = e.translate_ru_to_vaelori("Ксюша, привет!")
    assert value.startswith("Ksyusha,")
    assert value.endswith("!")






def test_multiword_function_phrases_translate_as_units() -> None:
    e = engine()
    assert e.translate_ru_to_vaelori("До свидания!") == "Norei!"
    assert e.translate_ru_to_vaelori("Потому что я дома.") == "Ya na muvere."
    assert e.translate_vaelori_to_ru("Norei!") == "До свидания!"

def test_interrogative_glosses_are_cleaned_and_mapped() -> None:
    e = engine()
    assert e.translate_ru_to_vaelori("Как дела?") == "Muri dela?"
    assert e.translate_ru_to_vaelori("Где дом?") == "Nove kira?"
    assert e.translate_vaelori_to_ru("Muri?") == "Как?"

def test_demonstratives_agree_with_nouns_in_fallback() -> None:
    e = engine()
    assert e.translate_vaelori_to_ru("Di vora.") == "Эта планета."
    assert e.translate_vaelori_to_ru("Di kira.") == "Этот дом."
    assert e.translate_vaelori_to_ru("Na ka maren di vora.") == "Я вижу эту планету."


def test_multiple_questions_keep_sentence_boundaries_in_both_directions() -> None:
    e = engine()
    assert e.translate_ru_to_vaelori("Ты видишь меня? Я люблю тебя.") == "Ta ka maren na ei? Na ka selen ta."
    assert e.translate_vaelori_to_ru("Ta ka maren na ei? Na ka selen ta.") == "Ты видишь меня? Я люблю тебя."

def test_lookup_returns_provenance_status() -> None:
    e = engine()
    record = e.describe("maren")
    assert record is not None
    assert record["vaelori"] == "maren"
    assert record["status"] == "canonical-v1.0"


@pytest.mark.skipif(importlib.util.find_spec("pymorphy3") is None, reason="pymorphy3 is installed by requirements.txt")
def test_proper_name_declension_uses_dictionary_lemma_for_transliteration() -> None:
    e = VaeloriEngine(data_path=DATA, csv_path=CSV, require_morphology=True)
    assert e.translate_ru_to_vaelori("Я вижу Анну.") == "Na ka maren Anna."


@pytest.mark.skipif(importlib.util.find_spec("pymorphy3") is None, reason="pymorphy3 is installed by requirements.txt")
def test_full_russian_morphology_when_dependency_is_installed() -> None:
    e = VaeloriEngine(data_path=DATA, csv_path=CSV, require_morphology=True)
    assert e.translate_ru_to_vaelori("Я вижу красивую планету.") == "Na ka maren liri vora."
    assert e.translate_ru_to_vaelori("Я вижу кошек.") == "Na ka maren nikaen."
    assert e.translate_ru_to_vaelori("Ты хочешь воды?") == "Ta ka kaven luma ei?"
    assert e.translate_vaelori_to_ru("Ta ka kaven luma ei?") == "Ты хочешь воду?"
    assert e.translate_ru_to_vaelori("У меня нет кошки.") == "Ve na nu ka oren nika."
    assert e.translate_ru_to_vaelori("У меня будут кошки.") == "Ve na zi oren nikaen."
