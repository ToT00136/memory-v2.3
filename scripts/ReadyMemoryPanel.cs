using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class ReadyMemoryPanel
{
    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string script = Path.Combine(root, "scripts", "Open-MemoryGraph.py");
            if (!File.Exists(script))
            {
                root = Path.Combine(root, "ConversationMemory-WorkingMemory-Prototype-20261028");
                script = Path.Combine(root, "scripts", "Open-MemoryGraph.py");
            }
            string python = Path.Combine(root, "runtime", "python313", "pythonw.exe");
            if (!File.Exists(script) || !File.Exists(python))
                throw new FileNotFoundException("请将此启动程序放在记忆项目或其上一级副本目录中，与完整项目文件一起使用。");
            bool noBrowser = Array.IndexOf(args, "--no-browser") >= 0;
            var start = new ProcessStartInfo(python, "\"" + script + "\"" + (noBrowser ? " --no-browser" : ""));
            start.WorkingDirectory = root;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.WindowStyle = ProcessWindowStyle.Hidden;
            using (Process p = Process.Start(start))
            {
                p.WaitForExit();
                return p.ExitCode;
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "记忆面板启动提示", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
