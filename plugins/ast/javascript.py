"""Non-executing JS/TS extraction with optional tree-sitter syntax validation.

The stdlib tokenizer masks literals/comments and tracks balanced delimiters.
It is intentionally partial: types, dynamic dispatch and lexical resolution are
not guessed. Even when a grammar is installed, resolver coverage stays partial.
"""
import bisect
import importlib
import re
from pathlib import PurePosixPath

from .python import PythonAdapter, Positions, hashed, resolve_files as resolve_python

EXTENSIONS = ('.py', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx')
TOKEN = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|'
                   r'`(?:\\.|[^`\\])*`|[A-Za-z_$][\w$]*|=>|[^\s]', re.UNICODE)


class JavaScriptAdapter:
    resolver_version = 'javascript-conservative-v1'
    language = 'javascript-typescript'

    def __init__(self, *, tree_sitter=True):
        self.parsers = {}
        if tree_sitter:
            try:
                ts = importlib.import_module('tree_sitter')
                for module, languages in [('tree_sitter_javascript', [('language', 'js')]),
                    ('tree_sitter_typescript', [('language_typescript', 'ts'), ('language_tsx', 'tsx')])]:
                    try:
                        grammar = importlib.import_module(module)
                        for method, key in languages:
                            self.parsers[key] = ts.Parser(ts.Language(getattr(grammar, method)()))
                    except (ImportError, AttributeError, TypeError, ValueError):
                        continue
            except ImportError:
                pass
        # Explicit parser capability participates in the cache identity.
        self.grammar_version = 'js-tokenizer-v1+' + '-'.join(sorted(self.parsers))

    def extract(self, raw, path, *, max_nodes=100000):
        source = raw.decode('utf-8-sig')
        key = 'tsx' if path.endswith('.tsx') else 'ts' if path.endswith('.ts') else 'js'
        parser = self.parsers.get(key)
        if parser is not None:
            tree = parser.parse(source.encode('utf-8'))
            if tree.root_node.has_error:
                raise ValueError('syntax_error')
        tokens, comments = [], []
        for match in TOKEN.finditer(source):
            value = match.group()
            if value.startswith(('//', '/*')):
                comments.append(match)
            elif value[0] in ('"', "'", '`'):
                tokens.append(('<literal>', match.start(), match.end()))
            else:
                tokens.append((value, match.start(), match.end()))
            if len(tokens) + len(comments) > max_nodes:
                raise ValueError('node_budget_exceeded')
        positions = Positions(source)
        line_offsets = [0] + [m.end() for m in re.finditer('\n', source)]
        def span(a, b):
            def pos(offset):
                line = bisect.bisect_right(line_offsets, offset)
                return line, offset - line_offsets[line - 1]
            return positions.span(start=pos(a), end=pos(b), codepoints=True)
        root = 'sym_' + hashed(path, 'module')
        module = str(PurePosixPath(path).with_suffix(''))
        symbols = [{'symbolId': root, 'name': module, 'qualifiedName': module, 'kind': 'module',
            'lexicalScopeId': None, 'path': path, 'range': span(0, len(source)), 'conditional': False,
            'runtimeResolution': 'unknown', 'analysisLevel': 'partial_syntax'}]
        scopes = {root: {'scopeId': root, 'parent': None}}
        references, regions, declarations = [], [], set()
        pairs, stack = {}, []
        for i, (token, a, b) in enumerate(tokens):
            if token in ('(', '{', '['):
                stack.append((token, i))
            elif token in (')', '}', ']'):
                if stack and stack[-1][0] == {')': '(', '}': '{', ']': '['}[token]:
                    pairs[stack.pop()[1]] = i
        for i, (token, start, end) in enumerate(tokens[:-1]):
            if token not in ('function', 'class', 'interface', 'type', 'const', 'let', 'var', 'enum'):
                continue
            j = i + 1 + int(tokens[i + 1][0] == '*')
            if j >= len(tokens) or not re.fullmatch(r'[A-Za-z_$][\w$]*', tokens[j][0]):
                continue
            name = tokens[j][0]
            kind = {'function': 'function', 'class': 'class', 'interface': 'interface', 'type': 'type', 'enum': 'enum'}.get(token, 'variable')
            stop = next((k for k in range(j + 1, min(len(tokens), j + 256)) if tokens[k][0] in ('{', ';')), j)
            if kind == 'variable' and any(t[0] == '=>' for t in tokens[j:stop + 1]):
                kind = 'function'
            finish = tokens[pairs.get(stop, stop)][2]
            sid = 'sym_' + hashed(path, name, kind, start)
            symbols.append({'symbolId': sid, 'name': name, 'qualifiedName': module + '.' + name, 'kind': kind,
                'lexicalScopeId': root, 'path': path, 'range': span(start, max(end, finish)),
                'conditional': True, 'runtimeResolution': 'unknown', 'analysisLevel': 'partial_syntax',
                'implementationDigest': hashed(source[start:finish]), 'signatureDigest': hashed(source[start:tokens[stop][1]])})
            declarations.add(j)
            regions.append({'tag': 'declaration', 'symbolId': sid, 'range': span(start, max(end, finish))})
        for i, (token, start, end) in enumerate(tokens[:-1]):
            if i in declarations or not re.fullmatch(r'[A-Za-z_$][\w$]*', token):
                continue
            if tokens[i + 1][0] == '(' and token not in {'if', 'while', 'for', 'switch', 'catch', 'function', 'with'}:
                references.append({'fromSymbolId': root, 'targetName': token, 'relation': 'calls',
                    'range': span(start, end), 'scopeId': root})
        regions.extend({'tag': 'comment', 'symbolId': root, 'range': span(m.start(), m.end())} for m in comments)
        return {'encoding': 'utf-8-sig', 'text': source, 'symbols': symbols, 'scopes': scopes,
            'references': references, 'regions': regions, 'module': module, 'nodeCount': len(tokens),
            'grammarVersion': self.grammar_version, 'resolverVersion': self.resolver_version,
            'partial': True, 'language': key, 'parser': 'tree-sitter+stdlib-extractor' if parser else 'stdlib-tokenizer',
            'diagnostics': ['partial_js_ts_semantics'] + (['unbalanced_delimiters'] if stack else [])}

    def describe_capabilities(self):
        return {'language': self.language, 'parser': 'optional-tree-sitter/stdlib-tokenizer',
            'treeSitterLanguages': sorted(self.parsers), 'status': 'partial', 'typeInference': False, 'execution': False}


