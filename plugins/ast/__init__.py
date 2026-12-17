"""Multi-language structure plugin, loaded only when a trusted scope enables AST."""
from .store import ASTPlugin, PREVIEW
from .python import PythonAdapter
from .javascript import JavaScriptAdapter, MultiLanguageAdapter

__all__ = ['ASTPlugin', 'PythonAdapter', 'JavaScriptAdapter', 'MultiLanguageAdapter', 'PREVIEW']
