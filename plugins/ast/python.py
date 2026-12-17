"""Bounded Python syntax and lexical binding analysis; never imports indexed code.

The adapter interface is intentionally independent of SQLite. A future tree-sitter
adapter can implement ``extract`` and declare its grammar/resolver versions.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import sys
import tokenize
from collections import defaultdict

GRAMMAR_VERSION = 'stdlib-ast-%d.%d' % sys.version_info[:2]
RESOLVER_VERSION = 'python-lexical-v1'


def hashed(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:32]


def module_name(path):
    parts = path[:-3].split('/')
    if parts[-1] == '__init__':
        parts.pop()
    return '.'.join(parts)


def expression(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = expression(node.value)
        return base + '.' + node.attr if base else None
    return None


def signature(node):
    args = node.args
    positional = args.posonlyargs + args.args
    required = len(positional) - len(args.defaults)
    out = []
    for index, arg in enumerate(positional):
        out.append({'name': arg.arg, 'kind': 'positional_only' if index < len(args.posonlyargs) else 'positional_or_keyword',
                    'required': index < required})
    if args.vararg:
        out.append({'name': args.vararg.arg, 'kind': 'var_positional', 'required': False})
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        out.append({'name': arg.arg, 'kind': 'keyword_only', 'required': default is None})
    if args.kwarg:
        out.append({'name': args.kwarg.arg, 'kind': 'var_keyword', 'required': False})
    return {'parameters': out}


class Positions:
    def __init__(self, text):
        self.text, self.lines = text, text.splitlines(keepends=True) or ['']
        self.bytes = text.encode('utf-8')
        self.offsets = [0]
        for line in self.lines:
            self.offsets.append(self.offsets[-1] + len(line.encode('utf-8')))

    def span(self, node=None, start=None, end=None, codepoints=False):
        if node is not None:
            start = (getattr(node, 'lineno', 1), getattr(node, 'col_offset', 0))
            end = (getattr(node, 'end_lineno', start[0]) or start[0], getattr(node, 'end_col_offset', start[1]) or start[1])
        def convert(pos):
            line, col = pos
            line = max(1, min(line, len(self.lines)))
            data = self.lines[line - 1].encode('utf-8')
            bytecol = len(self.lines[line - 1][:col].encode('utf-8')) if codepoints else min(col, len(data))
            chars = len(data[:bytecol].decode('utf-8'))
            return self.offsets[line - 1] + bytecol, line, chars + 1
        a, b = convert(start), convert(end)
        return {'encoding': 'utf8-bytes', 'startByte': a[0], 'endByte': b[0],
                'startLine': a[1], 'startColumn': a[2], 'endLine': b[1], 'endColumn': b[2]}


class PythonAdapter:
    grammar_version = GRAMMAR_VERSION
    resolver_version = RESOLVER_VERSION
    language = 'python'

    def extract(self, raw, path, *, max_nodes=100000):
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        text = raw.decode(encoding)
        tree = ast.parse(text, filename=path, type_comments=True)
        count = sum(1 for _ in ast.walk(tree))
        if count > max_nodes:
            raise ValueError('node_budget_exceeded')
        collector = _Collector(path, text)
        collector.visit(tree)
        collector.finish(tree)
        return {'encoding': encoding, 'text': text, 'symbols': collector.symbols,
                'scopes': collector.scopes, 'references': collector.references,
                'regions': collector.regions, 'module': collector.module,
                'nodeCount': count, 'grammarVersion': self.grammar_version,
                'resolverVersion': self.resolver_version}

    def describe_capabilities(self):
        return {'language': 'python', 'grammarVersion': self.grammar_version,
                'resolverVersion': self.resolver_version, 'parser': 'stdlib.ast+tokenize',
                'dynamicDispatch': 'unresolved', 'typeInference': False,
                'execution': False, 'treeSitter': 'optional-adapter'}


class _Collector(ast.NodeVisitor):
    def __init__(self, path, text):
        self.path, self.text, self.positions = path, text, Positions(text)
        self.module = module_name(path)
        self.symbols, self.scopes, self.references, self.regions = [], {}, [], []
        self.node_scopes, self.symbol_by_id, self.assignment_counts = {}, {}, defaultdict(int)
        self.export_names = None
        self.dynamic_exports = False
        self.conditional = 0
        self.current = self.make_scope(self.module or '<module>', 'module', None, None)
        self.root = self.current

    def identifier(self, qname, kind):
        return 'sym_' + hashed(self.path, qname, kind)

    def add_symbol(self, name, kind, node, *, scope=None, bind=True):
        scope = scope or getattr(self, 'current', None)
        qname = (self.scopes[scope]['qualifiedName'] + '.' + name) if scope in self.scopes else name
        sid = self.identifier(qname, kind)
        # Repeated definitions have distinct identities, and binding is ambiguous.
        if sid in self.symbol_by_id and kind in ('function', 'async_function', 'class'):
            sid = 'sym_' + hashed(self.path, qname, kind, getattr(node, 'lineno', 0))
        if sid not in self.symbol_by_id:
            span = self.positions.span(node) if node is not None else {'encoding': 'utf8-bytes', 'startByte': 0, 'endByte': len(self.positions.bytes), 'startLine': 1, 'startColumn': 1}
            symbol = {'symbolId': sid, 'name': name, 'qualifiedName': qname, 'kind': kind,
                      'lexicalScopeId': scope, 'path': self.path, 'range': span,
                      'conditional': bool(self.conditional), 'runtimeResolution': 'static'}
            self.symbols.append(symbol)
            self.symbol_by_id[sid] = symbol
        if bind and scope in self.scopes:
            bindings = self.scopes[scope]['bindings'].setdefault(name, [])
            if sid not in bindings:
                bindings.append(sid)
        return sid

    def make_scope(self, name, kind, node, parent):
        sid = self.add_symbol(name, kind, node, scope=parent, bind=parent is not None)
        qname = self.symbol_by_id[sid]['qualifiedName']
        self.scopes[sid] = {'scopeId': sid, 'qualifiedName': qname, 'kind': kind, 'parent': parent,
                            'bindings': {}, 'imports': {}, 'aliases': {}, 'globals': [], 'nonlocals': []}
        if node is not None:
            self.node_scopes[id(node)] = sid
        return sid

    def region(self, node, tag, owner=None):
        self.regions.append({'tag': tag, 'symbolId': owner or self.current, 'range': self.positions.span(node)})

    def visit_Module(self, node):
        self.node_scopes[id(node)] = self.root
        self._body(node.body)

    def _body(self, body):
        for index, node in enumerate(body):
            if index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                self.region(node, 'docstring')
            elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.region(node, 'implementation')
            self.visit(node)

    def _function(self, node, kind):
        parent = self.current
        sid = self.make_scope(node.name, kind, node, parent)
        symbol = self.symbol_by_id[sid]
        symbol['signature'] = signature(node)
        symbol['signatureDigest'] = hashed(ast.dump(node.args, include_attributes=False), ast.dump(node.returns) if node.returns else None)
        body = node.body
        symbol['implementationDigest'] = hashed([ast.dump(n, include_attributes=False) for n in body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str))])
        symbol['documentationDigest'] = hashed(ast.get_docstring(node, clean=False))
        if node.decorator_list:
            symbol['runtimeResolution'] = 'unknown'
        self.region(node, 'declaration', sid)
        for value in list(node.decorator_list) + list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]:
            self.region(value, 'definition_time_logic', sid)
            self.visit(value)
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs + ([node.args.vararg] if node.args.vararg else []) + ([node.args.kwarg] if node.args.kwarg else []):
            if arg.annotation:
                self.region(arg.annotation, 'annotation', sid)
                self.visit(arg.annotation)
        if node.returns:
            self.region(node.returns, 'annotation', sid)
            self.visit(node.returns)
        self.current = sid
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs + ([node.args.vararg] if node.args.vararg else []) + ([node.args.kwarg] if node.args.kwarg else []):
            self.add_symbol(arg.arg, 'parameter', arg)
        self._body(body)
        self.current = parent

    def visit_FunctionDef(self, node):
        self._function(node, 'function')

    def visit_AsyncFunctionDef(self, node):
        self._function(node, 'async_function')

    def visit_ClassDef(self, node):
        parent = self.current
        sid = self.make_scope(node.name, 'class', node, parent)
        self.region(node, 'declaration', sid)
        for value in list(node.bases) + list(node.decorator_list) + [k.value for k in node.keywords]:
            self.region(value, 'definition_time_logic', sid)
            self.visit(value)
        self.current = sid
        self._body(node.body)
        self.current = parent

    def visit_Lambda(self, node):
        parent = self.current
        sid = self.make_scope('<lambda:%d:%d>' % (node.lineno, node.col_offset), 'lambda', node, parent)
        for value in node.args.defaults + [v for v in node.args.kw_defaults if v is not None]:
            self.visit(value)
        self.current = sid
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs + ([node.args.vararg] if node.args.vararg else []) + ([node.args.kwarg] if node.args.kwarg else []):
            self.add_symbol(arg.arg, 'parameter', arg)
        self.visit(node.body)
        self.current = parent

    def _comprehension(self, node):
        parent = self.current
        sid = self.make_scope('<comprehension:%d:%d>' % (node.lineno, node.col_offset), 'comprehension', node, parent)
        self.visit(node.generators[0].iter)
        self.current = sid
        for index, gen in enumerate(node.generators):
            if index:
                self.visit(gen.iter)
            self.visit(gen.target)
            for cond in gen.ifs:
                self.visit(cond)
        for name in ('elt', 'key', 'value'):
            if hasattr(node, name):
                self.visit(getattr(node, name))
        self.current = parent

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.add_symbol(node.id, 'variable', node)
            self.assignment_counts[(self.current, node.id)] += 1

    def visit_Global(self, node):
        self.scopes[self.current]['globals'].extend(node.names)

    def visit_Nonlocal(self, node):
        self.scopes[self.current]['nonlocals'].extend(node.names)

    def visit_Import(self, node):
        self.region(node, 'declaration')
        for alias in node.names:
            name = alias.asname or alias.name.split('.')[0]
            self.add_symbol(name, 'import', node)
            self.scopes[self.current]['imports'][name] = {'module': alias.name if alias.asname else alias.name.split('.')[0], 'name': None, 'conditional': bool(self.conditional)}

    def visit_ImportFrom(self, node):
        self.region(node, 'declaration')
        module = node.module or ''
        if node.level:
            parent = self.module.split('.') if self.path.endswith('/__init__.py') or self.path == '__init__.py' else self.module.split('.')[:-1]
            parent = parent[:max(0, len(parent) - node.level + 1)]
            module = '.'.join(parent + ([module] if module else []))
        for alias in node.names:
            name = alias.asname or alias.name
            self.add_symbol(name, 'import', node)
            self.scopes[self.current]['imports'][name] = {'module': module, 'name': alias.name, 'conditional': bool(self.conditional) or alias.name == '*'}

    def visit_Assign(self, node):
        self.generic_visit(node)
        if self.current == self.root and any(isinstance(t, ast.Name) and t.id == '__all__' for t in node.targets):
            if isinstance(node.value, (ast.List, ast.Tuple)) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.value.elts):
                self.export_names = [e.value for e in node.value.elts]
            else:
                self.dynamic_exports = True
        target = expression(node.value)
        if target:
            for lhs in node.targets:
                if isinstance(lhs, ast.Name):
                    self.scopes[self.current]['aliases'][lhs.id] = target

    def visit_NamedExpr(self, node):
        self.visit(node.value)
        original = self.current
        while self.scopes[self.current]['kind'] == 'comprehension':
            self.current = self.scopes[self.current]['parent']
        self.visit(node.target)
        self.current = original

    def visit_AnnAssign(self, node):
        self.region(node.annotation, 'annotation')
        self.generic_visit(node)

    def visit_If(self, node):
        self.visit(node.test)
        self.conditional += 1
        for child in node.body + node.orelse:
            self.visit(child)
        self.conditional -= 1

    def visit_ExceptHandler(self, node):
        if node.name:
            self.add_symbol(node.name, 'variable', node)
        self.generic_visit(node)

    def visit_MatchAs(self, node):
        if node.name:
            self.add_symbol(node.name, 'variable', node)
        self.generic_visit(node)

    def visit_MatchStar(self, node):
        if node.name:
            self.add_symbol(node.name, 'variable', node)

    def finish(self, tree):
        for (scope, name), count in self.assignment_counts.items():
            if count > 1:
                self.scopes[scope]['aliases'].pop(name, None)
            if name in self.scopes[scope]['imports']:
                self.scopes[scope]['imports'][name]['conditional'] = True
        # Global/nonlocal assignment belongs to the lexical target, not this local scope.
        for scope in self.scopes.values():
            for name in scope['globals'] + scope['nonlocals']:
                scope['bindings'].pop(name, None)
        _References(self).visit(tree)
        exports = self.export_names if self.export_names is not None else [name for name in self.scopes[self.root]['bindings'] if not name.startswith('_')]
        for name in exports:
            self.references.append({'fromSymbolId': self.root, 'scopeId': self.root, 'relation': 'exports',
                                    'targetName': name, 'range': self.symbol_by_id[self.root]['range'],
                                    'executionPhase': 'module_load', 'conditionalExport': self.dynamic_exports})
        for token in tokenize.generate_tokens(io.StringIO(self.text).readline):
            if token.type == tokenize.COMMENT:
                self.regions.append({'tag': 'comment', 'symbolId': self.root,
                                     'range': self.positions.span(start=token.start, end=token.end, codepoints=True)})
        for symbol in self.symbols:
            if 'signatureDigest' not in symbol:
                symbol['signatureDigest'] = hashed(symbol['kind'], symbol['name'])
        self.node_scopes.clear()


class _References(ast.NodeVisitor):
    def __init__(self, collector):
        self.c = collector
        self.current = collector.root
        self.phase = 'runtime'

    def ref(self, node, relation, target=None, **extra):
        target = target if target is not None else expression(node)
        self.c.references.append({'fromSymbolId': self.current, 'scopeId': self.current,
                                 'relation': relation, 'targetName': target,
                                 'range': self.c.positions.span(node), 'executionPhase': self.phase, **extra})

    def visit_Name(self, node):
        self.ref(node, 'writes' if isinstance(node.ctx, (ast.Store, ast.Del)) else 'reads')

    def visit_Attribute(self, node):
        self.ref(node, 'writes' if isinstance(node.ctx, (ast.Store, ast.Del)) else 'reads')
        self.visit(node.value)

    def visit_Call(self, node):
        self.ref(node, 'calls', expression(node.func), arguments={
            'positional': sum(not isinstance(a, ast.Starred) for a in node.args),
            'keywords': [k.arg for k in node.keywords if k.arg is not None],
            'starArgs': any(isinstance(a, ast.Starred) for a in node.args),
            'starKeywords': any(k.arg is None for k in node.keywords)})
        self.generic_visit(node)

    def _definition(self, node):
        parent, oldphase = self.current, self.phase
        self.phase = 'definition_time'
        for value in getattr(node, 'decorator_list', []):
            self.ref(value, 'decorates')
            self.visit(value)
        if hasattr(node, 'args'):
            for value in node.args.defaults + [d for d in node.args.kw_defaults if d is not None]:
                self.visit(value)
            for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs + ([node.args.vararg] if node.args.vararg else []) + ([node.args.kwarg] if node.args.kwarg else []):
                if arg.annotation:
                    self.ref(arg.annotation, 'annotates')
                    self.visit(arg.annotation)
            if getattr(node, 'returns', None):
                self.ref(node.returns, 'annotates')
                self.visit(node.returns)
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                self.ref(base, 'inherits')
                self.visit(base)
            for keyword in node.keywords:
                self.visit(keyword.value)
        self.current = self.c.node_scopes[id(node)]
        self.phase = 'runtime'
        body = node.body if isinstance(node.body, list) else [node.body]
        for child in body:
            self.visit(child)
        self.current, self.phase = parent, oldphase

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = visit_Lambda = _definition

    def _comprehension(self, node):
        parent = self.current
        self.visit(node.generators[0].iter)
        self.current = self.c.node_scopes[id(node)]
        for index, gen in enumerate(node.generators):
            if index:
                self.visit(gen.iter)
            self.visit(gen.target)
            for cond in gen.ifs:
                self.visit(cond)
        for key in ('elt', 'key', 'value'):
            if hasattr(node, key):
                self.visit(getattr(node, key))
        self.current = parent

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension

    def visit_Import(self, node):
        for alias in node.names:
            self.ref(node, 'imports', alias.asname or alias.name.split('.')[0])

    def visit_ImportFrom(self, node):
        for alias in node.names:
            self.ref(node, 'imports', alias.asname or alias.name)

    def visit_Assign(self, node):
        self.generic_visit(node)
        if expression(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.ref(node, 'aliases', expression(node.value), aliasName=target.id)

    def visit_AugAssign(self, node):
        self.ref(node.target, 'reads')
        self.generic_visit(node)

    def visit_NamedExpr(self, node):
        self.visit(node.value)
        original = self.current
        target_scope = original
        while self.c.scopes[target_scope]['kind'] == 'comprehension':
            target_scope = self.c.scopes[target_scope]['parent']
        self.ref(node.target, 'writes')
        self.c.references[-1]['scopeId'] = target_scope


def resolve_files(files):
    """Resolve a complete frozen generation; never reuse stale import bindings."""
    symbols = {s['symbolId']: s for f in files.values() for s in f['symbols']}
    scopes = {sid: s for f in files.values() for sid, s in f['scopes'].items()}
    modules = defaultdict(list)
    for path, file in files.items():
        root = next(s['scopeId'] for s in file['scopes'].values() if s['parent'] is None)
        modules[file['module']].append(root)

    def lookup(scope_id, name, visited=None):
        visited = set() if visited is None else set(visited)
        key = (scope_id, name)
        if key in visited or len(visited) > 64:
            return [], 'cyclic_binding'
        visited.add(key)
        scope = scopes[scope_id]
        first, *attrs = name.split('.')
        selected = scope_id
        if first in scope['globals']:
            while scopes[selected]['parent']:
                selected = scopes[selected]['parent']
        elif first in scope['nonlocals']:
            selected = scope['parent']
            while selected and (scopes[selected]['kind'] == 'class' or first not in scopes[selected]['bindings']):
                selected = scopes[selected]['parent']
            if selected is None or scopes[selected]['kind'] == 'module':
                return [], 'nonlocal_unresolved'
        scope = scopes[selected]
        if first not in scope['bindings'] and first not in scope['imports']:
            parent = scope['parent']
            if scope['kind'] in ('function', 'async_function', 'lambda', 'comprehension'):
                while parent and scopes[parent]['kind'] == 'class':
                    parent = scopes[parent]['parent']
            return lookup(parent, name, visited) if parent else ([], 'external_or_unbound')
        if first in scope['aliases']:
            return lookup(selected, '.'.join([scope['aliases'][first]] + attrs), visited)
        if first in scope['imports']:
            imp = scope['imports'][first]
            if imp['conditional']:
                return [], 'conditional_or_star_import'
            target_module = imp['module']
            remaining = ([imp['name']] if imp['name'] else []) + attrs
            # ``import package.module`` binds package; the remaining attribute
            # path can consume registered submodules without importing Python.
            while remaining and target_module + '.' + remaining[0] in modules:
                target_module += '.' + remaining.pop(0)
            roots = modules.get(target_module, [])
            if len(roots) != 1:
                return [], 'external_module' if not roots else 'ambiguous_module'
            return lookup(roots[0], '.'.join(remaining), visited) if remaining else (roots, None)
        candidates = scope['bindings'][first]
        if any(symbols[s]['conditional'] for s in candidates):
            return candidates, 'conditional_binding'
        if attrs:
            # No instance/type inference: only proven module/class namespaces.
            if len(candidates) == 1 and symbols[candidates[0]]['kind'] == 'module':
                return lookup(candidates[0], '.'.join(attrs), visited)
            return [], 'dynamic_dispatch'
        return candidates, None if len(candidates) == 1 else 'ambiguous_binding'

    edges = []
    for path, file in files.items():
        for ref in file['references']:
            name = ref['targetName']
            candidates, reason = lookup(ref['scopeId'], name) if name else ([], 'dynamic_dispatch')
            resolved = len(candidates) == 1 and reason is None
            if ref.get('conditionalExport'):
                resolved, reason = False, 'dynamic_exports'
            target = symbols[candidates[0]] if len(candidates) == 1 else None
            if ref['relation'] == 'calls' and target and target['kind'] not in ('function', 'async_function', 'class', 'lambda'):
                resolved, reason = False, 'dynamic_dispatch'
            edge = {**ref, 'path': path, 'edgeId': 'edge_' + hashed(path, ref),
                    'toSymbolId': candidates[0] if resolved else None, 'targetCandidates': candidates,
                    'resolution': 'resolved' if resolved else 'ambiguous' if len(candidates) > 1 else 'unresolved',
                    'bindingResolution': 'exact' if resolved else 'unknown',
                    'runtimeResolution': target['runtimeResolution'] if resolved else 'unknown',
                    'analysisLevel': 'lexical_static', 'diagnostic': reason}
            edges.append(edge)
            if resolved and ref['relation'] == 'reads':
                owner = target['lexicalScopeId']
                if owner and owner != ref['scopeId'] and scopes.get(owner, {}).get('kind') in ('function', 'async_function', 'lambda'):
                    edges.append({**edge, 'relation': 'captures', 'edgeId': 'edge_' + hashed(edge['edgeId'], 'capture')})
        for symbol in file['symbols']:
            if symbol['lexicalScopeId'] and symbol['lexicalScopeId'] != symbol['symbolId']:
                edges.append({'edgeId': 'edge_' + hashed(symbol['symbolId'], 'contains'), 'relation': 'contains',
                              'fromSymbolId': symbol['lexicalScopeId'], 'toSymbolId': symbol['symbolId'],
                              'path': path, 'range': symbol['range'], 'resolution': 'resolved',
                              'bindingResolution': 'exact', 'runtimeResolution': 'static',
                              'analysisLevel': 'syntax', 'targetCandidates': [symbol['symbolId']]})
    return list(symbols.values()), edges


def signature_issues(arguments, proposed):
    parameters = proposed['parameters']
    positional = [p for p in parameters if p['kind'] in ('positional_only', 'positional_or_keyword')]
    keywords = set(arguments['keywords'])
    has_args = any(p['kind'] == 'var_positional' for p in parameters)
    has_kwargs = any(p['kind'] == 'var_keyword' for p in parameters)
    reasons = []
    if arguments['positional'] > len(positional) and not has_args:
        reasons.append('too_many_positional_arguments')
    accepted = {p['name'] for p in parameters if p['kind'] in ('positional_or_keyword', 'keyword_only')}
    if keywords - accepted and not has_kwargs:
        reasons.append('unknown_keyword')
    for i, p in enumerate(positional):
        supplied_position = i < arguments['positional']
        supplied_keyword = p['kind'] != 'positional_only' and p['name'] in keywords
        if supplied_position and supplied_keyword:
            reasons.append('multiple_values_for_argument')
        if p['required'] and not supplied_position and not supplied_keyword and not arguments['starArgs'] and not (arguments['starKeywords'] and p['kind'] != 'positional_only'):
            reasons.append('missing_required_argument:' + p['name'])
    for p in parameters:
        if p['kind'] == 'keyword_only' and p['required'] and p['name'] not in keywords and not arguments['starKeywords']:
            reasons.append('missing_required_keyword:' + p['name'])
    return reasons
