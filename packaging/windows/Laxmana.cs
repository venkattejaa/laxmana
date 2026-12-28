// Laxmana.exe: starts the server that is installed next to it, puts an icon next to the clock and shows the page in a window of its
// own (PageWindow.cs). It holds the private link in memory only. A second start asks the first one to show the window again.
// C# 5 only: the compiler that comes with Windows builds this.
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.Versioning;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Win32;

[assembly: AssemblyTitle("Laxmana")]
[assembly: AssemblyProduct("Laxmana")]
[assembly: AssemblyDescription("A personal assistant that asks before every action")]
[assembly: AssemblyVersion("VERSION.0")]
[assembly: TargetFramework(".NETFramework,Version=v4.7.2")]

static class Program {
  const string Name = @"Local\Laxmana.Launcher";

  [STAThread]
  static int Main(string[] args) {
    bool quit = Array.IndexOf(args, "--quit") >= 0, background = Array.IndexOf(args, "--background") >= 0, first;
    using (var only = new Mutex(false, Name))
    using (var show = new EventWaitHandle(false, EventResetMode.AutoReset, Name + ".Show"))
    using (var stop = new EventWaitHandle(false, EventResetMode.AutoReset, Name + ".Stop")) {
      try { first = only.WaitOne(0); } catch (AbandonedMutexException) { first = true; }
      if (quit) {  // the installer does this before it replaces or removes files
        if (first) return 0;
        stop.Set();
        try { return only.WaitOne(20000) ? 0 : 1; } catch (AbandonedMutexException) { return 0; }
      }
      if (!first) { if (!background) show.Set(); return 0; }
      show.Reset(); stop.Reset();
      Application.EnableVisualStyles();
      Application.SetCompatibleTextRenderingDefault(false);
      using (var app = new Launcher(show, stop, background)) Application.Run(app);
      only.ReleaseMutex();
      return app_failed ? 1 : 0;
    }
  }
  internal static bool app_failed;
}

class Launcher : ApplicationContext {
  const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
  readonly string home = AppDomain.CurrentDomain.BaseDirectory;
  readonly string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Laxmana");
  readonly Control ui = new Control();
  readonly NotifyIcon icon = new NotifyIcon();
  readonly Process server = new Process();
  readonly MenuItem open, startup;
  PageWindow window;
  string link, problem;
  bool wanted, ending, inBrowser;

  public Launcher(EventWaitHandle show, EventWaitHandle stop, bool background) {
    ui.CreateControl();
    IntPtr made = ui.Handle;  // so that other threads can hand work to this one
    wanted = !background;

    open = new MenuItem("Open Laxmana", delegate { Open(); }) { DefaultItem = true, Enabled = false };
    startup = new MenuItem("Start when I sign in", delegate { ChangeStartup(); }) { Checked = StartsAtSignIn() };
    var quit = new MenuItem("Quit", delegate { Quit(); });
    icon.ContextMenu = new ContextMenu(new[] { open, startup, new MenuItem("-"), quit });
    icon.Icon = new Icon(Path.Combine(home, "Laxmana.ico"), SystemInformation.SmallIconSize);
    icon.Text = "Laxmana is starting";
    icon.MouseClick += delegate(object o, MouseEventArgs e) { if (e.Button == MouseButtons.Left) Open(); };
    icon.Visible = true;

    SystemEvents.SessionEnding += delegate { Later(Quit); };
    var wait = new Thread(delegate() {
      while (true) {
        int which;
        try { which = WaitHandle.WaitAny(new WaitHandle[] { show, stop }); } catch (ObjectDisposedException) { return; }
        if (which == 1) { Later(Quit); return; }
        Later(Open);
      }
    });
    wait.IsBackground = true;
    wait.Start();
    Later(Start);
    if (wanted) Later(delegate { if (HasWindow()) window.ComeForward(); });  // at once, although the server needs a few seconds
  }

  void Later(Action what) {
    try { ui.BeginInvoke(what); } catch (InvalidOperationException) { }  // already closing
  }

