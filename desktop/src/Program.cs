// Tether for Windows: a native window and tray icon around the Tether app, with its own Python inside.
// It starts the Tether server (python\pythonw.exe app\pc\server.py), keeps it running, shows the app in a
// WebView2 window, lives in the tray, can start with Windows, and hands over to swap.ps1 for updates.
// Built with the C# compiler that ships with the .NET Framework (C# 5), so no SDK is needed.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Win32;

namespace Tether
{
    static class Program
    {
        public const string Version = "__VERSION__";
        public static string AppDir, LocalDir, DataDir, UpdateDir;
        public static EventWaitHandle ShowSignal;
        static Mutex single;

        [DllImport("user32.dll")]
        static extern bool SetProcessDpiAwarenessContext(IntPtr value);

        [STAThread]
        static void Main(string[] args)
        {
            bool created;
            single = new Mutex(true, "Tether.Desktop.SingleInstance", out created);
            if (!created)
            {
                try { EventWaitHandle.OpenExisting("Tether.Desktop.Show").Set(); } catch (Exception) { }
                return;
            }
            ShowSignal = new EventWaitHandle(false, EventResetMode.AutoReset, "Tether.Desktop.Show");
            try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (Exception) { }
            ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
            AppDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            LocalDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Tether");
            DataDir = Path.Combine(LocalDir, "data");
            UpdateDir = Path.Combine(LocalDir, "update");
            Directory.CreateDirectory(DataDir);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm(Array.IndexOf(args, "--hidden") >= 0));
            GC.KeepAlive(single);
        }

