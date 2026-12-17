"""Regenerate/check SDK wire data from the one canonical schema. No dependencies."""
import argparse
import json
from pathlib import Path

from . import SCHEMA, WIRE

ROOT = Path(__file__).resolve().parents[2]
DEFS = SCHEMA['$defs']
REQUEST_NAMES = {record['schema']: record['schema'] + 'Request' for record in WIRE['operations'].values()}


def type_name(reference):
    name = reference.rsplit('/', 1)[-1]
    return REQUEST_NAMES.get(name, name)


def python_type(value):
    if '$ref' in value:
        return type_name(value['$ref'])
    if 'enum' in value or 'const' in value:
        options = value.get('enum', [value.get('const')])
        return 'Literal[' + ', '.join(repr(v) for v in options) + ']'
    if value.get('type') == 'array':
        return 'list[' + python_type(value.get('items', {})) + ']'
    return {'integer': 'int', 'number': 'float', 'string': 'str', 'boolean': 'bool', 'object': 'dict'}.get(value.get('type'), 'object')


def types_python():
    out = ['# Generated from core/contracts/memory-v2.schema.json. Do not edit.\nfrom typing import Literal, TypedDict\n\n']
    order = ['Kind', 'Perspective', 'Scope', 'SourceRef', 'MemoryItem', 'SourceRecord', 'Selector', 'ForgetSelector']
    order += list(REQUEST_NAMES) + ['Versioned']
    for source in order:
        name, definition = REQUEST_NAMES.get(source, source), DEFS[source]
        if 'enum' in definition:
            out.append(name + ' = ' + python_type(definition) + '\n\n')
            continue
        props = definition.get('properties', {})
        if not props and 'oneOf' in definition:
            props = {k: v for branch in definition['oneOf'] for k, v in branch.get('properties', {}).items()}
        required = set(definition.get('required', []))
        optional = set(props) - required
        if required and optional:
            out.append('class _Required' + name + '(TypedDict):\n')
            out.extend('    ' + k + ': ' + python_type(v) + '\n' for k, v in props.items() if k in required)
            out.append('\nclass ' + name + '(_Required' + name + ', total=False):\n')
            out.extend('    ' + k + ': ' + python_type(v) + '\n' for k, v in props.items() if k in optional)
        else:
            out.append('class ' + name + '(TypedDict' + (', total=False' if not required else '') + '):\n')
            out.extend('    ' + k + ': ' + python_type(v) + '\n' for k, v in props.items())
            if not props:
                out.append('    pass\n')
        out.append('\n\n')
    # Keep the two published convenience contexts; their fields refer to the
    # generated types, never a second enum or endpoint list.
    out.append('class _ScopeContext(TypedDict):\n    scope: Scope\n\n'
               'class ReadContext(_ScopeContext, total=False):\n    subjectIds: list[str]\n    perspective: Perspective\n\n'
               'class _WriteContext(_ScopeContext):\n    expectedGeneration: int\n    idempotencyKey: str\n\n'
               'class WriteContext(_WriteContext, total=False):\n    perspective: Perspective\n')
    return ''.join(out)


def typescript_type(value):
    if value == {'not': {}}:
        return 'never'
    if 'oneOf' in value and not value.get('properties'):
        keys = {key for branch in value['oneOf'] for key in branch.get('properties', {})}
        branches = []
        for branch in value['oneOf']:
            if branch.get('type') == 'object' and branch.get('additionalProperties') is False:
                branch = {**branch, 'properties': {**branch.get('properties', {}),
                    **{key: {'not': {}} for key in sorted(keys - branch.get('properties', {}).keys())}}}
            branches.append(typescript_type(branch))
        return ' | '.join(branches)
    if '$ref' in value:
        return type_name(value['$ref'])
    if 'enum' in value or 'const' in value:
        return ' | '.join(json.dumps(v, ensure_ascii=False) for v in value.get('enum', [value.get('const')]))
    kind = value.get('type')
    if kind == 'array':
        return 'Array<' + typescript_type(value.get('items', {})) + '>'
    if kind == 'object':
        required = set(value.get('required', []))
        props = value.get('properties', {})
        if not props:
            return 'Record<string, ' + ('never' if value.get('additionalProperties') is False else 'unknown') + '>'
        base = '{ ' + '; '.join(k + ('' if k in required else '?') + ': ' + typescript_type(v) for k, v in props.items()) + ' }'
        if 'oneOf' in value and all('required' in branch for branch in value['oneOf']):
            branches = []
            for branch in value['oneOf']:
                names = branch['required']
                selected = [k + ': ' + typescript_type(props[k]) for k in names]
                rejected = branch.get('not', {}).get('required', [])
                selected += [k + '?: never' for k in rejected]
                branches.append('{ ' + '; '.join(selected) + ' }')
            base += ' & (' + ' | '.join(branches) + ')'
        return base
    return {'integer': 'number', 'number': 'number', 'string': 'string', 'boolean': 'boolean'}.get(kind, 'unknown')


