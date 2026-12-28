// Reads and operates the controls of one window through Windows UI Automation, the interface screen readers use.
// Started by app_control.py, which sends one JSON request on standard input. Writes one JSON object per line.
// C# 5 only: Windows PowerShell 5.1 compiles this.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using System.Windows.Forms;

public static class LaxmanaUia {
  [DllImport("user32.dll")] static extern bool IsWindow(IntPtr h);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
  [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int t, uint flags);
  [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int index);
  [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Point p);
  [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint which);

  static IntPtr target; static uint targetPid;

  /// Puts the window above the others without giving it the keyboard.
  static void Raise() {
    if ((GetWindowLong(target, -20) & 8) != 0) return;  // already always on top
    SetWindowPos(target, new IntPtr(-1), 0, 0, 0, 0, 0x13);
    SetWindowPos(target, new IntPtr(-2), 0, 0, 0, 0, 0x13);
    Thread.Sleep(200);
  }

  static bool Covered(Point p) {
    var top = GetAncestor(WindowFromPoint(p), 2); uint pid;
    GetWindowThreadProcessId(top, out pid);
    return top != target && pid != targetPid;
  }

  static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 20000000 };
  static void Out(object o) { Console.Out.WriteLine(Json.Serialize(o)); Console.Out.Flush(); }
  static Dictionary<string, object> Map(params object[] kv) {
    var d = new Dictionary<string, object>();
    for (int i = 0; i < kv.Length; i += 2) d[(string)kv[i]] = kv[i + 1];
    return d;
  }

  class Item {
    public AutomationElement E; public string Name = "", Type = "", Id = ""; public bool Enabled, Off, Password;
    public object Value, Toggle, Selected, Expanded, ReadOnly;
  }

  static object Get(AutomationElement e, AutomationProperty p) {
    try { object v = e.GetCachedPropertyValue(p, true); return v == AutomationElement.NotSupported ? null : v; }
    catch { return null; }
  }

  static List<Item> Collect(AutomationElement root) {
    var ask = new CacheRequest();
    foreach (var p in new AutomationProperty[] { AutomationElement.NameProperty, AutomationElement.ControlTypeProperty,
        AutomationElement.AutomationIdProperty, AutomationElement.IsEnabledProperty, AutomationElement.IsOffscreenProperty,
        AutomationElement.IsPasswordProperty, ValuePattern.ValueProperty, ValuePattern.IsReadOnlyProperty,
        TogglePattern.ToggleStateProperty, SelectionItemPattern.IsSelectedProperty,
        ExpandCollapsePattern.ExpandCollapseStateProperty }) ask.Add(p);
    AutomationElementCollection all;
    using (ask.Activate()) all = root.FindAll(TreeScope.Descendants, System.Windows.Automation.Automation.ControlViewCondition);
    var list = new List<Item>();
    foreach (AutomationElement e in all) {
      var type = Get(e, AutomationElement.ControlTypeProperty) as ControlType;
      var i = new Item { E = e, Name = (Get(e, AutomationElement.NameProperty) as string) ?? "",
        Id = (Get(e, AutomationElement.AutomationIdProperty) as string) ?? "",
        Type = type == null ? "Custom" : type.ProgrammaticName.Replace("ControlType.", ""),
        Enabled = true.Equals(Get(e, AutomationElement.IsEnabledProperty)),
        Off = true.Equals(Get(e, AutomationElement.IsOffscreenProperty)) };
      // If the app doesn't say, treat a text field as a password box. Buttons and labels never say.
      object secret = Get(e, AutomationElement.IsPasswordProperty);
      i.Password = true.Equals(secret) || (i.Type == "Edit" && !false.Equals(secret));
      i.Toggle = Get(e, TogglePattern.ToggleStateProperty);
      i.Selected = Get(e, SelectionItemPattern.IsSelectedProperty);
      i.Expanded = Get(e, ExpandCollapsePattern.ExpandCollapseStateProperty);
      i.ReadOnly = Get(e, ValuePattern.IsReadOnlyProperty);
      if (!i.Password) i.Value = Get(e, ValuePattern.ValueProperty);
      list.Add(i);
    }
    return list;
  }

  static readonly HashSet<string> Shown = new HashSet<string>(("Button CheckBox ComboBox Edit Hyperlink ListItem MenuItem " +
    "RadioButton Slider Spinner SplitButton TabItem TreeItem Document DataItem Text HeaderItem").Split(' '));

  static Regex blocked;
  /// A browser can show two pages side by side, and then names the window after only one of them. So each page counts.
  /// The button that says yes counts too, whatever the page is called.
  static bool ShowsBlocked(List<Item> items) {
    return items.Any(i => i.Type == "Document" && blocked.IsMatch(i.Name) || i.Type == "Button" && i.Name.Trim().ToLowerInvariant() == "allow once");
  }
  const string OffLimits = "the window now shows something off limits";

  static string Cut(string s, int n) { return s.Length <= n ? s : s.Substring(0, n) + "..."; }

  static List<string> Describe(AutomationElement root) {
    var items = Collect(root);
    if (items.Count < 8) { Thread.Sleep(1000); items = Collect(root); }  // some windows build this on first request
    // Browsers, and apps made like them, first show only their own buttons. The page comes a moment after the first request.
    string kind = root.Current.ClassName;
    if (kind.StartsWith("Chrome_WidgetWin") || kind.StartsWith("Mozilla"))
      for (int tries = 0; tries < 5 && !items.Any(i => i.Type == "Document"); tries++) { Thread.Sleep(400); items = Collect(root); }
    if (ShowsBlocked(items)) throw new Exception(OffLimits);
    var lines = new List<string>();
    foreach (var i in items) {
      if (!Shown.Contains(i.Type) || (i.Name == "" && i.Id == "")) continue;
      if (lines.Count == 200) { lines.Add("(more controls not shown)"); break; }
      var s = new StringBuilder(i.Type + " " + Json.Serialize(Cut(i.Name, 200)));
      if (i.Id != "") s.Append(" id=" + Json.Serialize(i.Id));
      if (i.Password) s.Append(" [password box, hidden]");
      if (i.Toggle != null) s.Append(ToggleState.On.Equals(i.Toggle) ? " [on]" : ToggleState.Off.Equals(i.Toggle) ? " [off]" : " [partly on]");
      if (true.Equals(i.Selected)) s.Append(" [selected]");
      if (ExpandCollapseState.Expanded.Equals(i.Expanded)) s.Append(" [expanded]");
      if (ExpandCollapseState.Collapsed.Equals(i.Expanded)) s.Append(" [collapsed]");
      if (!i.Enabled) s.Append(" [disabled]");
      if (i.Off) s.Append(" [scrolled away or hidden]");
      string value = i.Value as string;
      if (i.Type == "Document" && !i.Password) {
        try { value = ((TextPattern)i.E.GetCurrentPattern(TextPattern.Pattern)).DocumentRange.GetText(3000); } catch { }
      }
      if (!string.IsNullOrEmpty(value) && value != i.Name) s.Append(" = " + Json.Serialize(Cut(value, i.Type == "Document" ? 3000 : 300)));
      lines.Add(s.ToString());
    }
    return lines;
  }

  /// Runs an action with a time limit: pressing a button that opens a dialog can block until the dialog closes.
  static string Timed(Action action, out bool slow) {
    string error = null;
    var t = new Thread(() => { try { action(); } catch (Exception e) { error = e.Message; } });
    t.IsBackground = true; t.Start();
    slow = !t.Join(5000);
    return slow ? null : error;
  }

  static T Pattern<T>(AutomationElement e, AutomationPattern p) where T : class {
    object o; return e.TryGetCurrentPattern(p, out o) ? o as T : null;
  }

  static string Act(string what, Item i, string text) {
    var e = i.E;
    if (what == "show") { Highlight(e, text); return null; }
    if (!i.Enabled) return "it is disabled";
    if (what == "set_text") {
      if (i.Password) return "it is a password box";
      var v = Pattern<ValuePattern>(e, ValuePattern.Pattern);
      if (v == null || v.Current.IsReadOnly) return "its text can't be set this way";
      v.SetValue(text); return null;
    }
    if (what == "turn_on" || what == "turn_off") {
      var t = Pattern<TogglePattern>(e, TogglePattern.Pattern);
      if (t == null) return "it is not a switch";
      var want = what == "turn_on" ? ToggleState.On : ToggleState.Off;
      for (int n = 0; n < 2 && t.Current.ToggleState != want; n++) t.Toggle();
      return t.Current.ToggleState == want ? null : "it did not change";
    }
    if (what == "expand" || what == "collapse") {
      var x = Pattern<ExpandCollapsePattern>(e, ExpandCollapsePattern.Pattern);
      if (x == null) return "it does not open or close";
      if (what == "expand") x.Expand(); else x.Collapse();
      return null;
    }
    var select = Pattern<SelectionItemPattern>(e, SelectionItemPattern.Pattern);
    if (what == "select") { if (select == null) return "it can't be selected"; select.Select(); return null; }
    var invoke = Pattern<InvokePattern>(e, InvokePattern.Pattern);
    if (invoke != null) { invoke.Invoke(); return null; }
    if (select != null) { select.Select(); return null; }
    return "it can't be clicked this way";
  }

  class Ring : Form {
    readonly string note; readonly Rectangle box;
    public Ring(Rectangle target, string text) {
      note = text; FormBorderStyle = FormBorderStyle.None; ShowInTaskbar = false; TopMost = true;
      StartPosition = FormStartPosition.Manual; BackColor = Color.Magenta; TransparencyKey = Color.Magenta;
      Font = new Font("Segoe UI", 12, FontStyle.Bold);
      int w = Math.Max(target.Width + 16, note == "" ? 0 : TextRenderer.MeasureText(note, Font).Width + 24);
      Bounds = new Rectangle(target.X - 8, target.Y - 8, w, target.Height + 16 + (note == "" ? 0 : 40));
      box = new Rectangle(3, 3, target.Width + 10, target.Height + 10);
      var stop = new System.Windows.Forms.Timer { Interval = 4000 }; stop.Tick += delegate { Close(); }; stop.Start();
    }
    protected override bool ShowWithoutActivation { get { return true; } }
    protected override CreateParams CreateParams {  // clicks pass through, never takes focus
      get { var p = base.CreateParams; p.ExStyle |= 0x20 | 0x80 | 0x80000 | 0x8 | 0x8000000; return p; }
    }
    protected override void OnPaint(PaintEventArgs a) {
      using (var pen = new Pen(Color.OrangeRed, 5)) a.Graphics.DrawRectangle(pen, box);
      if (note == "") return;
      var size = TextRenderer.MeasureText(note, Font);
      a.Graphics.FillRectangle(Brushes.OrangeRed, 0, box.Bottom + 6, size.Width + 16, 32);
      TextRenderer.DrawText(a.Graphics, note, Font, new Point(8, box.Bottom + 10), Color.White, Color.OrangeRed);
    }
  }

  static void Highlight(AutomationElement e, string note) {
    Raise();
    var r = e.Current.BoundingRectangle;
    if (r.IsEmpty || r.Width < 1 || r.Height < 1) throw new Exception("it is not visible on the screen");
    // Never point at whatever happens to be in front of it.
    if (Covered(new Point((int)(r.X + r.Width / 2), (int)(r.Y + r.Height / 2)))) throw new Exception("another window covers it");
    var t = new Thread(() => System.Windows.Forms.Application.Run(
      new Ring(new Rectangle((int)r.X, (int)r.Y, (int)r.Width, (int)r.Height), note)));
    t.SetApartmentState(ApartmentState.STA); t.IsBackground = true; t.Start(); t.Join(4600);
  }

  public static void Run(string request) {
    SetProcessDPIAware();
    var ask = Json.Deserialize<Dictionary<string, object>>(request);
    var window = new IntPtr(Convert.ToInt64(ask["handle"]));
    uint wantPid = Convert.ToUInt32(ask["pid"]);
    target = window; targetPid = wantPid;
    blocked = new Regex((string)ask["blocked_title"], RegexOptions.IgnoreCase);
    Func<string> windowProblem = () => {
      uint pid; GetWindowThreadProcessId(window, out pid);
      if (!IsWindow(window) || pid != wantPid) return "the window was closed";
      var title = new StringBuilder(512); GetWindowText(window, title, 512);
      return blocked.IsMatch(title.ToString()) ? OffLimits : null;
    };

    GetAsyncKeyState(0x1B);  // forget an Esc pressed before this started
    int number = 0;
    foreach (Dictionary<string, object> step in (ArrayList)ask["steps"]) {
      number++;
      Func<string, string> field = k => step.ContainsKey(k) ? (string)step[k] : "";
      string problem = windowProblem();
      if (problem == null && GetAsyncKeyState(0x1B) != 0) problem = "you pressed Esc";
      if (problem != null) { Out(Map("step", number, "error", problem)); break; }
      List<Item> found = null;
      for (int tries = 0; tries < 10; tries++) {  // the last step may still be changing the window
        var all = Collect(AutomationElement.FromHandle(window));
        if (ShowsBlocked(all)) { problem = OffLimits; break; }
        found = all.Where(i => i.Name == field("name") && i.Type == field("type")
          && (!step.ContainsKey("id") || i.Id == field("id"))).ToList();
        if (found.Count > 0) break;
        Thread.Sleep(300);
      }
      if (problem != null) { Out(Map("step", number, "error", problem)); break; }
      if (found.Count != 1) {
        Out(Map("step", number, "error", found.Count == 0 ? "that control was not found" : found.Count + " controls match; add the id"));
        break;
      }
      bool slow; string result = null;
      string failure = Timed(() => { result = Act(field("do"), found[0], field("text")); }, out slow) ?? result;
      if (failure != null) { Out(Map("step", number, "error", failure)); break; }
      if (slow) { Out(Map("step", number, "done", true, "note", "started, but the app is still busy; it may have opened a dialog")); break; }
      Out(Map("step", number, "done", true));
      Thread.Sleep(150);
    }
    string end = windowProblem();
    if (end != null) { Out(Map("window_error", end)); return; }
    bool late; List<string> lines = null;
    string bad = Timed(() => { lines = Describe(AutomationElement.FromHandle(window)); }, out late);
    if (lines == null) Out(Map("window_error", bad ?? "the app is busy and could not be read"));
    else Out(Map("controls", lines));
  }
}
