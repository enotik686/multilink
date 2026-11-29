"""locales/*.json -> translations.py (проверяет, что все ключи на месте и подстановки совпадают)."""
import json, os, re, sys
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, root)
from i18n import LANGUAGES

here = os.path.join(root, "locales")
keys = json.load(open(os.path.join(here, "keys.json"), encoding="utf-8"))
ph = lambda s: sorted(re.findall(r"\{(\w*)\}", s))
out, problems = {}, []
for code in LANGUAGES:
    if code == "ru":
        continue
    path = os.path.join(here, f"{code}.json")
    if not os.path.exists(path):
        problems.append(f"{code}: нет файла")
        continue
    data = json.load(open(path, encoding="utf-8"))
    missing = [k for k in keys if not data.get(k)]
    if missing:
        problems.append(f"{code}: нет перевода для {len(missing)} строк, например {missing[0][:40]!r}")
    for k in keys:
        if data.get(k) and ph(data[k]) != ph(k):
            problems.append(f"{code}: подстановки не совпадают в {k[:40]!r}")
    out[code] = {k: data[k] for k in keys if data.get(k)}
with open(os.path.join(root, "translations.py"), "w", encoding="utf-8", newline="\n") as f:
    f.write("# Создаётся автоматически из locales/*.json (locales/build_translations.py) — не править вручную.\n")
    f.write("TRANSLATIONS = " + json.dumps(out, ensure_ascii=False, indent=1) + "\n")
print("languages:", ", ".join(out), "| problems:", len(problems))
for p in problems:
    print("  ", p)
sys.exit(1 if "--strict" in sys.argv and problems else 0)
