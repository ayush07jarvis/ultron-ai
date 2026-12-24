"""Fuzzy & phonetic command normalizer for STT / voice mishearings (Milestone 17).

Repairs common Whisper / speech-to-text errors (e.g. "this cord" -> "discord",
"defend" -> "deafen", "this connect" -> "disconnect") and applies conservative
fuzzy matching against ULTRON's command vocabulary so voice commands still hit
the right tool even when words are slightly misheard.
"""
from __future__ import annotations

import difflib
import re

# Multi-word phonetic phrases -> normalized word
PHRASE_CORRECTIONS: tuple[tuple[str, str], ...] = (
    (r"\b(?:this|dis|disk|the)\s+cord\b", "discord"),
    (r"\b(?:this|dis)\s+card\b", "discord"),
    (r"\b(?:this|dis)\s+connect(?:ed|ing)?\b", "disconnect"),
    (r"\bdeaf\s+(?:in|on|en)\b", "deafen"),
    (r"\bdeath\s+(?:in|en)\b", "deafen"),
    (r"\bun\s+deafen\b", "undeafen"),
    (r"\bun\s+mute\b", "unmute"),
    (r"\bon\s+mute\b", "unmute"),
    (r"\band\s+mute\b", "unmute"),
    (r"\bvoice\s+channel\b", "vc"),
    (r"\bvoice\s+chat\b", "vc"),
    (r"\bv\s+c\b", "vc"),
    (r"\bvee\s+cee\b", "vc"),
    (r"\bwe\s+see\b", "vc"),
    (r"\bscreen\s+share\b", "screenshare"),
    (r"\bshare\s+(?:my\s+)?screen\b", "screenshare"),
    (r"\bset\s+(?:a\s+)?time\s+of\b", "set a timer for"),
    (r"\bspot\s+(?:if\s+i|a\s+fly)\b", "spotify"),
    (r"\bvalor\s+ant\b", "valorant"),
    (r"\bv\s*s\s*code\b", "vscode"),
)

# Direct single-token phonetic aliases (only obvious STT errors)
TOKEN_ALIASES: dict[str, str] = {
    "discard": "discord",
    "discored": "discord",
    "dischord": "discord",
    "defend": "deafen",
    "defen": "deafen",
    "deafened": "deafen",
    "newt": "mute",
    "mew": "mute",
    "beaut": "mute",
    "mut": "mute",
    "valerian": "valorant",
    "valerant": "valorant",
    "download": "downloads",
}

# Domain vocabulary for conservative fuzzy correction (len >= 5 tokens only)
DOMAIN_VOCAB: tuple[str, ...] = (
    "discord",
    "disconnect",
    "deafen",
    "undeafen",
    "unmute",
    "screenshare",
    "channel",
    "server",
    "general",
    "friends",
    "settings",
    "messages",
    "valorant",
    "spotify",
    "downloads",
    "documents",
    "desktop",
    "pictures",
    "calculator",
    "notepad",
    "chrome",
    "terminal",
    "whatsapp",
    "youtube",
    "volume",
    "brightness",
    "reminder",
    "reminders",
    "timer",
    "timers",
    "privacy",
    "standby",
    "briefing",
    "camera",
    "answer",
    "decline",
)

# Never rewrite common English function words even if close
STOPWORDS: set[str] = {
    "the", "and", "for", "with", "from", "that", "this", "what", "when", "where",
    "which", "their", "there", "these", "those", "about", "after", "before",
    "would", "could", "should", "please", "thank", "thanks", "hello", "friend",
    "people", "person", "today", "night", "morning", "minute", "minutes",
    "second", "seconds", "hours", "right", "check", "start", "leave", "enter",
    "click", "close", "open", "join", "call", "voice", "music", "track",
    "remind", "recall", "forget", "remember", "cancel", "delete", "search",
    "record", "ignore", "switch", "playing", "create", "update", "status",
}


def normalize_command_text(text: str) -> str:
    """Apply phonetic phrase fixes and conservative fuzzy word guessing."""
    raw = (text or "").strip()
    if not raw:
        return ""
    s = raw
    for pattern, repl in PHRASE_CORRECTIONS:
        s = re.sub(pattern, repl, s, flags=re.IGNORECASE)

    # Normalize obvious app nouns first so context-dependent rules see "discord"
    s = re.sub(r"\b(?:discard|discored|dischord)\b", "discord", s, flags=re.IGNORECASE)

    # Only map "what's up" / "what app" -> "whatsapp" when paired with action verbs
    if re.search(r"\b(open|launch|start|send|message|check|read)\b", s, flags=re.IGNORECASE):
        s = re.sub(r"\b(?:what'?s\s+up|what\s+app|whats\s+app)\b", "whatsapp", s, flags=re.IGNORECASE)

    tokens = s.split()
    out: list[str] = []
    for tok in tokens:
        m = re.match(r"^([^A-Za-z0-9]*)([A-Za-z0-9']+)([^A-Za-z0-9]*)$", tok)
        if not m:
            out.append(tok)
            continue
        lead, core, trail = m.group(1), m.group(2), m.group(3)
        low = core.lower()
        if low in TOKEN_ALIASES:
            # Preserve "defend" only if not in a discord/vc context
            if low == "defend" and not re.search(r"\b(discord|vc|call|voice|mic)\b", s, flags=re.IGNORECASE):
                out.append(tok)
            elif low == "download" and not re.search(r"\b(open|folder|my)\b", s, flags=re.IGNORECASE):
                out.append(tok)
            else:
                out.append(f"{lead}{TOKEN_ALIASES[low]}{trail}")
            continue
        if len(low) >= 5 and low not in STOPWORDS and low not in DOMAIN_VOCAB and not low.isdigit():
            matches = difflib.get_close_matches(low, DOMAIN_VOCAB, n=1, cutoff=0.80)
            if matches:
                out.append(f"{lead}{matches[0]}{trail}")
                continue
        out.append(tok)
    return " ".join(out)
