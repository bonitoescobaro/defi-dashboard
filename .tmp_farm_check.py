from pathlib import Path
from streamlit.testing.v1 import AppTest
at = AppTest.from_file(str(Path("app.py").resolve()), default_timeout=1500)
at.run()
print("EXCEPTION:", at.exception, "| ERRORS:", [e.value for e in at.error])
print("МЕТРИКИ:", [(m.label, m.value) for m in at.metric][:9])
for df in at.dataframe:
    cols = list(df.value.columns)
    if "Пул" in cols and "Статус" in cols and "Капитал" in cols:
        print("\nТАБЛИЦА ПОЗИЦИЙ:"); print(df.value.to_string(index=False))
    if "Теряешь в день" in cols:
        print("\nНАБЛЮДАТЕЛЬ:"); print(df.value.to_string(index=False))
for c in [c.value for c in at.caption if "Комиссии по дням" in c.value]:
    print("\nПОДПИСЬ:", c[:500])
