"""Validate the bundled Vælori JSON/CSV files using only the Python stdlib."""
from __future__ import annotations

import csv
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JSON_PATH = ROOT / "data" / "Vaelori_Language_Data_1.1.json"
CSV_PATH = ROOT / "data" / "Vaelori_Dictionary_1.1.csv"
REQUIRED_FIELDS = {"id", "lemma", "ru", "status"}


def norm(value: object) -> str:
    return unicodedata.normalize("NFC", str(value or "")).casefold().strip()


def main() -> int:
    errors: list[str] = []
    if not JSON_PATH.is_file():
        print(f"ERROR: missing {JSON_PATH}")
        return 1
    if not CSV_PATH.is_file():
        print(f"ERROR: missing {CSV_PATH}")
        return 1

    with JSON_PATH.open("r", encoding="utf-8") as file:
        data = json.load(file)
    rows = data.get("dictionary")
    if not isinstance(rows, list) or not rows:
        print("ERROR: dictionary must be a non-empty JSON array")
        return 1

    seen: set[str] = set()
    status_counts: Counter[str] = Counter()
    proper_names = 0
    for index, row in enumerate(rows):
        missing = REQUIRED_FIELDS - set(row)
        if missing:
            errors.append(f"row {index}: missing {', '.join(sorted(missing))}")
            continue
        lemma = norm(row["lemma"])
        if not lemma:
            errors.append(f"row {index}: empty lemma")
        elif lemma in seen:
            errors.append(f"row {index}: duplicate Vælori lemma {row['lemma']!r}")
        seen.add(lemma)
        if not norm(row["ru"]):
            errors.append(f"row {index}: empty Russian gloss")
        status_counts[str(row["status"])] += 1
        if str(row.get("part_of_speech", "")).lower() in {"имя собственное", "отчество"}:
            proper_names += 1

    with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as file:
        csv_rows = list(csv.DictReader(file))
    if len(csv_rows) != len(rows):
        errors.append(f"JSON/CSV row count mismatch: {len(rows)} vs {len(csv_rows)}")
    else:
        for index, (json_row, csv_row) in enumerate(zip(rows, csv_rows)):
            for field in ("id", "lemma", "ru", "status"):
                if norm(json_row.get(field)) != norm(csv_row.get(field)):
                    errors.append(f"row {index}: JSON/CSV mismatch in {field}")
                    break

    function_forms = [norm(item.get("form")) for item in data.get("function_words", [])]
    if len(function_forms) != len(set(function_forms)):
        errors.append("duplicate Vælori function-word forms")

    if errors:
        print(f"DATA VALIDATION FAILED ({len(errors)} issue(s))")
        for error in errors[:50]:
            print(" -", error)
        if len(errors) > 50:
            print(f" ... and {len(errors) - 50} more")
        return 1

    print("DATA VALIDATION OK")
    print(f"Language version: {data.get('language', {}).get('version', 'unknown')}")
    print(f"Dictionary rows: {len(rows):,}")
    print(f"Unique Vælori lemmas: {len(seen):,}")
    print(f"Canonical v1.0 entries: {status_counts.get('canonical-v1.0', 0):,}")
    print(f"Coined v1.1 entries: {status_counts.get('coined-v1.1', 0):,}")
    print(f"Proper-name/patronymic records (transliterated): {proper_names:,}")
    print(f"Function words: {len(function_forms):,}")
    print(f"Numerals: {len(data.get('numerals', [])):,}")
    print("CSV matches JSON for id, lemma, gloss and status.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
