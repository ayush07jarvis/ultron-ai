from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm(s: str) -> str:
    return (s or "").strip().lower()


class ContactStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS contacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    aliases TEXT DEFAULT '',
                    phone_e164 TEXT DEFAULT '',
                    email TEXT DEFAULT '',
                    instagram_handle TEXT DEFAULT '',
                    whatsapp_id TEXT DEFAULT '',
                    is_vip INTEGER DEFAULT 0,
                    notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def _row(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["is_vip"] = bool(d.get("is_vip"))
        return d

    def add_contact(self, name: str, aliases: str = "", phone_e164: str = "", email: str = "",
                    instagram_handle: str = "", whatsapp_id: str = "", is_vip: bool = False, notes: str = "") -> dict[str, Any]:
        name = (name or "").strip()
        if not name:
            raise ValueError("name is required")
        now = _now()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO contacts(name, aliases, phone_e164, email, instagram_handle, whatsapp_id, is_vip, notes, created_at, updated_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (name, aliases.strip(), phone_e164.strip(), email.strip().lower(), instagram_handle.strip().lstrip("@"),
                 whatsapp_id.strip(), 1 if is_vip else 0, notes.strip(), now, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM contacts WHERE id=?", (cur.lastrowid,)).fetchone()
        return self._row(row)  # type: ignore

    def update_contact(self, contact_id: int, **fields: Any) -> dict[str, Any]:
        allowed = {"name", "aliases", "phone_e164", "email", "instagram_handle", "whatsapp_id", "is_vip", "notes"}
        sets = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "is_vip":
                vals.append(1 if bool(v) else 0)
            elif k == "email":
                vals.append(str(v or "").strip().lower())
            elif k == "instagram_handle":
                vals.append(str(v or "").strip().lstrip("@"))
            else:
                vals.append(str(v or "").strip())
            sets.append(f"{k}=?")
        if not sets:
            existing = self.get_contact(int(contact_id))
            if not existing:
                raise ValueError("contact not found")
            return existing
        vals.append(_now())
        vals.append(int(contact_id))
        with self._lock:
            cur = self._conn.execute(f"UPDATE contacts SET {', '.join(sets)}, updated_at=? WHERE id=?", vals)
            self._conn.commit()
            if cur.rowcount == 0:
                raise ValueError("contact not found")
            row = self._conn.execute("SELECT * FROM contacts WHERE id=?", (int(contact_id),)).fetchone()
        return self._row(row)  # type: ignore

    def get_contact(self, contact_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM contacts WHERE id=?", (int(contact_id),)).fetchone()
        return self._row(row)

    def delete_contact(self, contact_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM contacts WHERE id=?", (int(contact_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def list_contacts(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM contacts ORDER BY is_vip DESC, name ASC LIMIT ?", (int(limit),)).fetchall()
        return [self._row(r) for r in rows if r]  # type: ignore

    def find_contact(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        q = _norm(query)
        if not q:
            return []
        # fetch small set and score in python for fuzzy/alias matching
        with self._lock:
            rows = self._conn.execute("SELECT * FROM contacts").fetchall()
        scored: list[tuple[int, dict[str, Any]]] = []
        for r in rows:
            d = self._row(r)
            if not d:
                continue
            hay = " | ".join([
                _norm(d.get("name", "")),
                _norm(d.get("aliases", "")),
                _norm(d.get("email", "")),
                _norm(d.get("instagram_handle", "")),
                _norm(d.get("phone_e164", "")),
                _norm(d.get("whatsapp_id", "")),
            ])
            score = 0
            name = _norm(d.get("name", ""))
            aliases = [_norm(a) for a in str(d.get("aliases", "")).split(",") if _norm(a)]
            if q == name or q in aliases:
                score = 100
            elif name.startswith(q) or any(a.startswith(q) for a in aliases):
                score = 80
            elif q in name or any(q in a for a in aliases):
                score = 60
            elif q in hay:
                score = 40
            # simple token overlap
            if score == 0:
                qtok = set(q.replace("@", " ").replace(".", " ").split())
                htok = set(hay.replace("|", " ").replace("@", " ").replace(".", " ").split())
                overlap = len(qtok & htok)
                if overlap:
                    score = 20 + overlap * 5
            if score > 0:
                scored.append((score, d))
        scored.sort(key=lambda x: (-x[0], _norm(x[1].get("name", ""))))
        return [d for _, d in scored[: max(1, int(limit))]]

    def resolve_recipient(self, name_or_handle: str, channel: str = "") -> dict[str, Any] | None:
        """Resolve a human name/handle to a contact and return the best address for channel."""
        q = (name_or_handle or "").strip()
        if not q:
            return None
        channel = _norm(channel)
        # direct email/phone/handle match
        with self._lock:
            rows = self._conn.execute("SELECT * FROM contacts").fetchall()
        qn = _norm(q.lstrip("@"))
        for r in rows:
            d = self._row(r)
            if not d:
                continue
            if channel == "email" and _norm(d.get("email")) == _norm(q):
                return {"contact": d, "channel": "email", "address": d.get("email", ""), "match": "direct"}
            if channel in ("phone", "call", "whatsapp") and _norm(d.get("phone_e164")) == _norm(q):
                return {"contact": d, "channel": channel, "address": d.get("phone_e164", ""), "match": "direct"}
            if channel in ("instagram", "ig", "dm") and _norm(d.get("instagram_handle")) == qn:
                return {"contact": d, "channel": "instagram", "address": d.get("instagram_handle", ""), "match": "direct"}

        # Raw address pass-through before fuzzy name matching (avoids false fuzzy matches on emails/handles).
        if channel in ("email", "") and "@" in q and "." in q:
            return {"contact": None, "channel": channel or "email", "address": q.strip(), "match": "raw"}
        if channel in ("phone", "call", "whatsapp") and q.startswith("+") and len(q) >= 8:
            return {"contact": None, "channel": channel or "phone", "address": q.strip(), "match": "raw"}
        if channel in ("instagram", "ig", "dm") and q.startswith("@") and len(q) > 1:
            return {"contact": None, "channel": "instagram", "address": q.lstrip("@").strip(), "match": "raw"}

        matches = self.find_contact(q, limit=1)
        if not matches:
            # if raw email given, allow pass-through
            if "@" in q and "." in q:
                return {"contact": None, "channel": channel or "email", "address": q.strip(), "match": "raw"}
            return None
        c = matches[0]
        addr = ""
        if channel in ("email",):
            addr = c.get("email", "")
        elif channel in ("phone", "call", "voice"):
            addr = c.get("phone_e164", "")
        elif channel in ("whatsapp",):
            addr = c.get("whatsapp_id", "") or c.get("phone_e164", "")
        elif channel in ("instagram", "ig", "dm"):
            addr = c.get("instagram_handle", "")
        elif channel in ("telegram",):
            addr = c.get("name", "")
        else:
            # auto pick first available
            for k, ch in (("email","email"),("phone_e164","phone"),("whatsapp_id","whatsapp"),("instagram_handle","instagram")):
                if c.get(k):
                    addr = c.get(k, ""); channel = ch; break
        return {"contact": c, "channel": channel or "auto", "address": addr, "match": "contact"}

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def seed_demo_contacts(store: ContactStore) -> int:
    """Seed realistic mock contacts for --demo mode when the contact store is empty."""
    if store.list_contacts(limit=1):
        return 0
    samples = [
        {
            "name": "Alex Rivera",
            "aliases": "alex, squad lead",
            "email": "alex.demo@example.com",
            "phone_e164": "+15550101001",
            "is_vip": True,
            "notes": "Demo VIP contact",
        },
        {
            "name": "Samira Chen",
            "aliases": "sam, design",
            "email": "samira.demo@example.com",
            "phone_e164": "+15550101002",
            "is_vip": False,
            "notes": "Demo coworker",
        },
    ]
    count = 0
    for c in samples:
        store.add_contact(**c)
        count += 1
    return count
