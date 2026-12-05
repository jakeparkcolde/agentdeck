"""Registry of terminal providers that expose retained OSC 7501 records.

The dashboard consumes normalized session dictionaries and does not know which
terminal supplied them.  A provider owns transport, navigation and visibility;
protocol meaning stays in :mod:`osc7501`.
"""

from __future__ import annotations

import rex_agents


PROVIDERS = {"rex": rex_agents}


def scan() -> list[dict]:
    out: list[dict] = []
    for name, provider in PROVIDERS.items():
        try:
            items = provider.scan()
        except Exception:
            continue  # one optional terminal provider must never stop the dashboard
        for item in items:
            if not isinstance(item, dict):
                continue
            item["status_provider"] = name
            out.append(item)
    return out


def focus(record: dict) -> bool:
    provider = PROVIDERS.get(str(record.get("status_provider") or ""))
    try:
        return bool(provider and provider.focus(record))
    except Exception:
        return False


def seen(record: dict) -> bool:
    provider = PROVIDERS.get(str(record.get("status_provider") or ""))
    try:
        return bool(provider and provider.seen(record))
    except Exception:
        return False
