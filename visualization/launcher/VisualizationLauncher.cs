using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Windows.Forms;

internal static class VisualizationLauncher
{
    private static readonly Regex PythonEntry =
        new Regex("\"python\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"", RegexOptions.IgnoreCase);

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string visualization = AppDomain.CurrentDomain.BaseDirectory;
            string project = FindProject(visualization);
            string script = Path.Combine(visualization, "launcher", "launch.py");
            if (!File.Exists(script))
                throw new FileNotFoundException(
                    "缺少面板入口文件：\r\n" + script + "\r\n请确认从 visualization 目录内启动本程序。");

            List<string> tried = new List<string>();
            string python = ResolvePython(project, visualization, tried);
            if (python == null)
                throw new FileNotFoundException(
                    "未找到记忆面板的 Python 运行时。\r\n\r\n已尝试：\r\n  " +
                    string.Join("\r\n  ", tried.ToArray()) +
                    "\r\n\r\n修复：恢复项目内 runtime\\python313，或让 assets.local.json 的 python 指向可用的 python.exe。");

            bool noBrowser = Array.IndexOf(args, "--no-browser") >= 0;
            ProcessStartInfo start = new ProcessStartInfo(python, "\"" + script + "\"" + (noBrowser ? " --no-browser" : ""));
            start.WorkingDirectory = visualization;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.WindowStyle = ProcessWindowStyle.Hidden;
            using (Process process = Process.Start(start))
            {
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "记忆可视化面板", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    /// <summary>向上寻找真正的项目根（含 scripts\Open-MemoryGraph.py 或 assets.local.json）。</summary>
    private static string FindProject(string visualization)
    {
        DirectoryInfo current = new DirectoryInfo(visualization);
        for (int depth = 0; depth < 4 && current != null; depth++, current = current.Parent)
        {
            if (File.Exists(Path.Combine(current.FullName, "scripts", "Open-MemoryGraph.py")) ||
                File.Exists(Path.Combine(current.FullName, "assets.local.json")))
                return current.FullName;
        }
        return Path.GetFullPath(Path.Combine(visualization, ".."));
    }

    /// <summary>按配置、项目目录和环境变量的顺序查找运行时。</summary>
    private static string ResolvePython(string project, string visualization, List<string> tried)
    {
        string fromPointer = FromPointer(project, visualization);
        List<string> candidates = new List<string>();
        if (fromPointer != null) candidates.Add(fromPointer);
        candidates.Add(Path.Combine(project, "runtime", "python313", "pythonw.exe"));
        candidates.Add(Path.Combine(project, "runtime", "python313", "python.exe"));

        string overridePython = Environment.GetEnvironmentVariable("MEMORY_PYTHON");
        if (!string.IsNullOrEmpty(overridePython)) candidates.Add(overridePython);

        foreach (string candidate in candidates)
        {
            if (string.IsNullOrEmpty(candidate)) continue;
            tried.Add(candidate);
            if (File.Exists(candidate)) return candidate;
        }
        return null;
    }

    /// <summary>读取 assets.local.json 的 python 指针，优先同目录的 pythonw.exe（不留控制台窗口）。</summary>
    private static string FromPointer(string project, string visualization)
    {
        string[] folders = new string[] { visualization, project };
        foreach (string folder in folders)
        {
            string pointer = Path.Combine(folder, "assets.local.json");
            if (!File.Exists(pointer)) continue;
            string python;
            try
            {
                Match match = PythonEntry.Match(File.ReadAllText(pointer, Encoding.UTF8));
                if (!match.Success) continue;
                python = Unescape(match.Groups[1].Value);
            }
            catch (IOException)
            {
                continue;
            }
            if (!Path.IsPathRooted(python)) continue;
            string folderOfPython = Path.GetDirectoryName(python);
            if (string.IsNullOrEmpty(folderOfPython)) continue;
            string windowed = Path.Combine(folderOfPython, "pythonw.exe");
            if (File.Exists(windowed)) return windowed;
            if (File.Exists(python)) return python;
        }
        return null;
    }

    /// <summary>还原 JSON 字符串里的 \\ 与 \" 等转义。</summary>
    private static string Unescape(string text)
    {
        StringBuilder output = new StringBuilder(text.Length);
        for (int i = 0; i < text.Length; i++)
        {
            char current = text[i];
            if (current != '\\' || i + 1 >= text.Length)
            {
                output.Append(current);
                continue;
            }
            char next = text[++i];
            if (next == 'u' && i + 4 < text.Length)
            {
                int code;
                if (int.TryParse(text.Substring(i + 1, 4), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out code))
                {
                    output.Append((char)code);
                    i += 4;
                    continue;
                }
            }
            switch (next)
            {
                case 'n': output.Append('\n'); break;
                case 't': output.Append('\t'); break;
                case 'r': output.Append('\r'); break;
                case 'b': output.Append('\b'); break;
                case 'f': output.Append('\f'); break;
                default: output.Append(next); break;
            }
        }
        return output.ToString();
    }
}
