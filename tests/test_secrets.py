"""Ключи окружения: на Cloud нет .env, поэтому каждый читаемый ключ обязан
переноситься из st.secrets. Забытый ключ ломает раздел молча — так и вышло
с ZERION_API_KEY: на Cloud позиции Fables не читались, а дашборд писал
«кошелёк не отдал позиции».
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _seeded_keys() -> set[str]:
    """Ключи, которые app.py перекладывает из st.secrets в окружение."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    match = re.search(r"for key in \(([^)]*)\):", src)
    if not match:
        raise AssertionError("не нашёл список ключей в seed_env_from_secrets")
    return set(re.findall(r'"([A-Z_]+)"', match.group(1)))


def _read_keys() -> set[str]:
    """Ключи, которые код реально читает из окружения через модуль env.

    Смотрим только файлы, которые импортируют ``get`` из src/env.py: иначе в
    набор попадут чужие словарные вызовы вида ``.get("USD")``.
    """
    keys: set[str] = set()
    for path in list((ROOT / "src").glob("*.py")) + [ROOT / "app.py"]:
        text = path.read_text(encoding="utf-8")
        if not re.search(r"from (?:\.|src\.)env import .*\bget\b", text):
            continue
        keys |= set(re.findall(r'(?<![.\w])get\(\s*"([A-Z_]+)"', text))
    return keys


class SecretsSeedingTest(unittest.TestCase):
    def test_every_key_read_by_code_is_seeded(self):
        missing = _read_keys() - _seeded_keys()
        self.assertEqual(
            missing, set(),
            f"ключи читаются, но не переносятся из st.secrets: {sorted(missing)}",
        )

    def test_secret_template_lists_the_same_keys(self):
        template = (ROOT / ".streamlit" / "secrets.toml.example").read_text(encoding="utf-8")
        listed = set(re.findall(r"^([A-Z_]+)\s*=", template, re.M))
        self.assertEqual(
            _seeded_keys() - listed, set(),
            "ключи переносятся из st.secrets, но их нет в шаблоне секретов",
        )


if __name__ == "__main__":
    unittest.main()
