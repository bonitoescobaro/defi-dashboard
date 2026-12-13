"""Headless-прогон всего приложения: ловим исключения в блоках страницы.

Запуск: .venv/Scripts/python.exe tools/app_smoke.py
"""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parent.parent / "app.py"

at = AppTest.from_file(str(APP), default_timeout=600)
at.run()

print("EXCEPTION:", at.exception)
print("ERRORS:", [e.value for e in at.error])
print("WARNINGS:", [w.value for w in at.warning][:6])
subheaders = [s.value for s in at.subheader]
print("SUBHEADERS:", subheaders)
print("DATAFRAMES:", len(at.dataframe), "METRICS:", len(at.metric), "CAPTIONS:", len(at.caption))
print("VALUATIONS INDEX:", [i for i, s in enumerate(subheaders) if "Valuations" in s])

labels = [s.label for s in at.selectbox]
print("SELECTBOXES:", labels)

token_box = next(s for s in at.selectbox if s.label == "Токен")
token_box.set_value("hype").run()
print("AFTER PICK hype — EXCEPTION:", at.exception, "ERRORS:", [e.value for e in at.error])

window_box = next(s for s in at.selectbox if s.label == "Ранжировать по окну")
window_box.set_value("7d").run()
print("AFTER WINDOW 7d — EXCEPTION:", at.exception, "ERRORS:", [e.value for e in at.error])

mine = next(c for c in at.checkbox if c.label.startswith("Только мои"))
mine.set_value(True).run()
print("AFTER FILTER MINE — EXCEPTION:", at.exception, "ERRORS:", [e.value for e in at.error])
print("DATAFRAMES AFTER:", len(at.dataframe))

