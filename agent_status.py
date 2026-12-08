"""Agent identities shared by every status provider.

Providers may call the same agent by different stable identifiers.  Keep that
product mapping out of protocol and transport adapters.
"""

from __future__ import annotations


AGENT_CODES = {"claude-code": "C", "codex": "X", "antigravity": "A"}
AGENT_ALIASES = {
    "claude": "claude-code",
    "claude-code": "claude-code",
    "codex": "codex",
    "antigravity": "antigravity",
}


def canonical_agent(app: str | None) -> str:
    """Return AgentDeck's canonical agent id, or "" for an unrelated app."""
    return AGENT_ALIASES.get(str(app or "").strip().lower(), "")
