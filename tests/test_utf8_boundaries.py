"""Exercise strict UTF-8 boundaries while the interpreter's UTF-8 mode is OFF."""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from core.utf8_io import run_utf8, utf8_environment

ROOT = Path(__file__).resolve().parents[1]


def implicit_encodings(source):
    violations = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        keywords = {k.arg for k in node.keywords}
        if isinstance(func, ast.Attribute) and func.attr in ('read_text', 'write_text'):
            positional = 1 if func.attr == 'read_text' else 2
            if 'encoding' not in keywords and len(node.args) < positional:
                violations.append((node.lineno, func.attr))
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == 'subprocess':
            text = any(k.arg in ('text', 'universal_newlines') and isinstance(k.value, ast.Constant) and
                       k.value.value is True for k in node.keywords)
            if text and 'encoding' not in keywords:
                violations.append((node.lineno, 'subprocess text codec'))
    return violations


class Utf8BoundaryTests(unittest.TestCase):
    def environment(self):
        return {**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'ascii'}

    def test_pipe_helper_does_not_enable_utf8_mode_but_transmits_unicode(self):
        code = "import sys,json; print(json.dumps({'mode':sys.flags.utf8_mode,'text':'桌面 / 中文 🧪'},ensure_ascii=False))"
        result = run_utf8([sys.executable, '-X', 'utf8=0', '-c', code], capture_output=True,
                          env=self.environment(), check=True)
        self.assertEqual(json.loads(result.stdout), {'mode': 0, 'text': '桌面 / 中文 🧪'})
        original = {'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'ascii'}
        self.assertEqual(utf8_environment(original)['PYTHONUTF8'], '0')
        self.assertEqual(original['PYTHONIOENCODING'], 'ascii')

    def test_process_stdio_boundary_overrides_ascii_without_changing_mode(self):
        code = ("import sys,json;from core.utf8_io import configure_utf8_io;configure_utf8_io();"
                "print(json.dumps({'mode':sys.flags.utf8_mode,'text':'中文路径 🧪'},ensure_ascii=False))")
        result = subprocess.run([sys.executable, '-X', 'utf8=0', '-c', code], capture_output=True,
                                env=self.environment(), check=True, cwd=ROOT)
        self.assertEqual(json.loads(result.stdout.decode('utf-8')), {'mode': 0, 'text': '中文路径 🧪'})

    def test_service_startup_error_is_utf8_for_cjk_non_gbk_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'synthetic.json'
            config.write_text(json.dumps({'memory': {'enabled': False}}), encoding='utf-8')
            sentinel = root / '中文不能作为目录🧪.txt'
            sentinel.write_text('synthetic', encoding='utf-8')
            for module, args in [
                ('memory_service', ['--config', str(config), '--data-dir', str(sentinel)]),
                ('services.MemoryService', ['--root', str(root), '--state-dir', str(sentinel)])]:
                with self.subTest(module=module):
                    result = subprocess.run([sys.executable, '-X', 'utf8=0', '-m', module, *args], cwd=ROOT,
                        capture_output=True, env=self.environment(), timeout=15)
                    self.assertNotEqual(result.returncode, 0)
                    diagnostic = result.stderr.decode('utf-8', errors='strict')
                    self.assertIn(sentinel.name, diagnostic)
                    self.assertNotIn('UnicodeEncodeError', diagnostic)
                    self.assertEqual(sentinel.read_text(encoding='utf-8'), 'synthetic')

    def test_encoding_lint_catches_the_reported_patterns(self):
        self.assertEqual(len(implicit_encodings("p.read_text(); p.write_text('x'); subprocess.run(args,text=True)")), 3)
        self.assertEqual(implicit_encodings("p.read_text(encoding='utf-8'); p.write_text('x',encoding='utf-8'); run_utf8(args,text=True)"), [])

    def test_repository_python_text_boundaries_remain_explicit(self):
        violations = []
        for folder in ('core', 'services', 'memory_core', 'memory_service', 'memory_sdk', 'adapters',
                       'plugins', 'scripts', 'tests', 'examples', 'platform/scripts'):
            for base, directories, names in os.walk(ROOT / folder):
                directories[:] = [d for d in directories if d not in ('state', '__pycache__', 'node_modules', 'output', '.git')]
                for name in names:
                    if name.endswith('.py'):
                        path = Path(base) / name
                        for line, kind in implicit_encodings(path.read_text(encoding='utf-8-sig')):
                            violations.append(f'{path.relative_to(ROOT)}:{line}:{kind}')
        self.assertEqual(violations, [])
