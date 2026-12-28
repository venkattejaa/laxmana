// Laxmana's page in a window of its own, drawn by WebView2, the part of Edge that Windows 11 brings along. No other program's
// extensions can see or press anything in it, and it shows nothing but this page. C# 5 only, like Laxmana.cs.
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

class PageWindow : Form {
  static readonly Color Dark = Color.FromArgb(6, 8, 9);  // the page's own background
  readonly WebView2 page = new WebView2();
  readonly Label words = new Label();  // while there is no page
  readonly string data;
  string link;
  bool ready, quietly;
  int crashes;
  public event EventHandler Useless;  // WebView2 does not work here

  public PageWindow(string data, Icon icon) {
    this.data = data;
    Text = "Laxmana";
    Icon = icon;
    BackColor = Dark;
    AutoScaleMode = AutoScaleMode.Dpi;
    MinimumSize = new Size(420, 480);
    Place();
    words.Dock = DockStyle.Fill;
    words.TextAlign = ContentAlignment.MiddleCenter;
    words.Font = new Font("Segoe UI", 13);
    words.ForeColor = Color.FromArgb(150, 156, 170);
    words.Text = "Starting Laxmana…";
    page.Dock = DockStyle.Fill;
    page.DefaultBackgroundColor = Dark;  // or it is white until the page is there
    page.Visible = false;
    Controls.Add(page);
    Controls.Add(words);
    page.CoreWebView2InitializationCompleted += Prepare;
    page.CreationProperties = new CoreWebView2CreationProperties { UserDataFolder = Path.Combine(data, "window") };
    IntPtr made = Handle;
    page.EnsureCoreWebView2Async(null);
  }

  void Prepare(object sender, CoreWebView2InitializationCompletedEventArgs e) {
    if (!e.IsSuccess) { GiveUp(); return; }
    var core = page.CoreWebView2;
    var s = core.Settings;
    s.UserAgent += " Laxmana";
    s.AreDevToolsEnabled = s.AreHostObjectsAllowed = s.IsWebMessageEnabled = s.IsStatusBarEnabled = false;
    s.IsBuiltInErrorPageEnabled = s.IsPasswordAutosaveEnabled = s.IsGeneralAutofillEnabled = false;
    // Only Laxmana's own page is ever shown here. Everything else opens in the browser.
    core.NavigationStarting += delegate(object o, CoreWebView2NavigationStartingEventArgs a) {
      if (IsOurs(a.Uri)) return;
      a.Cancel = true;
      if (a.IsUserInitiated) Outside(a.Uri);
    };
    core.FrameNavigationStarting += delegate(object o, CoreWebView2NavigationStartingEventArgs a) { a.Cancel = true; };
    core.NewWindowRequested += delegate(object o, CoreWebView2NewWindowRequestedEventArgs a) {
      a.Handled = true;
      if (a.IsUserInitiated && !IsOurs(a.Uri)) Outside(a.Uri);
    };
    core.PermissionRequested += delegate(object o, CoreWebView2PermissionRequestedEventArgs a) {
      // The page needs nothing but the microphone. WebView2 would ask about that itself, but on behalf of "127.0.0.1:47800".
      a.State = CoreWebView2PermissionState.Deny;
      a.SavesInProfile = false;  // or quitting while it asks would count as a no for ever
      if (a.PermissionKind != CoreWebView2PermissionKind.Microphone || !IsOurs(a.Uri)) return;
      var later = a.GetDeferral();
      BeginInvoke(new Action(delegate {  // a question inside this event would stop the page
        bool yes = MessageBox.Show(this, "May Laxmana use the microphone?\n\nIt only listens from when you press its button until you press it again. "
          + "What you say becomes text in the message box, and you read it before you send it.", "Laxmana",
          MessageBoxButtons.YesNo, MessageBoxIcon.Question) == DialogResult.Yes;
        if (yes) a.State = CoreWebView2PermissionState.Allow;
        a.SavesInProfile = yes;
        later.Complete();
      }));
    };
    // An app, not a browser: "Save as", "Print" and "Refresh" don't belong in its menu.
    core.ContextMenuRequested += delegate(object o, CoreWebView2ContextMenuRequestedEventArgs a) {
      if (a.ContextMenuTarget.IsEditable) return;
      for (int n = a.MenuItems.Count - 1; n >= 0; n--) {
        string name = a.MenuItems[n].Name;
        if (!name.StartsWith("copy") && name != "saveImageAs" && name != "selectAll") a.MenuItems.RemoveAt(n);
      }
      if (a.MenuItems.Count == 0) a.Handled = true;
    };
    // The title always starts with "Laxmana". That keeps the model's own tools away from this window.
    core.DocumentTitleChanged += delegate { Text = core.DocumentTitle.StartsWith("Laxmana") ? core.DocumentTitle : "Laxmana"; };
    core.NavigationCompleted += delegate(object o, CoreWebView2NavigationCompletedEventArgs a) { Arrived(a); };
    core.ProcessFailed += delegate(object o, CoreWebView2ProcessFailedEventArgs a) { Crashed(a.ProcessFailedKind); };
    ready = true;
    if (link != null) core.Navigate(link);
  }

  public void Go(string address) {
    link = address;
    if (ready) page.CoreWebView2.Navigate(link);
  }

