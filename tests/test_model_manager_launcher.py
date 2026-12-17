"""Launcher source/PowerShell parser checks; no real config/token or server run."""
from pathlib import Path
import os
import unittest

from core.utf8_io import run_utf8

ROOT = Path(__file__).resolve().parents[1]


class ModelManagerLauncherTests(unittest.TestCase):
    def test_formal_launcher_keeps_local_config_private_and_has_a_distributable_fallback(self):
        source = (ROOT / 'scripts/Start-ModelManager.ps1').read_text(encoding='utf-8')
        self.assertIn('examples\\router.local.json', source)
        self.assertIn("if (-not (Test-Path -LiteralPath $Template)) { $Template = Join-Path $Root 'examples\\router.example.json' }", source)
        self.assertIn('runtime\\model-manager', source)
        self.assertIn('[IO.File]::Replace($Temporary, $Config, $Backup)', source)
        self.assertIn('if ($ShowToken)', source)
        self.assertIn('if ($CopyToken -and -not $NoClipboard)', source)
        self.assertIn('Open-ModelManager.ps1', source)
        formal = (ROOT / '打开模型管理（正式）.cmd').read_text(encoding='utf-8')
        self.assertIn('scripts\\Start-ModelManager.ps1', formal)
        self.assertIn('examples/router.local.json', (ROOT / '.gitignore').read_text(encoding='utf-8'))

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell launcher syntax')
    def test_windows_parser_accepts_both_launchers_without_executing_them(self):
        script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $all=@();"
        for name in ('Open-ModelManager.ps1', 'Start-ModelManager.ps1'):
            path = str(ROOT / 'scripts' / name).replace("'", "''")
            script += ("$tokens=$null;$errors=$null;[System.Management.Automation.Language.Parser]::ParseFile('" + path +
                       "',[ref]$tokens,[ref]$errors)|Out-Null;$all+=@($errors);")
        script += "if($all.Count){$all|ForEach-Object{$_.Message};exit 1};Write-Output 'syntax ok'"
        result = run_utf8(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                          capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('syntax ok', result.stdout)