  void Start() {
    Directory.CreateDirectory(data);
    server.StartInfo = new ProcessStartInfo {
      FileName = Path.Combine(home, @"python\python.exe"),
      Arguments = "-E -s -B -X utf8 \"" + Path.Combine(home, @"app\start.py") + "\" serve --launcher --data \"" + data + "\"",
      WorkingDirectory = data, UseShellExecute = false, CreateNoWindow = true,
      RedirectStandardInput = true, RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8
    };
    server.EnableRaisingEvents = true;
    server.OutputDataReceived += delegate(object o, DataReceivedEventArgs e) {
      string line = e.Data;
      if (line == null) return;
      if (line.StartsWith("LINK ")) Later(delegate { Ready(line.Substring(5)); });
      if (line.StartsWith("ERROR ")) problem = line.Substring(6);
      if (line.StartsWith("WAITING ")) Later(delegate { Waiting(line != "WAITING 0"); });
      if (line.StartsWith("UPDATE ")) Later(delegate { Install(line.Substring(7)); });
    };
    try { server.Start(); } catch (Win32Exception e) { Fail("It could not start: " + e.Message + "\n\nPlease install Laxmana again."); return; }
    server.BeginOutputReadLine();
    var end = new Thread(delegate() { server.WaitForExit(); Later(Ended); });
    end.IsBackground = true;
    end.Start();
  }

  void Ready(string address) {
    link = address;
    open.Enabled = true;
    icon.Text = "Laxmana is running";
    if (window != null) window.Go(link); else if (wanted) Open();
  }

  void Open() {
    wanted = true;
    if (HasWindow()) { window.ComeForward(); return; }
    if (link == null) return;  // the browser opens as soon as it is ready
    try { Process.Start(link); } catch (Win32Exception) {
      MessageBox.Show("No browser could be started. Set a default browser in the Windows settings and try again.", "Laxmana");
    }
  }

  // Windows 11 always has WebView2, and Windows 10 nearly always. Without it, the page opens in the browser.
  bool HasWindow() {
    if (window != null || inBrowser) return window != null;
    try {
      CoreWebView2Environment.GetAvailableBrowserVersionString();
      window = new PageWindow(data, new Icon(Path.Combine(home, "Laxmana.ico")));
    } catch (Exception) { return !(inBrowser = true); }
    window.Useless += delegate {
      inBrowser = true;
      window.Dispose();
      window = null;
      if (wanted) Open();
    };
    if (link != null) window.Go(link);
    return true;
  }

  void Waiting(bool yes) {
    icon.Text = yes ? "Laxmana needs your answer" : "Laxmana is running";
    if (!yes) return;
    if (HasWindow()) window.AskForAttention();
    else icon.ShowBalloonTip(20000, "Laxmana needs your answer", "Open Laxmana to see what it wants to do.", ToolTipIcon.None);
  }

  // The server fetched and checked a newer version, because you pressed the button. The installer stops this one with --quit,
  // replaces it and starts the new one. If it can't start, everything stays as it is.
  void Install(string setup) {
    string from = Path.GetFullPath(Path.Combine(data, "updates")) + Path.DirectorySeparatorChar;
    if (ending || !Path.GetFullPath(setup).StartsWith(from, StringComparison.OrdinalIgnoreCase) || !setup.EndsWith(".exe")) return;
    try {
      Process.Start(new ProcessStartInfo(setup, "/SILENT /SP- /SUPPRESSMSGBOXES /NORESTART /UPDATE=yes") { UseShellExecute = false });
    } catch (Win32Exception e) {
      MessageBox.Show("The update could not start: " + e.Message + "\n\nNothing was changed.", "Laxmana");
    }
  }

  void Ended() {
    if (ending) return;
    Fail(problem ?? "It stopped unexpectedly. What happened is in this file:\n" + Path.Combine(data, "laxmana.log"));
  }

  void Fail(string why) {
    ending = Program.app_failed = true;
    icon.Visible = false;
    if (window != null) window.Dispose();
    MessageBox.Show(why, "Laxmana", MessageBoxButtons.OK, MessageBoxIcon.Warning);
    ExitThread();
  }

  void Quit() {
    if (ending) return;
    ending = true;
    icon.Visible = false;
    if (window != null) window.Dispose();
    try {
      server.StandardInput.Close();  // it finishes what it is saving, and ends
      if (!server.WaitForExit(8000)) server.Kill();
    } catch (InvalidOperationException) { } catch (Win32Exception) { }
    ExitThread();
  }

  static string Command { get { return "\"" + Application.ExecutablePath + "\" --background"; } }

  static bool StartsAtSignIn() {
    using (var key = Registry.CurrentUser.OpenSubKey(RunKey)) return key != null && Command.Equals(key.GetValue("Laxmana"));
  }

  void ChangeStartup() {
    using (var key = Registry.CurrentUser.CreateSubKey(RunKey)) {
      if (startup.Checked) key.DeleteValue("Laxmana", false); else key.SetValue("Laxmana", Command);
    }
    startup.Checked = StartsAtSignIn();
  }

  protected override void Dispose(bool all) {
    if (all) { icon.Dispose(); ui.Dispose(); server.Dispose(); }
    base.Dispose(all);
  }
}