  // Never an empty window without a word: it says what is wrong, and tries again by itself.
  void Arrived(CoreWebView2NavigationCompletedEventArgs a) {
    if (a.IsSuccess) {
      page.Visible = true;
      words.Visible = false;
      if (ActiveForm == this) page.Focus();
      return;
    }
    if (a.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
    words.Text = "Laxmana's page does not open (" + a.WebErrorStatus + ").\n\nTrying again…";
    words.Visible = true;
    page.Visible = false;
    var again = new Timer { Interval = 2000 };
    again.Tick += delegate {
      again.Dispose();
      if (!IsDisposed && ready) page.CoreWebView2.Navigate(link);
    };
    again.Start();
  }

  void Crashed(CoreWebView2ProcessFailedKind kind) {
    if (kind == CoreWebView2ProcessFailedKind.RenderProcessExited && ++crashes < 5) page.CoreWebView2.Navigate(link);
    if (kind == CoreWebView2ProcessFailedKind.BrowserProcessExited) GiveUp();
  }

  void GiveUp() {
    ready = false;
    BeginInvoke(new Action(delegate { if (Useless != null) Useless(this, EventArgs.Empty); }));
  }

  bool IsOurs(string address) {
    Uri a, b;
    return link != null && Uri.TryCreate(address, UriKind.Absolute, out a) && Uri.TryCreate(link, UriKind.Absolute, out b)
      && a.Scheme == b.Scheme && a.Host == b.Host && a.Port == b.Port;
  }

  static void Outside(string address) {
    Uri a;
    if (!Uri.TryCreate(address, UriKind.Absolute, out a) || (a.Scheme != "https" && a.Scheme != "http")) return;
    try { Process.Start(a.AbsoluteUri); } catch (Win32Exception) { }
  }

  public void ComeForward() {
    quietly = false;
    Show();
    if (WindowState == FormWindowState.Minimized) Native.ShowWindow(Handle, 9);  // as large as it was
    Activate();
    if (page.Visible) page.Focus();
  }

  // It comes to the front, but does not take the keyboard: what you type in another app must never answer a request.
  public void AskForAttention() {
    if (Visible && WindowState != FormWindowState.Minimized && ActiveForm == this) return;
    quietly = true;
    if (WindowState == FormWindowState.Minimized) Native.ShowWindow(Handle, 4);
    Show();
    Native.SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0, 0x13);  // to the front: no new size, no new place, not active
    Native.Flash(Handle);
  }

  protected override bool ShowWithoutActivation { get { return quietly; } }

  protected override void OnHandleCreated(EventArgs e) {
    base.OnHandleCreated(e);
    Native.DarkTitle(Handle, Dark);
  }

  // Closing only hides it. Laxmana goes on next to the clock.
  protected override void OnFormClosing(FormClosingEventArgs e) {
    Remember();
    if (e.CloseReason == CloseReason.UserClosing) { e.Cancel = true; Hide(); }
    base.OnFormClosing(e);
  }

  string Where { get { return Path.Combine(data, "window.txt"); } }

  void Place() {
    StartPosition = FormStartPosition.Manual;
    var screen = Screen.PrimaryScreen.WorkingArea;
    int width = Math.Min(1240 * DeviceDpi / 96, screen.Width * 9 / 10), height = Math.Min(800 * DeviceDpi / 96, screen.Height * 9 / 10);
    Bounds = new Rectangle(screen.X + (screen.Width - width) / 2, screen.Y + (screen.Height - height) / 2, width, height);
    try {
      var n = Array.ConvertAll(File.ReadAllText(Where).Trim().Split(' '), int.Parse);
      var was = new Rectangle(n[0], n[1], n[2], n[3]);
      var there = Rectangle.Intersect(Screen.FromRectangle(was).WorkingArea, was);
      if (there.Width >= 300 && there.Height >= 300) Bounds = was;  // or that screen is gone
      if (n[4] == 1) WindowState = FormWindowState.Maximized;
    } catch (Exception) { }  // the first time, or somebody changed the file
  }

  void Remember() {
    var b = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
    int large = WindowState == FormWindowState.Maximized ? 1 : 0;
    try { File.WriteAllText(Where, string.Join(" ", b.X, b.Y, b.Width, b.Height, large)); }
    catch (IOException) { } catch (UnauthorizedAccessException) { }
  }

  protected override void Dispose(bool all) {
    if (all && !IsDisposed) {
      Remember();
      page.Dispose();
      words.Dispose();
    }
    base.Dispose(all);
  }
}

static class Native {
  [StructLayout(LayoutKind.Sequential)]
  struct FlashInfo { public int Size; public IntPtr Window; public int Flags, Count, Timeout; }

  [DllImport("user32")] internal static extern bool ShowWindow(IntPtr window, int how);
  [DllImport("user32")] internal static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int width, int height, int flags);
  [DllImport("user32")] static extern bool FlashWindowEx(ref FlashInfo info);
  [DllImport("dwmapi")] static extern int DwmSetWindowAttribute(IntPtr window, int what, ref int value, int size);

  internal static void Flash(IntPtr window) {
    var info = new FlashInfo { Window = window, Flags = 14, Count = int.MaxValue };  // the button in the taskbar, until the window is used
    info.Size = Marshal.SizeOf(info);
    FlashWindowEx(ref info);
  }

  internal static void DarkTitle(IntPtr window, Color color) {
    int yes = 1, same = color.R | color.G << 8 | color.B << 16;
    DwmSetWindowAttribute(window, 20, ref yes, 4);
    DwmSetWindowAttribute(window, 35, ref same, 4);  // Windows 11 only
  }
}
