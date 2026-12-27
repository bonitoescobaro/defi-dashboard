"""Достать имя из модуля, даже если объект модуля устарел.

Зачем это нужно: Streamlit перезапускает *скрипт*, но не процесс. Модуль,
импортированный до обновления файла, остаётся в `sys.modules` старым, и
`from src.goals import eta_line` падает с ImportError: файл в контейнере уже
новый, а объект модуля — прежний, без новой функции. Ошибка при этом выглядит
загадочно: в трассировке нет ни одной строки внутри модуля, только импорт.

27.12.2026 так и упало облако: `app.py` — новый, `src/goals.py` на диске — новый,
а в `sys.modules` — старый. Перезапуск контейнера лечит, но требовать его после
каждой правки нельзя.

`fresh` берёт имя как обычно, а если его нет — перечитывает модуль с диска.
В обычном случае это одна проверка `hasattr` и никакой цены.
"""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any


def fresh(module: ModuleType, name: str) -> Any:
    """Атрибут модуля; при отсутствии — после перечитывания модуля с диска.

    Если имени нет и в перечитанном файле, поднимаем `AttributeError` — ровно так
    же, как обычное обращение к несуществующему атрибуту. Молча вернуть None или
    заглушку значило бы спрятать настоящую поломку.
    """
    if hasattr(module, name):
        return getattr(module, name)
    try:
        module = importlib.reload(module)
    except ImportError as exc:      # нет ни в sys.modules, ни файла — перечитать нечего
        raise AttributeError(f"{module.__name__}.{name}") from exc
    return getattr(module, name)