def types_typescript():
    out = ['// Generated from the canonical schema. Do not edit.\n']
    for name in ['Scope', 'SourceRef', 'Kind', 'Perspective', 'MemoryItem', 'SourceRecord', 'Selector', 'ForgetSelector', *REQUEST_NAMES]:
        out.append('export type ' + REQUEST_NAMES.get(name, name) + ' = ' + typescript_type(DEFS[name]) + ';\n')
    out.append('export type Versioned<T = Record<string, unknown>> = ' + typescript_type(DEFS['Versioned']).replace('data: Record<string, unknown>', 'data: T') + ';\n')
    out.append('export type ReadContext = {scope: Scope; subjectIds?: string[]; perspective?: Perspective};\n'
               'export type WriteContext = {scope: Scope; perspective?: Perspective; expectedGeneration: number; idempotencyKey: string};\n'
               'export class MemoryError extends Error {status:number;code:string;response:Record<string,unknown>;}\n'
               'export class MemoryClient {\n  constructor(options:{baseUrl:string;tokenProvider:()=>string|Promise<string>;apiVersion?:' + json.dumps(WIRE['apiVersion']) + ';timeoutMs?:number;fetch?:typeof globalThis.fetch});\n')
    for record in WIRE['operations'].values():
        if not record['javascript']:
            continue
        argument = 'scope: Scope' if record.get('queryScope') else 'request: ' + REQUEST_NAMES[record['schema']]
        for method in [record['javascript'], *record.get('javascriptAliases', [])]:
            out.append('  ' + method + '(' + argument + '):Promise<Versioned>;\n')
    out.append('  ast: {\n')
    for record in WIRE['astMethods'].values():
        out.append('    ' + record['javascript'] + '(request:Record<string,unknown>):Promise<Versioned>;\n')
    out.append('    indexAsync(request:Record<string,unknown>):Promise<Versioned>;\n'
               '    listSnapshots(request:{scope:Scope;repoId:string;limit?:number}):Promise<Versioned>;\n'
               '    getSnapshot(request:{scope:Scope;repoId:string;snapshotId:string}):Promise<Versioned>;\n'
               '    getJob(request:{scope:Scope;repoId:string;jobId:string}):Promise<Versioned>;\n  };\n}\n')
    return ''.join(out)


def operations_python():
    out = ['# Generated transport operations; wire validation belongs to the service.\n'
           'import asyncio\nfrom urllib.parse import urlencode\nfrom .types import *\nfrom ._wire import PATHS\n\nclass MemoryOperations:\n']
    for path, record in WIRE['operations'].items():
        method = record['python']
        if not method:
            continue
        argument, request_type = ('scope', 'Scope') if record.get('queryScope') else ('request', REQUEST_NAMES[record['schema']])
        out.append('    def ' + method + '(self, ' + argument + ': ' + request_type + ') -> Versioned:\n')
        if record.get('queryScope'):
            out.append("        return self._call(PATHS['" + method + "'] + '?' + urlencode(scope), method='GET')\n")
        else:
            preview = ", preview='" + record['previewWhenField'] + "' in request" if record.get('previewWhenField') else ''
            out.append("        return self._call(PATHS['" + method + "'], request" + preview + ')\n')
        for alias in record.get('pythonAliases', []):
            out.append('    def ' + alias + '(self, request: ' + request_type + ') -> Versioned:\n        return self.' + method + '(request)\n')
    out.append('\nclass AsyncMemoryOperations:\n')
    for record in WIRE['operations'].values():
        method = record['python']
        if not method:
            continue
        argument, request_type = ('scope', 'Scope') if record.get('queryScope') else ('request', REQUEST_NAMES[record['schema']])
        out.append('    async def ' + method + '(self, ' + argument + ': ' + request_type + ') -> Versioned:\n'
                   '        return await asyncio.to_thread(self.sync.' + method + ', ' + argument + ')\n')
        for alias in record.get('pythonAliases', []):
            out.append('    async def ' + alias + '(self, request: ' + request_type + ') -> Versioned:\n        return await self.' + method + '(request)\n')
    return ''.join(out)


