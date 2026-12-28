"""Reading and using controls in other windows. The real tests only touch a small window they start themselves."""

import asyncio
import json
import subprocess
import threading
import time
import uuid

import pytest

from laxmana import app_control, executor, gate
from laxmana.app_control import Window
from laxmana.config import Settings
from laxmana.paths import Blocked
from laxmana.store import Store

STEP = {"do": "click", "type": "Button", "name": "Save"}


# Choosing the window

@pytest.fixture
def windows(monkeypatch):
    items = [Window(1, 10, "Notes - Editor", "editor.exe"), Window(2, 20, "Notes - Mail", "mail.exe"),
             Window(3, 30, "Laxmana - Google Chrome", "chrome.exe"), Window(4, 40, "training", "WindowsTerminal.exe"),
             Window(5, 50, "My vault", "KeePassXC.exe"), Window(6, 0, "Unknown program", "")]
    monkeypatch.setattr(app_control, "open_windows", lambda: items)
    monkeypatch.setattr(executor, "OS", "Windows")
    return items


@pytest.mark.parametrize("wanted,why", [
    ("laxmana", "off limits"), ("training", "off limits"), ("my vault", "off limits"), ("unknown", "off limits"),
    ("notes", "2 windows match"), ("missing", "no open window"), (" a ", "3 letters")])
def test_unsafe_or_unclear_windows_are_refused(windows, wanted, why):
    with pytest.raises(Blocked, match=why):
        app_control.find_window(wanted)


def test_off_limits_windows_are_refused_before_asking(windows, tmp_path):
    events, store = [], Store(tmp_path / "t.db")
    g = gate.Gate(Settings(data_dir=tmp_path), store, events.append)
    for tool, extra in (("read_window", {}), ("do_steps", {"steps": [STEP]}), ("type_text", {"text": "x"}),
                        ("press_key", {"keys": "ctrl+c"})):
        r = asyncio.run(g.dispatch("s", tool, {"window": "training", **extra}))
        assert "off limits" in r["error"]
    assert events == []
    store.close()


def test_listing_leaves_out_off_limits_windows(windows):
    assert app_control.list_windows({}, None, None)["windows"] == ["Notes - Editor (editor.exe)", "Notes - Mail (mail.exe)"]


def test_window_must_still_be_the_approved_one(monkeypatch):
    args = {"window title": "A", "window id": "1:10"}
    for now in (Window(1, 11, "A", "a.exe"), Window(1, 10, "B", "a.exe"), Window(1, 10, "A", "cmd.exe")):
        monkeypatch.setattr(app_control, "_describe", lambda handle, now=now: now)
        with pytest.raises(Blocked):
            app_control.recheck(args)


# Steps

@pytest.mark.parametrize("steps", [
    [], [STEP] * 11, "x", [{**STEP, "do": "run"}], [{**STEP, "extra": "1"}], [{**STEP, "text": "x"}], [{**STEP, "name": 5}],
    [{**STEP, "name": ""}], [{"do": "set_text", "type": "Edit", "name": "A"}], [{**STEP, "do": "show", "text": "x" * 81}]])
def test_bad_steps_are_refused(steps):
    with pytest.raises(Blocked):
        app_control.parse_steps(json.dumps(steps))


def test_a_check_box_is_never_just_clicked(windows, tmp_path):
    """A click could flip it the wrong way, and most apps don't allow it, so the user would be asked for nothing."""
    events, store = [], Store(tmp_path / "t.db")
    g = gate.Gate(Settings(data_dir=tmp_path, approval_seconds=0.3), store, events.append)
    steps = [STEP, {"do": "click", "type": "CheckBox", "name": "Urgent"}]
    r = asyncio.run(g.dispatch("s", "do_steps", {"window": "editor", "steps": steps}))
    assert not r["ok"] and "step 2" in r["error"] and "turn_on or turn_off" in r["error"] and events == []
    store.close()


