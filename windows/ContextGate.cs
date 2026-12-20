// ContextGate.exe: the gate, its page and its own Python in one file. Built with the compiler that is part of Windows (C# 5, .NET Framework 4).
// It unpacks itself once, starts the gate without a window, opens the page, and stays as an icon next to the clock.
// Nothing here chooses or stores memory: that is the gate's own code, unchanged.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Context Gate")]
[assembly: AssemblyProduct("Context Gate")]
[assembly: AssemblyDescription("A memory between you and an AI")]
[assembly: AssemblyVersion("1.13.0.0")]
[assembly: AssemblyFileVersion("1.13.0.0")]

static class Program
{
    public static string Home;                                     // settings, memory and logs; CONTEXT_GATE_HOME moves it, for tests

    [STAThread]
    static int Main(string[] args)
    {
        Home = Environment.GetEnvironmentVariable("CONTEXT_GATE_HOME");
        if (string.IsNullOrEmpty(Home)) Home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "ContextGate");
        Home = Path.GetFullPath(Home);
        bool background = Array.IndexOf(args, "--background") >= 0;
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        bool first;
        using (var one = new Mutex(true, "Local\\ContextGate-" + Hash(Encoding.UTF8.GetBytes(Home.ToLowerInvariant())), out first))
        {
            if (!first)                                            // it runs already: just show the page
            {
                string port = Settings.Load().Get("running", "");
                if (!background && port != "") Gate.OpenPage(port);
                return 0;
            }
            try
            {
                Directory.CreateDirectory(Home);
                var gate = new Gate(background);
                Application.Run(gate);
                return 0;
            }
            catch (Exception e)
            {
                MessageBox.Show("The Context Gate couldn't start.\n\n" + e.Message, "Context Gate", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }

    public static string Hash(byte[] b)
    {
        using (var h = SHA256.Create()) return BitConverter.ToString(h.ComputeHash(b)).Replace("-", "").Substring(0, 12).ToLowerInvariant();
    }
}

class Settings                                                     // settings.ini, one "name=value" a line
{
    readonly Dictionary<string, string> all = new Dictionary<string, string>();
    static string File1 { get { return Path.Combine(Program.Home, "settings.ini"); } }
    public static bool Exists { get { return File.Exists(File1); } }

    public static Settings Load()
    {
        var s = new Settings();
        // The first start can take its settings from a ContextGate.ini next to the exe
        string f = Exists ? File1 : Path.Combine(Path.GetDirectoryName(Application.ExecutablePath), "ContextGate.ini");
        if (File.Exists(f))
            foreach (string line in File.ReadAllLines(f))
            {
                int i = line.IndexOf('=');
                if (i > 0 && !line.StartsWith("#")) s.all[line.Substring(0, i).Trim()] = line.Substring(i + 1).Trim();
            }
        return s;
    }
    public string Get(string k, string d) { string v; return all.TryGetValue(k, out v) ? v : d; }
    public void Set(string k, string v) { all[k] = v.Replace("\r", "").Replace("\n", ""); }
    public void Save()
    {
        var b = new StringBuilder();
        foreach (var p in all) b.AppendLine(p.Key + "=" + p.Value);
        Directory.CreateDirectory(Program.Home);
        File.WriteAllText(File1, b.ToString());
    }
}

class Gate : ApplicationContext
{
    readonly NotifyIcon icon = new NotifyIcon();
    readonly ToolStripMenuItem autostart = new ToolStripMenuItem("Start with Windows");
    readonly SynchronizationContext ui;
    readonly Job job = new Job();
    readonly object gatekeeper = new object();
    Process python, ssh;
    string app, page;
    int tunnelPort, generation, failures;
    volatile bool quitting;
    const string RunKey = "Software\\Microsoft\\Windows\\CurrentVersion\\Run";

    public Gate(bool background)
    {
        SynchronizationContext.SetSynchronizationContext(new WindowsFormsSynchronizationContext());
        ui = SynchronizationContext.Current;
        icon.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        icon.Text = "Context Gate is starting";
        var menu = new ContextMenuStrip();
        var open = new ToolStripMenuItem("Open Context Gate", null, delegate { if (page != null) OpenPage(page); });
        open.Font = new Font(open.Font, FontStyle.Bold);
        menu.Items.Add(open);
        menu.Items.Add(new ToolStripMenuItem("Local model...", null, delegate { AskModel(false); }));
        menu.Items.Add(autostart);
        menu.Items.Add(new ToolStripMenuItem("Open data folder", null, delegate { Process.Start("explorer.exe", "\"" + Program.Home + "\""); }));
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(new ToolStripMenuItem("Quit", null, delegate { Quit(); }));
        menu.Opening += delegate { autostart.Checked = AutostartOn(); };
        autostart.Click += delegate { SetAutostart(!AutostartOn()); };
        icon.ContextMenuStrip = menu;
        icon.DoubleClick += delegate { if (page != null) OpenPage(page); };
        icon.Visible = true;
        bool ask = !Settings.Exists && Settings.Load().Get("ollama", "") == "";
        new Thread(delegate()
        {
            try
            {
                Unpack();
                if (ask && !background && Check("http://127.0.0.1:11434") != "ok") ui.Post(delegate { AskModel(true); if (python == null) Start(true); }, null);
                else Start(!background);
            }
            catch (Exception e) { ui.Post(delegate { Fail(e.Message); }, null); }
        }) { IsBackground = true }.Start();
    }

    // -- unpacking: once for each version, next to the data, never over a half-finished one
    void Unpack()
    {
        byte[] zip;
        using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("app.zip"))
        using (var m = new MemoryStream()) { s.CopyTo(m); zip = m.ToArray(); }
        string root = Path.Combine(Program.Home, "app"), dir = Path.Combine(root, Program.Hash(zip));
        if (!Directory.Exists(dir))
        {
            string tmp = dir + ".new";
            if (Directory.Exists(tmp)) Directory.Delete(tmp, true);
            Directory.CreateDirectory(tmp);
            using (var a = new ZipArchive(new MemoryStream(zip))) a.ExtractToDirectory(tmp);
            Directory.Move(tmp, dir);
        }
        foreach (string old in Directory.GetDirectories(root))     // earlier versions; the data is not in here
            if (!old.Equals(dir, StringComparison.OrdinalIgnoreCase)) try { Directory.Delete(old, true); } catch (Exception) { }
        app = dir;
    }

    // -- starting and stopping
    void Start(bool show)
    {
        lock (gatekeeper)
        {
            if (quitting) return;
            int mine = ++generation;
            var s = Settings.Load();
            string where = s.Get("ollama", "local"), host = where.StartsWith("ssh:") ? where.Substring(4) : null, address = "http://127.0.0.1:11434";
            if (host != null && !GoodHost(host)) host = null;
            if (host != null)
            {
                tunnelPort = FreePort(0);
                address = "http://127.0.0.1:" + tunnelPort;
                Tunnel(host, mine);
            }
            int port = FreePort(Number(s.Get("port", "8765"))), apps = FreePort(Number(s.Get("app_port", "8766")));
            var p = new ProcessStartInfo(Path.Combine(app, "python", "bin", "python.exe"), "-I -B -X utf8 \"" + Path.Combine(app, "gate", "start_exe.py") + "\"");
            p.UseShellExecute = false; p.CreateNoWindow = true; p.RedirectStandardInput = true; p.WorkingDirectory = Program.Home;
            p.EnvironmentVariables["GATE_HOME"] = Program.Home;
            p.EnvironmentVariables["GATE_OLLAMA"] = address;
            p.EnvironmentVariables["GATE_REMOTE"] = host == null ? "" : "1";
            p.EnvironmentVariables["GATE_MODEL"] = s.Get("model", "");
            p.EnvironmentVariables["GATE_PORT"] = port.ToString();
            p.EnvironmentVariables["GATE_APP_PORT"] = apps.ToString();
            // With Ollama on another computer its usual address is free here, and apps made for Ollama look there
            p.EnvironmentVariables["GATE_OLLAMA_PORT"] = host != null && s.Get("ollama_port", "11434") == "11434" && IsFree(11434) ? "11434" : "0";
            python = Process.Start(p);
            job.Add(python);
            var watched = python;
            python.EnableRaisingEvents = true;
            python.Exited += delegate { if (!quitting && mine == generation) Died(watched); };
            page = port.ToString();
            s.Set("ollama", where); s.Set("running", page); s.Save();
            new Thread(delegate() { WaitForPage(mine, show); }) { IsBackground = true }.Start();
        }
    }

    void WaitForPage(int mine, bool show)
    {
        for (int i = 0; i < 120 && mine == generation && !quitting; i++)
        {
            if (Fetch("http://127.0.0.1:" + page + "/", null) != null)
            {
                failures = 0;
                ui.Post(delegate { icon.Text = "Context Gate"; if (show) OpenPage(page); }, null);
                return;
            }
            Thread.Sleep(500);
        }
        if (mine == generation && !quitting) ui.Post(delegate { Fail("The page didn't start."); }, null);
    }

    void Died(Process p)
    {
        if (++failures <= 3) { Thread.Sleep(1000 * failures); Start(false); return; }
        ui.Post(delegate { Fail("The gate stopped " + failures + " times in a row."); }, null);
    }

    void Tunnel(string host, int mine)                             // the same connection "ssh <name>" makes, held open and renewed
    {
        int port = tunnelPort;
        new Thread(delegate()
        {
            while (!quitting && mine == generation)
            {
                try
                {
                    var p = new ProcessStartInfo("ssh", "-N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -L 127.0.0.1:"
                                                 + port + ":127.0.0.1:11434 " + host);
                    p.UseShellExecute = false; p.CreateNoWindow = true; p.RedirectStandardInput = true;
                    ssh = Process.Start(p);
                    job.Add(ssh);
                    ssh.WaitForExit();
                }
                catch (Exception) { }
                Thread.Sleep(5000);
            }
        }) { IsBackground = true }.Start();
    }

    void Stop()
    {
        lock (gatekeeper)
        {
            generation++;
            if (python != null)
            {
                try { python.StandardInput.Close(); if (!python.WaitForExit(5000)) python.Kill(); } catch (Exception) { }     // it finishes what it is storing
                python = null;
            }
            if (ssh != null) { try { ssh.Kill(); } catch (Exception) { } ssh = null; }
        }
    }

    void Quit()
    {
        quitting = true;
        icon.Visible = false;
        Stop();
        var s = Settings.Load(); s.Set("running", ""); s.Save();
        ExitThread();
    }

    void Fail(string why)
    {
        string log = Path.Combine(Program.Home, "logs", "program.log");
        MessageBox.Show(why + "\n\nDetails are in:\n" + log, "Context Gate", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        Quit();
    }

    // -- the local model
    public static bool GoodHost(string h) { return Regex.IsMatch(h, "^[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$"); }

    /// "ok", "gate" when that address is a Context Gate itself (it would be used twice), or "none"
    public static string Check(string address)
    {
        if (Fetch(address + "/api/version", null) == null) return "none";
        string other = Fetch(address + "/api/version", "not-this-computer.invalid");
        return other != null && other.Contains("Context Gate") ? "gate" : "ok";
    }

    static string Fetch(string url, string host)
    {
        try
        {
            var r = (HttpWebRequest)WebRequest.Create(url);
            r.Proxy = null; r.Timeout = r.ReadWriteTimeout = 3000; r.UserAgent = "ContextGate";
            if (host != null) r.Host = host;
            using (var a = r.GetResponse()) using (var t = new StreamReader(a.GetResponseStream())) return t.ReadToEnd();
        }
        catch (WebException e)
        {
            if (e.Response == null) return null;
            using (e.Response) using (var t = new StreamReader(e.Response.GetResponseStream())) return t.ReadToEnd();
        }
        catch (Exception) { return null; }
    }

    void AskModel(bool firstTime)
    {
        var s = Settings.Load();
        using (var f = new ModelForm(s.Get("ollama", "local"), s.Get("model", ""), firstTime))
        {
            if (f.ShowDialog() != DialogResult.OK) return;
            s.Set("ollama", f.Where); s.Set("model", f.Model); s.Save();
        }
        if (python != null) { Stop(); failures = 0; Start(false); icon.ShowBalloonTip(3000, "Context Gate", "The new setting is in use. Reload the page.", ToolTipIcon.Info); }
    }

    // -- Windows
    static bool AutostartOn()
    {
        using (var k = Registry.CurrentUser.OpenSubKey(RunKey)) return k != null && ((k.GetValue("ContextGate") as string) ?? "").Contains(Application.ExecutablePath);
    }
    static void SetAutostart(bool on)
    {
        using (var k = Registry.CurrentUser.CreateSubKey(RunKey))
            if (on) k.SetValue("ContextGate", "\"" + Application.ExecutablePath + "\" --background"); else k.DeleteValue("ContextGate", false);
    }

    public static void OpenPage(string port)                       // in a window of its own with Edge, otherwise in the usual browser
    {
        string url = "http://127.0.0.1:" + port + "/";
        if (Environment.GetEnvironmentVariable("CONTEXT_GATE_NO_PAGE") == "1") return;
        try
        {
            using (var k = Registry.LocalMachine.OpenSubKey("SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\msedge.exe"))
            {
                string edge = k == null ? null : k.GetValue("") as string;
                if (edge != null && File.Exists(edge)) { Process.Start(edge, "--app=" + url + " --window-size=1180,820"); return; }
            }
        }
        catch (Exception) { }
        Process.Start(url);
    }

    static int Number(string s) { int n; return int.TryParse(s, out n) && n > 1023 && n < 65500 ? n : 0; }
    static bool IsFree(int port)
    {
        var l = new TcpListener(IPAddress.Loopback, port) { ExclusiveAddressUse = true };
        try { l.Start(); return true; } catch (SocketException) { return false; } finally { l.Stop(); }
    }
    static int FreePort(int wish)                                  // the usual one, or 20 higher and so on; 0 = any
    {
        for (int p = wish; wish > 0 && p < wish + 200; p += 20) if (IsFree(p)) return p;
        var l = new TcpListener(IPAddress.Loopback, 0); l.Start(); int n = ((IPEndPoint)l.LocalEndpoint).Port; l.Stop(); return n;
    }
}

class ModelForm : Form
{
    readonly RadioButton here = new RadioButton(), there = new RadioButton();
    readonly TextBox host = new TextBox(), model = new TextBox();
    readonly Label note = new Label();
    public string Where { get { return there.Checked ? "ssh:" + host.Text.Trim() : "local"; } }
    public string Model { get { return model.Text.Trim(); } }

    public ModelForm(string where, string name, bool firstTime)
    {
        Text = "Context Gate: local model"; Font = new Font("Segoe UI", 9.5f); FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = MinimizeBox = false;
        StartPosition = FormStartPosition.CenterScreen; ClientSize = new Size(460, 318); AutoScaleMode = AutoScaleMode.Dpi; TopMost = firstTime;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        var top = new Label { Text = firstTime ? "No local model was found on this computer. Ollama runs local models. Where is yours? If you only want to use an outside AI, click Skip and set it up on the page."
                                               : "Where does Ollama run? Ollama is the program that runs local models.", Location = new Point(18, 14), Size = new Size(424, 58) };
        here.Text = "On this computer"; here.Location = new Point(20, 78); here.AutoSize = true;
        there.Text = "On another computer that I reach with SSH, named:"; there.Location = new Point(20, 106); there.AutoSize = true;
        host.Location = new Point(40, 134); host.Width = 240;
        var l = new Label { Text = "Model (leave empty to pick an installed one)", Location = new Point(18, 172), AutoSize = true };
        model.Location = new Point(20, 194); model.Width = 260; model.Text = name;
        note.Location = new Point(18, 228); note.Size = new Size(424, 40); note.ForeColor = Color.Firebrick;
        var ok = new Button { Text = "Save", Location = new Point(262, 276), Size = new Size(86, 30) };
        var no = new Button { Text = firstTime ? "Skip" : "Cancel", Location = new Point(356, 276), Size = new Size(86, 30), DialogResult = DialogResult.Cancel };
        bool remote = where.StartsWith("ssh:");
        here.Checked = !remote; there.Checked = remote; host.Text = remote ? where.Substring(4) : ""; host.Enabled = remote;
        there.CheckedChanged += delegate { host.Enabled = there.Checked; if (there.Checked) host.Focus(); };
        ok.Click += delegate
        {
            if (there.Checked && !Gate.GoodHost(host.Text.Trim())) { note.Text = "Type the name you use after \"ssh\", for example user@computer."; return; }
            if (here.Checked && Gate.Check("http://127.0.0.1:11434") == "gate") { note.Text = "Ollama's address on this computer is used by another Context Gate. Your messages would go through two gates. Close that one first."; return; }
            DialogResult = DialogResult.OK;
        };
        Controls.AddRange(new Control[] { top, here, there, host, l, model, note, ok, no });
        AcceptButton = ok; CancelButton = no;
    }
}

class Job                                                          // Windows ends everything in it together with the exe, also after a crash
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr a, string name);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int kind, IntPtr info, uint length);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [StructLayout(LayoutKind.Sequential)] struct Basic { public long a, b; public uint Flags; public UIntPtr c, d; public uint e; public UIntPtr f; public uint g, h; }
    [StructLayout(LayoutKind.Sequential)] struct Io { public ulong a, b, c, d, e, f; }
    [StructLayout(LayoutKind.Sequential)] struct Extended { public Basic Basic; public Io Io; public UIntPtr a, b, c, d; }
    readonly IntPtr handle;
    public Job()
    {
        handle = CreateJobObject(IntPtr.Zero, null);
        var x = new Extended(); x.Basic.Flags = 0x2000;            // kill on close
        int n = Marshal.SizeOf(typeof(Extended)); IntPtr p = Marshal.AllocHGlobal(n);
        try { Marshal.StructureToPtr(x, p, false); SetInformationJobObject(handle, 9, p, (uint)n); } finally { Marshal.FreeHGlobal(p); }
    }
    public void Add(Process p) { try { AssignProcessToJobObject(handle, p.Handle); } catch (Exception) { } }
}
