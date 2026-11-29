"""Собирает все строки для перевода в locales/keys.json (список русских строк)."""
import ast, json, os, sys
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, root)
keys = []
def add(s):
    if s not in keys:
        keys.append(s)
for fn in ("multilink_app.py", "setup_app.py"):
    tree = ast.parse(open(os.path.join(root, fn), encoding="utf-8").read())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "tr" and node.args \
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            add(node.args[0].value)
        # предупреждения: warn.append(("текст", {...}))
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "append" \
                and getattr(node.func.value, "id", None) == "warn" and node.args \
                and isinstance(node.args[0], ast.Tuple) and isinstance(node.args[0].elts[0], ast.Constant):
            add(node.args[0].elts[0].value)
# строки, которые переводятся через tr(переменная)
src = open(os.path.join(root, "multilink_app.py"), encoding="utf-8").read()
ns = {}
for name in ("PERIODS", "GAME_REGIONS"):
    start = src.index(name + " = ")
    end = src.index("}", start) + 1
    ns[name] = ast.literal_eval(src[start + len(name) + 3:end])
for k in ns["PERIODS"]:
    add(k)
for k in ns["GAME_REGIONS"]:
    add(k)
for k in ("Торренты", "Xbox и Windows", "Лаунчеры", "Облака", "Загрузчики", "Свои программы", "ГБ", "МБ", "КБ", "Б"):
    add(k)
json.dump(keys, open(os.path.join(root, "locales", "keys.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(len(keys), "keys")