class MultiLanguageAdapter:
    def __init__(self):
        self.python, self.javascript = PythonAdapter(), JavaScriptAdapter()
        self.grammar_version = self.python.grammar_version + '/' + self.javascript.grammar_version
        self.resolver_version = self.python.resolver_version + '/' + self.javascript.resolver_version

    def extract(self, raw, path, **kwargs):
        return (self.python if path.endswith('.py') else self.javascript).extract(raw, path, **kwargs)

    def describe_capabilities(self):
        return {**self.python.describe_capabilities(), 'languages': ['python', 'javascript', 'typescript'],
                'javascript': self.javascript.describe_capabilities()}


def resolve_files(files):
    python = {p: f for p, f in files.items() if p.endswith('.py')}
    symbols, edges = resolve_python(python)
    for path, file in files.items():
        if path.endswith('.py'):
            continue
        symbols.extend(file['symbols'])
        for ref in file['references']:
            edges.append({**ref, 'edgeId': 'edge_' + hashed(path, ref), 'path': path, 'toSymbolId': None,
                'targetCandidates': [], 'resolution': 'unresolved', 'bindingResolution': 'unknown',
                'runtimeResolution': 'unknown', 'analysisLevel': 'partial_syntax', 'diagnostic': 'partial_js_ts_semantics'})
        for symbol in file['symbols']:
            if symbol['lexicalScopeId']:
                edges.append({'edgeId': 'edge_' + hashed(symbol['symbolId'], 'contains'), 'relation': 'contains',
                    'fromSymbolId': symbol['lexicalScopeId'], 'toSymbolId': symbol['symbolId'], 'path': path,
                    'range': symbol['range'], 'resolution': 'resolved', 'bindingResolution': 'exact',
                    'runtimeResolution': 'unknown', 'analysisLevel': 'partial_syntax', 'targetCandidates': [symbol['symbolId']]})
    return symbols, edges