def test_a_name_cannot_fake_another_step():
    text = app_control.plain_steps([{**STEP, "name": 'OK"\n2. Click Button "Safe'}, {**STEP, "id": "7"}])
    assert text.count("\n") == 1 and text.endswith('2. Click Button "Save" (id "7")')


def test_user_sees_every_step_and_the_exact_window(windows, tmp_path):
    store = Store(tmp_path / "t.db")
    g = gate.Gate(Settings(data_dir=tmp_path, approval_seconds=0.3), store, lambda e: None)
    steps = [{"do": "set_text", "type": "Edit", "name": "To", "text": "a\u202eb"}, STEP]

    async def go():
        task = asyncio.create_task(g.dispatch("s", "do_steps", {"window": "editor", "steps": steps}))
        while not g.pending():
            await asyncio.sleep(0.01)
        shown = g.pending()[0]["args"]
        assert not (await task)["ok"]
        return shown
    shown = asyncio.run(go())
    assert shown["will do"] == '1. Replace the text in Edit "To" with "a<U+202E>b"\n2. Click Button "Save"'
    assert (shown["window title"], shown["program"]) == ("Notes - Editor", "editor.exe")
    assert list(shown)[0] == "will do" and not {"steps", "window", "window id"} & set(shown)
    store.close()


# A real window

FORM = r"""
Add-Type -ReferencedAssemblies System.Windows.Forms,System.Drawing -TypeDefinition @'
using System; using System.Drawing; using System.Windows.Forms;
// Drops real mouse clicks. Clicks made through UI Automation don't come this way, so they still work.
public class NoMouse : IMessageFilter { public bool PreFilterMessage(ref Message m) { return m.Msg >= 0x201 && m.Msg <= 0x209; } }
public class F : Form {
  protected override bool ShowWithoutActivation { get { return true; } }
  // Real mouse clicks pass through to whatever is behind, so someone using the computer can't disturb the test.
  protected override CreateParams CreateParams { get { var p = base.CreateParams; p.ExStyle |= 0x80000 | 0x20 | 0x8000000; return p; } }
  int y = 5; int n = 0;
  T Add<T>(T c, string name, string text) where T : Control {
    c.Name = name; c.AccessibleName = name; c.Text = text; c.SetBounds(5, y, 200, 24); y += 28; Controls.Add(c); return c; }
  public F(string title) {
    Opacity = 0.99; Text = title; StartPosition = FormStartPosition.Manual; SetBounds(20, 20, 260, 460);
    Add(new TextBox(), "Subject", "old"); Add(new CheckBox(), "Urgent", "Urgent");
    var status = Add(new TextBox(), "Status", "nothing"); status.ReadOnly = true;
    Add(new Button(), "Send", "Send").Click += delegate { n++; status.Text = "sent " + n; };
    var p = Add(new TextBox(), "Secret", "hunter2value"); p.UseSystemPasswordChar = true;
    Add(new Button(), "Same", "Same").Name = "one"; Add(new Button(), "Same", "Same").Name = "two";
    Add(new Button(), "Ask", "Ask").Click += delegate { MessageBox.Show(this, "sure?", "Question"); };
    var size = Add(new ComboBox(), "Size", ""); size.DropDownStyle = ComboBoxStyle.DropDownList;
    size.Items.AddRange(new object[] { "Small", "Large" }); size.SelectedIndex = 0;
    Add(new Button(), "Rename", "Rename").Click += delegate { Text = "Laxmana"; };
    Add(new Button(), "Split", "Split").Click += delegate { Add(new RichTextBox(), "Laxmana: your answer is needed", "some text"); };
    Add(new Button(), "Request", "Request").Click += delegate { Add(new Button(), "Allow once", "Allow once"); };
  } }
'@
[Windows.Forms.Application]::AddMessageFilter((New-Object NoMouse))
[Windows.Forms.Application]::Run((New-Object F 'TITLE'))
"""
real = pytest.mark.skipif(executor.OS != "Windows", reason="Windows only")


