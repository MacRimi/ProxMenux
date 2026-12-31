"""Output helpers for the OCI host helpers written in Python: the look of the
ProxMenux utils.sh messages and the same translation cache (lang/<language>.json)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import threading

BASE_DIR = Path(os.environ.get("PMX_BASE_DIR", "/usr/local/share/proxmenux"))

MG = "\033[1;35m"
GN = "\033[1;92m"
RD = "\033[01;31m"
YW = "\033[33m"
YWB = "\033[1;33m"
BOLD = "\033[1m"
CL = "\033[m"
TAB = "    "
FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

_language: str | None = None
_cache: dict[str, str] | None = None
_spinner: tuple[threading.Thread, threading.Event] | None = None
_step: str | None = None


def _load_language() -> str:
    global _language
    if _language is None:
        try:
            value = json.loads((BASE_DIR / "config.json").read_text(encoding="utf-8")).get("language")
        except (OSError, ValueError, AttributeError):
            value = None
        _language = value if isinstance(value, str) and value else "en"
    return _language


# The languages of the ProxMenux website (web/i18n/routing.ts).
SITE_LOCALES = ("en", "es", "de", "fr", "it", "pt", "sk", "sv", "ru")


def docs_locale() -> str:
    """The language of the ProxMenux documentation links: the one of ProxMenux
    when the website has it, English otherwise."""
    language = _load_language()
    return language if language in SITE_LOCALES else "en"


def translate(text: str) -> str:
    global _cache
    if _load_language() == "en":
        return text
    if _cache is None:
        try:
            data = json.loads((BASE_DIR / "lang" / f"{_load_language()}.json").read_text(encoding="utf-8"))
            _cache = {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _cache = {}
    return _cache.get(text) or text


def _write(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def _spin(stop: threading.Event) -> None:
    index = 0
    _write("\033[?25l")
    while not stop.wait(0.1):
        _write(f"\r {MG}{FRAMES[index]}{CL}")
        index = (index + 1) % len(FRAMES)


def stop_spinner() -> None:
    global _spinner
    if _spinner is not None:
        thread, stop = _spinner
        stop.set()
        thread.join()
        _spinner = None
    _write("\033[?25h")


def live() -> bool:
    """Whether a line can be rewritten in place: a person is looking at it."""
    return sys.stdout.isatty() or os.environ.get("OCI_SPINNER") == "1"


def fit(text: str, end: str = "") -> str:
    """A line rewritten in place must not wrap: a long text is what is cut,
    never its end. The terminal may be resized meanwhile, and a program that
    writes to a log is told by its front end which terminal shows it."""
    columns = 0
    try:
        terminal = os.open(os.environ["OCI_TERMINAL"], os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            columns = os.get_terminal_size(terminal).columns
        finally:
            os.close(terminal)
    except (KeyError, OSError, ValueError):
        pass
    room = max((columns or shutil.get_terminal_size((80, 24)).columns) - 8, 30) - len(end)
    return (text if len(text) <= room else text[:room - 1] + "…") + end


def current_step() -> str | None:
    """The step msg_info announced that has not ended yet."""
    return _step


def msg_info(text: str) -> None:
    global _spinner, _step
    stop_spinner()
    _step = text
    _write(f"\r\033[K{TAB}{MG}-{text}{CL}")
    if live():
        stop = threading.Event()
        thread = threading.Thread(target=_spin, args=(stop,), daemon=True)
        _spinner = (thread, stop)
        thread.start()
    else:
        _write("\n")


def msg_step(text: str) -> None:
    """Rewrite the line of the current step, which keeps its spinner."""
    _write(f"\r\033[K{TAB}{MG}-{text}{CL}")


def msg_progress(text: str) -> None:
    stop_spinner()
    _write(f"\r\033[K{TAB}{MG}-{text}{CL}")


def msg_ok(text: str) -> None:
    global _step
    stop_spinner()
    _step = None
    _write(f"\r\033[K{TAB}{GN}✓ {CL}{GN}{text}{CL}\n")


def msg_warn(text: str) -> None:
    stop_spinner()
    _write(f"\r\033[K{TAB}{CL} {YWB}{text}{CL}\n")


def msg_error(text: str) -> None:
    global _step
    stop_spinner()
    _step = None
    _write(f"\r\033[K{TAB}{RD}[ERROR] {text}{CL}\n")


def msg_info2(text: str) -> None:
    stop_spinner()
    _write(f"\r\033[K{TAB}{BOLD}{YW}- {text}{CL}\n")


def log(path: str | os.PathLike | None, text: str) -> None:
    """Appends a line to a private log; output that the user does not need goes here."""
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(text.rstrip("\n") + "\n")
