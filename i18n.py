"""Переводы интерфейса Multilink.

Ключ — русская строка из кода (с {подстановками}); переводы лежат в translations.py:
TRANSLATIONS = {"en": {"русская строка": "English string", ...}, "de": {...}, ...}.
Нет перевода на выбранный язык — берётся английский, нет и его — русский оригинал.
"""
try:
    from translations import TRANSLATIONS
except ImportError:                                   # переводы ещё не собраны
    TRANSLATIONS = {}

# код языка -> название на самом языке (в таком порядке показываются в списке)
LANGUAGES = {
    "en": "English",
    "ru": "Русский",
    "uk": "Українська",
    "es": "Español",
    "pt": "Português (Brasil)",
    "de": "Deutsch",
    "fr": "Français",
    "it": "Italiano",
    "pl": "Polski",
    "tr": "Türkçe",
    "id": "Bahasa Indonesia",
    "zh": "简体中文",
    "ja": "日本語",
    "ko": "한국어",
}
DEFAULT = "en"

_lang = DEFAULT


def set_language(code):
    global _lang
    _lang = code if code in LANGUAGES else DEFAULT


def language():
    return _lang


def tr(text, **kw):
    if _lang != "ru":
        text = TRANSLATIONS.get(_lang, {}).get(text) or TRANSLATIONS.get("en", {}).get(text) or text
    return text.format(**kw) if kw else text


def system_language():
    """Язык интерфейса Windows, если он есть среди переводов, иначе None."""
    try:
        import ctypes
        import locale
        code = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
        code = code.split("_")[0]
        return code if code in LANGUAGES else None
    except Exception:
        return None