@pytest.fixture
def form(monkeypatch, request):
    # Windows can't tell whether a click-through window is covered, so the tests that point at things use a normal one.
    source = FORM.replace(" | 0x20", "") if "show" in request.node.name or "stop_works" in request.node.name else FORM
    # The test window runs inside PowerShell, which is normally off limits.
    monkeypatch.setattr(app_control, "OFF_LIMITS", app_control.re.compile("cmd"))
    title = f"Test window {uuid.uuid4().hex[:8]}"
    proc = subprocess.Popen(executor.shell_argv("Windows", source.replace("TITLE", title)), creationflags=subprocess.CREATE_NO_WINDOW,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            if any(w.title == title for w in app_control.open_windows()):
                break
            assert proc.poll() is None, "the test window did not start"
            time.sleep(0.2)
        args = {"window": title, **app_control.prepare_window({"window": title})}
        yield lambda *steps, cancel=None: app_control.do_steps(
            {**args, "steps": json.dumps(steps)}, None, cancel or threading.Event()) if steps else app_control.read_window(
            args, None, threading.Event())
    finally:
        proc.kill()
        proc.wait()


def step(do, kind, name, **more):
    return {"do": do, "type": kind, "name": name, **more}


@real
def test_real_window_read_and_used(form):
    r = form()
    assert r["ok"] and 'Edit "Subject"' in r["controls"] and 'CheckBox "Urgent"' in r["controls"], r
    hidden = [line for line in r["controls"].splitlines() if "password box, hidden" in line]
    assert "hunter2" not in json.dumps(r) and len(hidden) == 1 and hidden[0].startswith('Edit "Secret"'), r
    r = form(step("set_text", "Edit", "Subject", text="Hé \"x\" నమ"), step("turn_on", "CheckBox", "Urgent"), step("click", "Button", "Send"))
    assert r["ok"] and r["steps_done"] == "3 of 3", r
    assert '= "sent 1"' in r["controls"] and "Hé" in r["controls"] and "నమ" in r["controls"] and "[on]" in r["controls"]
    r = form(step("turn_on", "CheckBox", "Urgent"))  # already on, so it must stay on
    assert r["ok"] and "[on]" in r["controls"], r


@real
def test_real_window_lists_and_switches(form):
    r = form(step("turn_on", "CheckBox", "Urgent"), step("turn_off", "CheckBox", "Urgent"), step("expand", "ComboBox", "Size"),
             step("select", "ListItem", "Large"), step("collapse", "ComboBox", "Size"))
    assert r["ok"] and 'CheckBox "Urgent" id="Urgent" [off]' in r["controls"], r
    assert 'ListItem "Large" [selected]' in r["controls"], r


@real
def test_real_window_show_refuses_when_covered(form):
    cover = subprocess.Popen(executor.shell_argv("Windows", "Add-Type -AssemblyName System.Windows.Forms;$f=New-Object Windows.Forms.Form;"
        "$f.Text='Test cover';$f.StartPosition='Manual';$f.SetBounds(0,0,500,500);$f.TopMost=$true;[Windows.Forms.Application]::Run($f)"),
        creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        while not any(w.title == "Test cover" for w in app_control.open_windows()):
            assert cover.poll() is None
            time.sleep(0.2)
        r = form(step("show", "Button", "Send", text="Click here"))
        assert not r["ok"] and "another window covers it" in r["error"], r
    finally:
        cover.kill()
        cover.wait()


@real
def test_real_window_show_draws_a_ring(form, tmp_path):
    result, picture = {}, tmp_path / "ring.png"
    worker = threading.Thread(target=lambda: result.update(form(step("show", "Button", "Send", text="Click here"))))
    worker.start()
    orange = 0
    while worker.is_alive() and orange < 50:
        r = executor._run(executor.shell_argv("Windows", "Add-Type -AssemblyName System.Drawing;$b=New-Object Drawing.Bitmap 500,400;"
            "$g=[Drawing.Graphics]::FromImage($b);$g.CopyFromScreen(0,0,0,0,$b.Size);$n=0;"
            "for($y=60;$y -lt 400;$y+=4){for($x=0;$x -lt 500;$x+=4){$c=$b.GetPixel($x,$y);"
            f"if($c.R -eq 255 -and $c.G -eq 69 -and $c.B -eq 0){{$n++}}}}}};$b.Save('{picture}');$n"), 20, threading.Event())
        orange = int(r["stdout"] or 0)
    worker.join()
    front = app_control.front_window()
    assert front is None or "Test window" not in front.title  # it was raised but did not take the keyboard
    assert result["ok"] and orange >= 50, (result, orange)


@real
def test_real_window_stops_at_the_first_problem(form):
    send = step("click", "Button", "Send")
    for bad, why in ((step("click", "Button", "Same"), "2 controls match"), (step("click", "Button", "Nope"), "not found"),
                     (step("set_text", "Edit", "Secret", text="x"), "password"), (step("set_text", "Edit", "Status", text="x"), "can't be set")):
        r = form(bad, send)
        assert not r["ok"] and why in r["error"] and r["steps_done"] == "0 of 2" and '"nothing"' in r["controls"], r


@real
def test_real_window_dialog_and_forbidden_title(form):
    r = form(step("click", "Button", "Rename"), step("click", "Button", "Send"))
    assert not r["ok"] and "off limits" in r["error"] and "controls" not in r, r


@real
@pytest.mark.parametrize("opens, then", [("Split", "Send"), ("Request", "Allow once")])
def test_real_window_with_laxmanas_page_next_to_another_one(form, opens, then):
    """Some browsers show two pages side by side. The window's title is then only one of them."""
    r = form(step("click", "Button", opens), step("click", "Button", then))
    assert r["steps_done"] == "1 of 2" and "off limits" in r["error"] and "controls" not in r, r
    r = form()
    assert not r["ok"] and "off limits" in json.dumps(r) and "some text" not in json.dumps(r) and "Allow once" not in json.dumps(r), r


@real
def test_real_browser_page_is_there_at_the_first_look():
    """Also checks what the rule about two pages in one window relies on: a browser names each page after its title."""
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    title = f"Dosa prices {uuid.uuid4().hex[:8]}"
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=False, args=["--disable-gpu", "--window-size=500,400", "--window-position=20,20"])
        try:
            page = browser.new_page()
            page.set_content(f"<!doctype html><title>{title}</title><h1>Today</h1><button>Next</button>")
            for _ in range(50):
                if any(title in w.title for w in app_control.open_windows()):
                    break
                time.sleep(0.2)
            args = {"window": title, **app_control.prepare_window({"window": title})}
            r = app_control.read_window(args, None, threading.Event())
            assert r["ok"] and f'Document "{title}"' in r["controls"] and 'Button "Next"' in r["controls"], r
            page.evaluate("document.querySelector('button').textContent = 'Allow once'")
            time.sleep(1)
            r = app_control.read_window(args, None, threading.Event())
            assert not r["ok"] and "off limits" in json.dumps(r) and "Next" not in json.dumps(r), r
        finally:
            browser.close()


@real
def test_real_window_button_that_opens_a_dialog(form):
    r = form(step("click", "Button", "Ask"))
    assert r["new_windows"] == ["Question"], r


@real
def test_real_window_stop_works_between_steps(form):
    cancel = threading.Event()
    threading.Timer(4, cancel.set).start()
    r = form(step("show", "Button", "Send", text="here"), step("show", "Button", "Send"), step("click", "Button", "Send"), cancel=cancel)
    assert not r["ok"] and "stopped by user" in r["error"], r
    assert '"nothing"' in form()["controls"]
