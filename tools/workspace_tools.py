from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

from config import Settings
from tools.registry import Tool, ToolRegistry


class WorkspaceTools:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = settings.workspace_dir.resolve()
        self.trash = settings.trash_dir.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.trash.mkdir(parents=True, exist_ok=True)
        self._last_delete: dict[str, str] | None = None

    def _resolve(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError('Path escapes workspace sandbox')
        return p

    def list_files(self, path: str = '.') -> list[str]:
        p = self._resolve(path)
        if not p.exists():
            return []
        if p.is_file():
            return [str(p.relative_to(self.root))]
        return [str(x.relative_to(self.root)) for x in sorted(p.rglob('*')) if x.is_file()]

    def search_files(self, query: str, path: str = '.') -> list[dict[str, Any]]:
        p = self._resolve(path)
        results = []
        q = query.lower()
        for f in p.rglob('*'):
            if not f.is_file():
                continue
            try:
                text = f.read_text(encoding='utf-8', errors='ignore')
            except Exception:
                continue
            if q in f.name.lower() or q in text.lower():
                # find line snippet
                snippet = ''
                for i, line in enumerate(text.splitlines(), 1):
                    if q in line.lower():
                        snippet = f'{i}: {line.strip()[:160]}'
                        break
                results.append({'path': str(f.relative_to(self.root)), 'snippet': snippet})
        return results[:50]

    def read_file(self, path: str) -> dict[str, Any]:
        p = self._resolve(path)
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(path)
        text = p.read_text(encoding='utf-8', errors='replace')
        return {'path': str(p.relative_to(self.root)), 'content': text}

    def write_note(self, path: str, content: str, overwrite: bool = False) -> dict[str, Any]:
        p = self._resolve(path)
        if p.exists() and not overwrite:
            raise FileExistsError(f'File exists: {path}. Set overwrite=true to replace.')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding='utf-8')
        return {'path': str(p.relative_to(self.root)), 'bytes': len(content.encode('utf-8'))}

    def move_file(self, src: str, dest: str) -> dict[str, Any]:
        s = self._resolve(src)
        d = self._resolve(dest)
        if not s.exists():
            raise FileNotFoundError(src)
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(s), str(d))
        return {'src': str(s.relative_to(self.root)), 'dest': str(d.relative_to(self.root))}

    def delete_file(self, path: str) -> dict[str, Any]:
        p = self._resolve(path)
        if not p.exists():
            raise FileNotFoundError(path)
        ts = time.strftime('%Y%m%d_%H%M%S')
        dest = self.trash / f'{ts}__{p.name}'
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(dest))
        self._last_delete = {'original': str(p), 'trash': str(dest)}
        return {'deleted': str(p.relative_to(self.root)), 'trash_path': str(dest), 'soft_delete': True}

    def undo_last_delete(self) -> dict[str, Any]:
        if not self._last_delete:
            return {'restored': False, 'reason': 'nothing to undo'}
        original = Path(self._last_delete['original'])
        trash = Path(self._last_delete['trash'])
        if not trash.exists():
            self._last_delete = None
            return {'restored': False, 'reason': 'trash file missing'}
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(trash), str(original))
        self._last_delete = None
        return {'restored': True, 'path': str(original)}


def register_workspace_tools(registry: ToolRegistry, settings: Settings) -> WorkspaceTools:
    ws = WorkspaceTools(settings)

    registry.register(Tool(name='list_files', description='List files in the workspace sandbox.', parameters={'type':'object','properties':{'path':{'type':'string','default':'.'}},'additionalProperties':False}, handler=ws.list_files, tier=1))
    registry.register(Tool(name='search_files', description='Search files by name/content in workspace.', parameters={'type':'object','properties':{'query':{'type':'string'},'path':{'type':'string','default':'.'}},'required':['query'],'additionalProperties':False}, handler=ws.search_files, tier=1))
    registry.register(Tool(name='read_file', description='Read a file from the workspace sandbox.', parameters={'type':'object','properties':{'path':{'type':'string'}},'required':['path'],'additionalProperties':False}, handler=ws.read_file, tier=1))
    registry.register(Tool(name='write_note', description='Write/create a note or file in the workspace sandbox.', parameters={'type':'object','properties':{'path':{'type':'string'},'content':{'type':'string'},'overwrite':{'type':'boolean','default':False}},'required':['path','content'],'additionalProperties':False}, handler=ws.write_note, tier=2))
    registry.register(Tool(name='move_file', description='Move/rename a file within the workspace sandbox.', parameters={'type':'object','properties':{'src':{'type':'string'},'dest':{'type':'string'}},'required':['src','dest'],'additionalProperties':False}, handler=ws.move_file, tier=2))
    registry.register(Tool(name='delete_file', description='Soft-delete a workspace file to .ultron_trash (recoverable).', parameters={'type':'object','properties':{'path':{'type':'string'}},'required':['path'],'additionalProperties':False}, handler=ws.delete_file, tier=2))
    registry.register(Tool(name='undo_last_delete', description='Restore the last soft-deleted workspace file.', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=ws.undo_last_delete, tier=2))
    return ws
