#!/usr/bin/env python3
"""The language of the ProxMenux documentation links written into guest Notes:
the language of ProxMenux when the website has it, English otherwise."""
from __future__ import annotations

import json
from pathlib import Path

CONFIG = Path("/usr/local/share/proxmenux/config.json")

# The languages of the ProxMenux website (web/i18n/routing.ts).
SITE_LOCALES = ("en", "es", "de", "fr", "it", "pt", "sk", "sv", "ru")


def docs_locale(config: Path = CONFIG) -> str:
    try:
        language = json.loads(Path(config).read_text(encoding="utf-8")).get("language")
    except (OSError, ValueError, AttributeError):
        language = None
    return language if language in SITE_LOCALES else "en"


if __name__ == "__main__":
    print(docs_locale())
