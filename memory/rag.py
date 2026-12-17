from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _tokens(text: str) -> list[str]:
    return re.findall(r'[a-zA-Z0-9_]+', text.lower())


@dataclass
class Chunk:
    path: str
    text: str
    tokens: list[str]
    vec: dict[int, float]


class WorkspaceRAG:
    def __init__(self, workspace_dir: str | Path):
        self.workspace_dir = Path(workspace_dir)
        self.chunks: list[Chunk] = []
        self.df: dict[str, int] = {}
        self.avgdl = 1.0

    def _hash_vec(self, tokens: list[str], dims: int = 256) -> dict[int, float]:
        v: dict[int, float] = {}
        for t in tokens:
            i = hash(t) % dims
            v[i] = v.get(i, 0.0) + 1.0
        norm = math.sqrt(sum(x*x for x in v.values())) or 1.0
        for k in list(v.keys()):
            v[k] /= norm
        return v

    def _chunk_text(self, text: str, max_chars: int = 1200, overlap: int = 150) -> list[str]:
        text = text.strip()
        if not text:
            return []
        chunks = []
        i = 0
        while i < len(text):
            chunk = text[i:i+max_chars]
            chunks.append(chunk)
            if i + max_chars >= len(text):
                break
            i += max_chars - overlap
        return chunks

    def index(self, max_files: int = 500) -> dict[str, Any]:
        self.chunks = []
        self.df = {}
        files = [p for p in self.workspace_dir.rglob('*') if p.is_file() and p.stat().st_size <= 1_000_000][:max_files]
        for p in files:
            try:
                text = p.read_text(encoding='utf-8', errors='ignore')
            except Exception:
                continue
            for c in self._chunk_text(text):
                toks = _tokens(c)
                if not toks:
                    continue
                self.chunks.append(Chunk(path=str(p.relative_to(self.workspace_dir)), text=c, tokens=toks, vec=self._hash_vec(toks)))
        for ch in self.chunks:
            seen = set(ch.tokens)
            for t in seen:
                self.df[t] = self.df.get(t, 0) + 1
        self.avgdl = (sum(len(c.tokens) for c in self.chunks) / len(self.chunks)) if self.chunks else 1.0
        return {'indexed_chunks': len(self.chunks), 'files_considered': len(files)}

    def _bm25(self, query_tokens: list[str], chunk: Chunk) -> float:
        N = len(self.chunks) or 1
        score = 0.0
        tf_map: dict[str, int] = {}
        for t in chunk.tokens:
            tf_map[t] = tf_map.get(t, 0) + 1
        for q in query_tokens:
            tf = tf_map.get(q, 0)
            if tf == 0:
                continue
            df = self.df.get(q, 0) + 1
            idf = math.log(1 + (N - df + 0.5) / (df + 0.5))
            denom = tf + 1.2 * (0.25 + 0.75 * (len(chunk.tokens) / self.avgdl))
            score += idf * ((tf * 2.2) / denom)
        return score

    def _cosine(self, a: dict[int, float], b: dict[int, float]) -> float:
        # a and b normalized
        if len(a) > len(b):
            a, b = b, a
        return sum(v * b.get(k, 0.0) for k, v in a.items())

    def query(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        if not self.chunks:
            self.index()
        q_tokens = _tokens(query)
        if not q_tokens:
            return []
        q_vec = self._hash_vec(q_tokens)
        scored = []
        bm25s = []
        cosines = []
        for ch in self.chunks:
            b = self._bm25(q_tokens, ch)
            c = self._cosine(q_vec, ch.vec)
            bm25s.append(b); cosines.append(c)
            scored.append((b, c, ch))
        max_b = max(bm25s) or 1.0
        max_c = max(cosines) or 1.0
        ranked = []
        for b, c, ch in scored:
            hybrid = 0.65 * (b / max_b) + 0.35 * (c / max_c)
            # small filename boost
            if any(tok in ch.path.lower() for tok in q_tokens):
                hybrid += 0.05
            ranked.append((hybrid, b, c, ch))
        ranked.sort(key=lambda x: x[0], reverse=True)
        out = []
        for hybrid, b, c, ch in ranked[:top_k]:
            snippet = ch.text.strip().replace('\n', ' ')[:300]
            out.append({'path': ch.path, 'score': round(hybrid, 4), 'bm25': round(b, 4), 'cosine': round(c, 4), 'snippet': snippet})
        return out