def operations_javascript():
    out = ["// Generated transport operations; credential injection stays in MemoryClient.\nimport {PATHS} from './wire.generated.mjs';\nexport class MemoryOperations {\n"]
    for record in WIRE['operations'].values():
        method = record['javascript']
        if not method:
            continue
        if record.get('queryScope'):
            out.append('  ' + method + "(scope) {return this.call(PATHS." + method + "+'?'+new URLSearchParams(scope),undefined,'GET');}\n")
        else:
            preview = ",'POST',request?." + record['previewWhenField'] + ' !== undefined' if record.get('previewWhenField') else ''
            out.append('  ' + method + '(request) {return this.call(PATHS.' + method + ',request' + preview + ');}\n')
        for alias in record.get('javascriptAliases', []):
            out.append('  ' + alias + '(request) {return this.' + method + '(request);}\n')
    out.append('}\n')
    return ''.join(out)


def outputs():
    encoded = json.dumps(WIRE, ensure_ascii=False, indent=2, sort_keys=True)
    public_schema = json.dumps(SCHEMA, ensure_ascii=False, indent=2) + '\n'
    python = ('# Generated by core.contracts.generate. Edit the canonical schema instead.\n'
              'import json\n\nWIRE = json.loads(' + repr(encoded) + ')\n'
              'API_VERSION = WIRE["apiVersion"]\nAST_PREVIEW = WIRE["astPreview"]\n'
              'OPERATIONS = WIRE["operations"]\n'
              'PATHS = {record["python"]: path for path, record in OPERATIONS.items() if record["python"]}\n'
              'AST_PATHS = {method: record["path"] for method, record in WIRE["astMethods"].items()}\nAST_READ_PATHS = WIRE["astReadPaths"]\n')
    javascript = ('// Generated by core.contracts.generate. Do not hand-edit.\n'
                  'export const WIRE = ' + encoded + ';\n'
                  'export const API_VERSION = WIRE.apiVersion;\nexport const AST_PREVIEW = WIRE.astPreview;\n'
                  'export const OPERATIONS = WIRE.operations;\nexport const AUTHORITY = WIRE.authority;\n'
                  'export const PATHS = Object.fromEntries(Object.entries(OPERATIONS).filter(([,v])=>v.javascript).map(([path,v])=>[v.javascript,path]));\n'
                  'export const AST_PATHS = Object.fromEntries(Object.values(WIRE.astMethods).map(v=>[v.javascript,v.path]));\nexport const AST_READ_PATHS = WIRE.astReadPaths;\n')
    return {'memory_sdk/_wire.py': python, 'sdk/js/wire.generated.mjs': javascript,
            'memory_sdk/v2.schema.json': public_schema, 'sdk/js/v2.schema.json': public_schema,
            'memory_sdk/types.py': types_python(), 'sdk/js/index.d.ts': types_typescript(),
            'memory_sdk/_operations.py': operations_python(), 'sdk/js/operations.generated.mjs': operations_javascript()}


def main(argv=None):
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    mismatches = []
    for name, data in outputs().items():
        path = ROOT / name
        if args.write:
            temporary = path.with_suffix(path.suffix + '.tmp')
            temporary.write_text(data, encoding='utf-8'); temporary.replace(path)
        elif not path.is_file() or path.read_text(encoding='utf-8') != data:
            mismatches.append(name)
    if mismatches:
        parser.exit(1, 'Generated contracts are stale: ' + ', '.join(mismatches) + '\n')
    print('Contracts generated.' if args.write else 'Generated contracts match the canonical source.')


if __name__ == '__main__':
    main()
