from __future__ import annotations

from config import Settings
from memory.rag import WorkspaceRAG
from tools.registry import Tool, ToolRegistry


def register_rag_tools(registry: ToolRegistry, settings: Settings) -> WorkspaceRAG:
    rag = WorkspaceRAG(settings.workspace_dir)

    def index_workspace() -> dict:
        return rag.index()

    def query_workspace(query: str, top_k: int = 5) -> dict:
        results = rag.query(query, top_k=top_k)
        return {'query': query, 'results': results, 'indexed_chunks': len(rag.chunks)}

    registry.register(Tool(name='index_workspace', description='Index workspace files for local RAG search.', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=index_workspace, tier=1))
    registry.register(Tool(name='query_workspace', description='Search workspace content using local hybrid RAG (BM25 + vector cosine).', parameters={'type':'object','properties':{'query':{'type':'string'},'top_k':{'type':'integer','default':5}},'required':['query'],'additionalProperties':False}, handler=query_workspace, tier=1))
    return rag
