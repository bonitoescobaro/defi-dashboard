"""Генерирую реестр пулов Fables (pool id -> slug, hook) прямо с сайта.

Реестр нужен, потому что контракт-линза принимает хук отдельным аргументом, а
индексатор отдаёт только pool id. Из pool id хук не выводится: он часть ключа
пула, и хеш необратим.
"""

import json
import re
import sys
import time
import urllib.request

OUT = r"C:\Users\Sergey\projects\defi-dashboard\src\fables_pools.py"


def text(url, tries=4, timeout=60):
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as exc:
            last = exc
            if attempt < tries - 1:
                time.sleep(2 + attempt * 2)
    raise RuntimeError(f"{type(last).__name__}: {last}")


def main():
    html = text("https://www.fables.fi/")
    srcs = re.findall(r'src="(/assets/[^"]+\.js)"', html)
    if not srcs:
        print("не нашёл бандл", file=sys.stderr)
        return 1
    js = text("https://www.fables.fi" + srcs[0])
    print("бандл:", srcs[0], len(js), "байт")

    records = {}
    for m in re.finditer(
        r'\{id:"(0x[a-fA-F0-9]{64})",slug:"([a-z0-9-]+)"[\s\S]{0,700}?hook:"(0x[a-fA-F0-9]{40})"',
        js,
    ):
        pid, slug, hook = m.group(1), m.group(2), m.group(3)
        records[pid] = (slug, hook)
    print("записей:", len(records))
    if len(records) < 10:
        print("слишком мало записей, формат бандла изменился", file=sys.stderr)
        return 1

    lines = [
        '"""Реестр пулов Fables: pool id -> (slug, hook).',
        "",
        "Сгенерировано из бандла сайта скриптом tools/make_fables_pools.py.",
        "Нужен потому, что контракт-линза Fables принимает хук отдельным",
        "аргументом, а индексатор отдаёт только pool id; обратно хук из id не",
        "выводится. Если Fables добавит пул, реестр надо перегенерировать.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "# pool id -> (slug, hook)",
        "FABLES_POOLS: dict[str, tuple[str, str]] = {",
    ]
    for pid in sorted(records):
        slug, hook = records[pid]
        lines.append(f'    "{pid}": ("{slug}", "{hook}"),')
    lines += [
        "}",
        "",
        "",
        "def slug_for(pool_id: str) -> str | None:",
        '    """Человекочитаемое имя пула по его id."""',
        "    entry = FABLES_POOLS.get(str(pool_id).lower())",
        "    return entry[0] if entry else None",
        "",
        "",
        "def hook_for(pool_id: str) -> str | None:",
        '    """Хук пула: без него контракт-линза не ответит по позициям."""',
        "    entry = FABLES_POOLS.get(str(pool_id).lower())",
        "    return entry[1] if entry else None",
        "",
    ]
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines))
    print("записано в", OUT)
    print("проверка eth:", records.get(
        "0xbac3aa3b91584a53a579b3c999a56756e954e59247e497bad1d25a4334bde551"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