        public static void Log(string s)
        {
            try { File.AppendAllText(Path.Combine(LocalDir, "app.log"), DateTime.Now.ToString("s") + " " + s + Environment.NewLine); } catch (Exception) { }
        }
    }

    /** Small settings for the window itself (size, position, first-run hints). */
    static class Settings
    {
        static Dictionary<string, object> map;
        static string FilePath { get { return Path.Combine(Program.LocalDir, "window.json"); } }

        static void Ensure()
        {
            if (map != null) return;
            try { map = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(FilePath)); } catch (Exception) { }
            if (map == null) map = new Dictionary<string, object>();
        }

        public static int GetInt(string k, int def)
        {
            Ensure();
            object v;
            if (!map.TryGetValue(k, out v) || v == null) return def;
            try { return Convert.ToInt32(v); } catch (Exception) { return def; }
        }

        public static bool GetBool(string k, bool def)
        {
            Ensure();
            object v;
            return map.TryGetValue(k, out v) && v is bool ? (bool)v : def;
        }

        public static void Set(string k, object v)
        {
            Ensure();
            map[k] = v;
            try { File.WriteAllText(FilePath, new JavaScriptSerializer().Serialize(map)); } catch (Exception) { }
        }
    }

    /** Starts, watches and stops the Python server that is Tether's brain. */
    class Server
    {
        public int Port = 8765;
        public string Token = "";
        public bool Attached;          // another copy of the server was already running (e.g. from source)
        Process proc;
        readonly object logGate = new object();

        string Py { get { return Path.Combine(Program.AppDir, "python", "pythonw.exe"); } }
        string Script { get { return Path.Combine(Program.AppDir, "app", "pc", "server.py"); } }

        public bool Exited { get { return proc != null && proc.HasExited; } }
        public bool Ours { get { return proc != null; } }

        public void ReadConfig()
        {
            try
            {
                var cfg = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                    File.ReadAllText(Path.Combine(Program.DataDir, "config.json"), Encoding.UTF8));
                object v;
                if (cfg.TryGetValue("port", out v)) Port = Convert.ToInt32(v);
                if (cfg.TryGetValue("token", out v) && v != null) Token = v.ToString();
            }
            catch (Exception) { }
        }

        public bool Alive()
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + Port + "/api/hello");
                req.Timeout = 1500;
                req.Proxy = null;
                using (var resp = (HttpWebResponse)req.GetResponse())
                using (var r = new StreamReader(resp.GetResponseStream()))
                    return r.ReadToEnd().Contains("\"tether\"");
            }
            catch (Exception) { return false; }
        }

        public void Start()
        {
            ReadConfig();
            if (Alive()) { Attached = true; Program.Log("attached to a Tether server already on port " + Port); return; }
            Attached = false;
            if (!File.Exists(Py) || !File.Exists(Script)) throw new FileNotFoundException("Tether's files are missing. Reinstall it from Tether-PC.zip.");
            string log = Path.Combine(Program.LocalDir, "server.log");
            try { if (File.Exists(log) && new FileInfo(log).Length > 2000000) File.Delete(log); } catch (Exception) { }
            // -s: only the app's own packages, never ones from a Python installed on this PC
            var psi = new ProcessStartInfo(Py, "-s -X utf8 \"" + Script + "\"");
            psi.WorkingDirectory = Path.GetDirectoryName(Script);
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.EnvironmentVariables["TETHER_DATA"] = Program.DataDir;
            psi.EnvironmentVariables["TETHER_APP"] = "1";
            psi.EnvironmentVariables["TETHER_APP_DIR"] = Program.AppDir;
            psi.EnvironmentVariables["TETHER_UPDATE_DIR"] = Program.UpdateDir;
            psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
            psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            proc = new Process();
            proc.StartInfo = psi;
            DataReceivedEventHandler sink = (s, e) =>
            {
                if (e.Data == null) return;
                lock (logGate) { try { File.AppendAllText(log, e.Data + Environment.NewLine); } catch (Exception) { } }
            };
            proc.OutputDataReceived += sink;
            proc.ErrorDataReceived += sink;
            proc.Start();
            proc.BeginOutputReadLine();
            proc.BeginErrorReadLine();
            Program.Log("started server pid " + proc.Id);
        }

        /** Waits until the server answers and has written its pairing token. */
        public bool WaitReady(int seconds)
        {
            var until = DateTime.Now.AddSeconds(seconds);
            while (DateTime.Now < until)
            {
                if (proc != null && proc.HasExited) return false;
                ReadConfig();
                if (Token.Length > 0 && Alive()) return true;
                Thread.Sleep(400);
            }
            return false;
        }

        public void Post(string path)
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + Port + path);
                req.Method = "POST";
                req.Timeout = 4000;
                req.Proxy = null;
                req.Headers["X-Tether-Token"] = Token;
                req.ContentLength = 0;
                using (req.GetResponse()) { }
            }
            catch (Exception) { }
        }

        /** Asks our server to shut down cleanly (it stops Claude brains first), then makes sure it's gone. */
        public void Stop()
        {
            if (proc == null || proc.HasExited) return;
            Post("/api/quit");
            if (!proc.WaitForExit(6000)) { try { proc.Kill(); } catch (Exception) { } }
        }

        public string LogTail()
        {
            try
            {
                string[] lines = File.ReadAllLines(Path.Combine(Program.LocalDir, "server.log"));
                int from = Math.Max(0, lines.Length - 25);
                return string.Join("\n", lines, from, lines.Length - from);
            }
            catch (Exception) { return ""; }
        }
    }

    class MainForm : Form
    {
        const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        readonly WebView2 web = new WebView2();
        readonly NotifyIcon tray = new NotifyIcon();
        readonly Server server = new Server();
        readonly System.Windows.Forms.Timer watchdog = new System.Windows.Forms.Timer();
        readonly bool startHidden;
        bool quitting, ready;
        int restarts;
        DateTime firstRestart = DateTime.MinValue;
        ToolStripMenuItem startupItem;

        public MainForm(bool hidden)
        {
            startHidden = hidden;
            Text = "Tether";
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }
            BackColor = Color.FromArgb(7, 11, 18);
            MinimumSize = new Size(420, 560);
            StartPosition = FormStartPosition.Manual;
            var area = Screen.PrimaryScreen.WorkingArea;
            int w = Math.Min(Settings.GetInt("w", 1120), area.Width), h = Math.Min(Settings.GetInt("h", 780), area.Height);
            int x = Settings.GetInt("x", area.Left + (area.Width - w) / 2), y = Settings.GetInt("y", area.Top + (area.Height - h) / 2);
            var want = new Rectangle(x, y, w, h);
            bool onScreen = false;
            foreach (var s in Screen.AllScreens) if (s.WorkingArea.IntersectsWith(want)) onScreen = true;
            Bounds = onScreen ? want : new Rectangle(area.Left + (area.Width - w) / 2, area.Top + (area.Height - h) / 2, w, h);
            if (Settings.GetBool("max", false)) WindowState = FormWindowState.Maximized;
            if (hidden)
            {
                // started with Windows: the web view must be created once, so start invisible and hide after it loads
                Opacity = 0;
                ShowInTaskbar = false;
            }
            Load += (s, e) => Init();

            web.Dock = DockStyle.Fill;
            web.DefaultBackgroundColor = Color.FromArgb(7, 11, 18);
            Controls.Add(web);
            BuildTray();

            watchdog.Interval = 3000;
            watchdog.Tick += (s, e) => Watch();

            var listener = new Thread(() =>
            {
                while (true)
                {
                    Program.ShowSignal.WaitOne();
                    try { BeginInvoke(new Action(ShowMain)); } catch (Exception) { }
                }
            });
            listener.IsBackground = true;
            listener.Start();
        }

        bool initStarted;
        async void Init()
        {
            if (initStarted) return;
            initStarted = true;
            try
            {
                var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(Program.LocalDir, "webview"));
                await web.EnsureCoreWebView2Async(env);
            }
            catch (Exception ex)
            {
                MessageBox.Show("Tether needs the Microsoft Edge WebView2 Runtime (it comes with Windows 11).\n\n" + ex.Message,
                    "Tether", MessageBoxButtons.OK, MessageBoxIcon.Error);
                quitting = true;
                Application.Exit();
                return;
            }
            var cw = web.CoreWebView2;
            cw.Settings.IsStatusBarEnabled = false;
            cw.Settings.AreDevToolsEnabled = false;
            cw.Settings.IsZoomControlEnabled = true;
            cw.NewWindowRequested += (s, e) => { e.Handled = true; OpenExternal(e.Uri); };
            cw.NavigationStarting += (s, e) =>
            {
                if (e.Uri.StartsWith("data:") || e.Uri.StartsWith("about:") || IsOurs(e.Uri)) return;
                e.Cancel = true;
                OpenExternal(e.Uri);
            };
            cw.PermissionRequested += (s, e) =>
            {
                if (IsOurs(e.Uri)) e.State = CoreWebView2PermissionState.Allow;
            };
            cw.DocumentTitleChanged += (s, e) => { Text = cw.DocumentTitle.Length > 0 ? cw.DocumentTitle : "Tether"; };
            ShowMessage("Starting Tether…", "", false);
            StartServer();
            if (startHidden)
            {
                Hide();
                Opacity = 1;
                ShowInTaskbar = true;
            }
        }

        bool IsOurs(string uri)
        {
            return uri.StartsWith("http://localhost:" + server.Port + "/") || uri.StartsWith("http://127.0.0.1:" + server.Port + "/");
        }

        void StartServer()
        {
            Task.Run(() =>
            {
                string error = null;
                try
                {
                    server.Start();
                    if (!server.WaitReady(60)) error = "Tether's server didn't start.";
                }
                catch (Exception ex) { error = ex.Message; }
                BeginInvoke(new Action(() =>
                {
                    if (error != null)
                    {
                        Program.Log("start failed: " + error);
                        ShowMessage("Tether couldn't start", error + "\n\n" + server.LogTail(), true);
                        return;
                    }
                    ready = true;
                    web.CoreWebView2.Navigate("http://localhost:" + server.Port + "/?app=pc#t=" + Uri.EscapeDataString(server.Token));
                    watchdog.Start();
                    if (!Settings.GetBool("welcomed", false))
                    {
                        Settings.Set("welcomed", true);
                        tray.ShowBalloonTip(6000, "Tether is running", "Closing the window keeps Tether in the tray. Press Ctrl+Alt+N anywhere to talk to Nova.", ToolTipIcon.Info);
                    }
                }));
            });
        }

        /** Every few seconds: if our server stopped, either an update is being installed (then close) or restart it. */
        void Watch()
        {
            if (!server.Ours || !server.Exited || quitting) return;
            if (File.Exists(Path.Combine(Program.UpdateDir, "swap.pending")))
            {
                Program.Log("server closed for an update: handing over to swap.ps1");
                StartSwap();
                Quit(false);
                return;
            }
            if ((DateTime.Now - firstRestart).TotalMinutes > 3) { restarts = 0; firstRestart = DateTime.Now; }
            if (++restarts > 4)
            {
                watchdog.Stop();
                ShowMessage("Tether stopped", "The server keeps stopping. The log says:\n\n" + server.LogTail(), true);
                return;
            }
            Program.Log("server exited; restarting");
            ready = false;
            ShowMessage("Restarting Tether…", "", false);
            StartServer();
        }

        /** Starts swap.ps1 too, in case the server's own launch of it failed (it runs only once either way). */
        static void StartSwap()
        {
            try
            {
                var d = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                    File.ReadAllText(Path.Combine(Program.UpdateDir, "swap.pending"), Encoding.UTF8));
                string script = Path.Combine(Program.UpdateDir, "swap.ps1");
                if (!File.Exists(script) || !d.ContainsKey("src") || !d.ContainsKey("dest")) return;
                var psi = new ProcessStartInfo("powershell.exe",
                    "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"" + script + "\" -ServerPid " + Convert.ToInt32(d["pid"])
                    + " -Src \"" + d["src"] + "\" -Dest \"" + d["dest"] + "\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = Program.UpdateDir;
                Process.Start(psi);
            }
            catch (Exception ex) { Program.Log("couldn't start swap.ps1: " + ex.Message); }
        }

        void ShowMessage(string title, string detail, bool retry)
        {
            string esc = System.Net.WebUtility.HtmlEncode(detail ?? "");
            string html = "<!doctype html><meta charset=utf-8><style>body{margin:0;height:100vh;display:grid;place-items:center;background:#070b12;color:#e8f1ff;font:16px system-ui,Segoe UI,sans-serif}"
                + ".b{max-width:640px;padding:24px;text-align:center}.s{width:34px;height:34px;border-radius:50%;border:4px solid #38d6ff33;border-top-color:#38d6ff;animation:r .9s linear infinite;margin:0 auto 18px}"
                + "@keyframes r{to{transform:rotate(360deg)}}pre{text-align:left;white-space:pre-wrap;background:#0e1522;border:1px solid #1d2a3d;border-radius:12px;padding:12px;color:#8da3bf;font-size:12px;max-height:50vh;overflow:auto}"
                + "a{color:#38d6ff}</style><div class=b>" + (retry ? "" : "<div class=s></div>") + "<h2>" + System.Net.WebUtility.HtmlEncode(title) + "</h2>"
                + (esc.Length > 0 ? "<pre>" + esc + "</pre>" : "")
                + (retry ? "<p>Use the tray icon's <b>Restart Tether</b> to try again.</p>" : "") + "</div>";
            try { web.CoreWebView2.NavigateToString(html); } catch (Exception) { }
        }

        void BuildTray()
        {
            var menu = new ContextMenuStrip();
            menu.Items.Add("Open Tether", null, (s, e) => ShowMain());
            menu.Items.Add("Talk to Nova", null, (s, e) => { if (ready) Task.Run(() => server.Post("/api/summon")); });
            menu.Items.Add(new ToolStripSeparator());
            startupItem = new ToolStripMenuItem("Start with Windows", null, (s, e) => SetStartup(!startupItem.Checked));
            startupItem.Checked = StartupOn();
            menu.Items.Add(startupItem);
            menu.Items.Add("Restart Tether", null, (s, e) => Restart());
            menu.Items.Add("Open data folder", null, (s, e) => OpenExternal(Program.DataDir));
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Quit Tether", null, (s, e) => Quit(true));
            tray.ContextMenuStrip = menu;
            tray.Icon = Icon ?? SystemIcons.Application;
            tray.Text = "Tether";
            tray.Visible = true;
            tray.MouseClick += (s, e) => { if (e.Button == MouseButtons.Left) ShowMain(); };
            tray.BalloonTipClicked += (s, e) => ShowMain();
        }

        void ShowMain()
        {
            if (!Visible) Show();
            if (WindowState == FormWindowState.Minimized) WindowState = Settings.GetBool("max", false) ? FormWindowState.Maximized : FormWindowState.Normal;
            Activate();
            BringToFront();
        }

        void Restart()
        {
            watchdog.Stop();
            ready = false;
            ShowMessage("Restarting Tether…", "", false);
            Task.Run(() =>
            {
                if (server.Ours) server.Stop();
                BeginInvoke(new Action(() => { restarts = 0; StartServer(); }));
            });
        }

        void Quit(bool stopServer)
        {
            quitting = true;
            watchdog.Stop();
            SaveBounds();
            tray.Visible = false;
            if (stopServer && server.Ours && !server.Attached) server.Stop();
            Application.Exit();
        }

        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            int on = 1;   // dark title bar to match the app
            try { DwmSetWindowAttribute(Handle, 20, ref on, 4); } catch (Exception) { }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            SaveBounds();
            if (!quitting && e.CloseReason == CloseReason.UserClosing)
            {
                e.Cancel = true;   // keep running in the tray: Nova, clipboard sync and Claude alerts keep working
                Hide();
                return;
            }
            if (!quitting) { quitting = true; tray.Visible = false; if (server.Ours) server.Stop(); }
            base.OnFormClosing(e);
        }

        void SaveBounds()
        {
            if (!IsHandleCreated) return;
            Settings.Set("max", WindowState == FormWindowState.Maximized);
            var b = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            Settings.Set("x", b.X); Settings.Set("y", b.Y); Settings.Set("w", b.Width); Settings.Set("h", b.Height);
        }

        static bool StartupOn()
        {
            using (var k = Registry.CurrentUser.OpenSubKey(RunKey)) return k != null && k.GetValue("Tether") != null;
        }

        void SetStartup(bool on)
        {
            using (var k = Registry.CurrentUser.CreateSubKey(RunKey))
            {
                if (on) k.SetValue("Tether", "\"" + Application.ExecutablePath + "\" --hidden");
                else k.DeleteValue("Tether", false);
            }
            startupItem.Checked = StartupOn();
        }

        static void OpenExternal(string target)
        {
            try { Process.Start(new ProcessStartInfo(target) { UseShellExecute = true }); } catch (Exception) { }
        }
    }
}
