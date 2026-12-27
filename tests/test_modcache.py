"""`src.modcache`: имя из устаревшего объекта модуля (кэш sys.modules)."""

from __future__ import annotations

import importlib
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import ModuleType

from src.modcache import fresh

OLD = "def only_old():\n    return 'старое'\n"
NEW = OLD + "\n\ndef brand_new():\n    return 'новое'\n"


class FreshTest(unittest.TestCase):
    def test_existing_name_is_returned_as_is(self):
        module = ModuleType("probe")
        module.answer = 42
        self.assertEqual(fresh(module, "answer"), 42)
        self.assertIs(fresh(module, "answer"), module.answer)

    def test_missing_name_is_taken_after_reload(self):
        """Ровно облачный случай: файл на диске новее объекта модуля в sys.modules."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "probe_mod.py"
            path.write_text(OLD, encoding="utf-8")
            sys.path.insert(0, tmp)
            try:
                module = importlib.import_module("probe_mod")
                self.assertFalse(hasattr(module, "brand_new"))
                path.write_text(NEW, encoding="utf-8")      # файл обновился
                self.assertEqual(fresh(module, "brand_new")(), "новое")
                # и старое имя после перечитывания тоже на месте
                self.assertEqual(fresh(module, "only_old")(), "старое")
            finally:
                sys.path.remove(tmp)
                sys.modules.pop("probe_mod", None)

    def test_stale_module_without_the_name_still_raises(self):
        """Если функции нет и в файле — падаем честно, а не отдаём None."""
        module = ModuleType("empty")
        with self.assertRaises(AttributeError):
            fresh(module, "нет_такого")


if __name__ == "__main__":
    unittest.main()
