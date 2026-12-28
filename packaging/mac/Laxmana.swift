// Laxmana.app: starts the server inside this app, puts an icon in the menu bar and shows the page in a window of its own.
// It holds the private link in memory only. No other program's extensions can see or press anything in this window.
import AppKit
import WebKit

final class Launcher: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private let server = Process()
    private let input = Pipe()
    private let output = Pipe()
    private var item: NSStatusItem?
    private var openItem: NSMenuItem?
    private var window: NSWindow?
    private var page: WKWebView?
    private var words: NSTextField?  // in the middle of the window, while there is no page
    private var titles: NSKeyValueObservation?
    private var link: URL?
    private var problem: String?
    private var wanted = !CommandLine.arguments.contains("--background")
    private var ending = false
    private var line = Data()
    private let data = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Laxmana")

    func applicationDidFinishLaunching(_ note: Notification) {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let image = NSImage(contentsOfFile: Bundle.main.path(forResource: "menu", ofType: "png") ?? "") {
            image.size = NSSize(width: 18, height: 18)
            image.isTemplate = true
            image.accessibilityDescription = "Laxmana"
            item.button?.image = image
        } else {
            item.button?.title = "L"
        }
        item.button?.toolTip = "Laxmana is starting"
        let menu = NSMenu()
        menu.autoenablesItems = false
        let open = menu.addItem(withTitle: "Open Laxmana", action: #selector(show), keyEquivalent: "")
        open.target = self
        open.isEnabled = false
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Laxmana", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = menu
        (self.item, openItem) = (item, open)
        NSApp.mainMenu = mainMenu()
        if wanted { show() }  // at once, although the server needs a few seconds
        start()
    }

    /// Without these entries, Command+C, Command+V and Command+W would do nothing in the window.
    private func mainMenu() -> NSMenu {
        let bar = NSMenu()
        func add(_ title: String, _ entries: [(String, Selector, String)]) {
            let menu = NSMenu(title: title)
            for (name, action, key) in entries { menu.addItem(withTitle: name, action: action, keyEquivalent: key) }
            let top = NSMenuItem()
            top.submenu = menu
            bar.addItem(top)
        }
        add("Laxmana", [("Hide Laxmana", #selector(NSApplication.hide(_:)), "h"), ("Quit Laxmana", #selector(NSApplication.terminate(_:)), "q")])
        add("Edit", [("Undo", Selector(("undo:")), "z"), ("Redo", Selector(("redo:")), "Z"), ("Cut", #selector(NSText.cut(_:)), "x"),
                     ("Copy", #selector(NSText.copy(_:)), "c"), ("Paste", #selector(NSText.paste(_:)), "v"),
                     ("Select All", #selector(NSText.selectAll(_:)), "a")])
        add("Window", [("Close", #selector(NSWindow.performClose(_:)), "w"), ("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m")])
        return bar
    }

    /// Clicking the app again while it runs.
    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool {
        show()
        return false
    }

    private func start() {
        let inside = Bundle.main.resourceURL!
        try? FileManager.default.createDirectory(at: data, withIntermediateDirectories: true)
        server.executableURL = inside.appendingPathComponent("python/bin/python3")
        server.arguments = ["-E", "-s", "-B", "-X", "utf8", inside.appendingPathComponent("app/start.py").path,
                            "serve", "--launcher", "--data", data.path]
        server.currentDirectoryURL = data
        server.standardInput = input
        server.standardOutput = output
        output.fileHandleForReading.readabilityHandler = { handle in
            let new = handle.availableData
            if new.isEmpty { handle.readabilityHandler = nil }
            DispatchQueue.main.async { self.read(new) }
        }
        server.terminationHandler = { _ in
            // A moment later, so that its last words are read first.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.ended() }
        }
        do { try server.run() } catch {
            fail("It could not start: \(error.localizedDescription)\n\nPlease install Laxmana again.")
        }
    }

    private func read(_ new: Data) {
        line.append(new)
        while let end = line.firstIndex(of: 10) {
            let text = String(decoding: line[line.startIndex..<end], as: UTF8.self)
            line.removeSubrange(line.startIndex...end)
            if text.hasPrefix("LINK "), let url = URL(string: String(text.dropFirst(5))) {
                link = url
                openItem?.isEnabled = true
                item?.button?.toolTip = "Laxmana is running"
                if window != nil { load() } else if wanted { show() }
            } else if text.hasPrefix("ERROR ") {
                problem = String(text.dropFirst(6))
            } else if text.hasPrefix("WAITING ") {
                waiting(text != "WAITING 0")
            } else if text.hasPrefix("UPDATE ") {
                install(URL(fileURLWithPath: String(text.dropFirst(7))))
            }
        }
    }

    // MARK: The window

    @objc private func show() {
        wanted = true
        if window == nil { make() }
        NSApp.setActivationPolicy(.regular)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func load() {
        if let link { page?.load(URLRequest(url: link)) }
    }

    private func make() {
        let setup = WKWebViewConfiguration()
        setup.applicationNameForUserAgent = "Laxmana"
        let dark = NSColor(srgbRed: 6 / 255, green: 8 / 255, blue: 9 / 255, alpha: 1)  // the page's own background
        let page = WKWebView(frame: .zero, configuration: setup)
        page.navigationDelegate = self
        page.uiDelegate = self
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1240, height: 800),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "Laxmana"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = dark
        page.underPageBackgroundColor = dark
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 420, height: 480)
        window.contentView = page
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("Laxmana")
        // The title always starts with "Laxmana". That keeps the model's own tools away from this window.
        titles = page.observe(\.title) { [weak window] page, _ in window?.title = (page.title ?? "").hasPrefix("Laxmana") ? page.title! : "Laxmana" }
        (self.page, self.window) = (page, window)
        page.setValue(false, forKey: "drawsBackground")  // or it is white until the page is there
        let words = NSTextField(wrappingLabelWithString: "Starting Laxmana…")
        words.font = .systemFont(ofSize: 18, weight: .medium)
        words.textColor = .secondaryLabelColor
        words.alignment = .center
        words.translatesAutoresizingMaskIntoConstraints = false
        page.addSubview(words)
        NSLayoutConstraint.activate([words.centerXAnchor.constraint(equalTo: page.centerXAnchor), words.centerYAnchor.constraint(equalTo: page.centerYAnchor),
                                     words.widthAnchor.constraint(lessThanOrEqualTo: page.widthAnchor, constant: -60)])
        self.words = words
        load()
    }

    func webView(_ page: WKWebView, didFinish navigation: WKNavigation!) {
        words?.isHidden = true
    }

    /// Never an empty window without a word: it says what is wrong, and tries again by itself.
    func webView(_ page: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { failed(error) }
    func webView(_ page: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { failed(error) }

    private func failed(_ error: Error) {
        if (error as NSError).code == NSURLErrorCancelled || ending { return }
        words?.stringValue = "Laxmana's page does not open:\n\(error.localizedDescription)\n\nTrying again…"
        words?.isHidden = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { self.load() }
    }

    /// Closing only hides it. Laxmana goes on in the menu bar.
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        NSApp.setActivationPolicy(.accessory)
        return false
    }

    private func waiting(_ yes: Bool) {
        item?.button?.contentTintColor = yes ? .systemOrange : nil
        item?.button?.toolTip = yes ? "Laxmana needs your answer" : "Laxmana is running"
        guard yes, !(window?.isKeyWindow ?? false) else { return }
        // It comes to the front, but does not take the keyboard: what you type in another app must never answer a request.
        if window == nil { make() }
        NSApp.setActivationPolicy(.regular)
        window?.orderFrontRegardless()
        NSApp.requestUserAttention(.criticalRequest)
    }

    private func isOurs(_ url: URL?) -> Bool {
        guard let url, let link else { return false }
        return url.scheme == link.scheme && url.host == link.host && url.port == link.port
    }

    private func openOutside(_ url: URL?) {
        if let url, ["https", "http"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
    }

    /// Only Laxmana's own page is ever shown here. Everything else opens in the browser.
    func webView(_ page: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if isOurs(action.request.url) && action.targetFrame?.isMainFrame ?? false { return decisionHandler(.allow) }
        if action.navigationType == .linkActivated { openOutside(action.request.url) }
        decisionHandler(.cancel)
    }

    func webView(_ page: WKWebView, createWebViewWith setup: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if !isOurs(action.request.url) { openOutside(action.request.url) }
        return nil
    }

    func webViewWebContentProcessDidTerminate(_ page: WKWebView) {
        load()
    }

    func webView(_ page: WKWebView, runJavaScriptConfirmPanelWithMessage text: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = text
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }

    func webView(_ page: WKWebView, runOpenPanelWith wants: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = wants.allowsMultipleSelection
        panel.begin { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    /// macOS itself asks once whether Laxmana may use the microphone.
    func webView(_ page: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        let ours = frame.isMainFrame && origin.host == link?.host && origin.port == link?.port ?? -1
        decisionHandler(ours && type == .microphone ? .grant : .deny)
    }

    // MARK: Updates

    /// The server fetched and checked a newer version, because you pressed the button. A small script puts it in the place of this
    /// one as soon as this one has ended, and starts it. If anything goes wrong before that, everything stays as it is.
    private func install(_ image: URL) {
        let app = Bundle.main.bundleURL
        guard !ending, image.path.hasPrefix(data.appendingPathComponent("updates").path + "/"), image.pathExtension == "dmg" else { return }
        guard FileManager.default.isWritableFile(atPath: app.deletingLastPathComponent().path), !app.path.contains("/AppTranslocation/") else {
            NSWorkspace.shared.open(image)
            return tell("Laxmana can't replace itself where it is now. Quit it, and drag the new one from the window that just opened into Applications.")
        }
        let script = """
        there=$(mktemp -d); new="$2.new"; old="$2.old"
        hdiutil attach -quiet -nobrowse -readonly -mountpoint "$there" "$1" || exit 1
        rm -rf "$new" "$old"; ditto "$there/Laxmana.app" "$new"; copied=$?
        hdiutil detach -quiet -force "$there"
        [ $copied = 0 ] && codesign --verify --deep --strict "$new" || { rm -rf "$new"; exit 1; }
        echo ready
        while kill -0 "$3" 2> /dev/null; do sleep 0.2; done
        mv "$2" "$old" && mv "$new" "$2" || { [ -e "$2" ] || mv "$old" "$2"; }
        rm -rf "$old" "$new"
        open "$2"
        """
        let helper = Process(), said = Pipe()
        helper.executableURL = URL(fileURLWithPath: "/bin/sh")
        helper.arguments = ["-c", script, "sh", image.path, app.path, String(ProcessInfo.processInfo.processIdentifier)]
        helper.standardOutput = said
        said.fileHandleForReading.readabilityHandler = { handle in
            let text = String(decoding: handle.availableData, as: UTF8.self)
            handle.readabilityHandler = nil
            guard text.hasPrefix("ready") else {
                return DispatchQueue.main.async { self.tell("The update did not work. Nothing was changed.") }
            }
            // Not through the main queue: quitting waits for the server to end, and that news arrives on the same queue. It would
            // stand behind this and never come.
            NSApp.performSelector(onMainThread: #selector(NSApplication.terminate(_:)), with: nil, waitUntilDone: false)
        }
        do { try helper.run() } catch { tell("The update could not start: \(error.localizedDescription)\n\nNothing was changed.") }
    }

    // MARK: The end

    private func ended() {
        if ending {
            NSApp.reply(toApplicationShouldTerminate: true)
        } else {
            fail(problem ?? "It stopped unexpectedly. What happened is in this file:\n\(data.appendingPathComponent("laxmana.log").path)")
        }
    }

    private func fail(_ why: String) {
        ending = true
        tell(why)
        exit(1)
    }

    private func tell(_ text: String) {
        let alert = NSAlert()
        alert.messageText = "Laxmana"
        alert.informativeText = text
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }

    /// Quit, sign out or shut down. The server finishes what it is saving, and ends.
    func applicationShouldTerminate(_ app: NSApplication) -> NSApplication.TerminateReply {
        guard server.isRunning, !ending else { return .terminateNow }
        ending = true
        try? input.fileHandleForWriting.close()
        DispatchQueue.main.asyncAfter(deadline: .now() + 8) { if self.server.isRunning { self.server.terminate() } }
        return .terminateLater
    }
}

let app = NSApplication.shared
let launcher = Launcher()
app.delegate = launcher
// Opened by a person, it is an app like any other, with an icon in the Dock. In the background it is only in the menu bar.
app.setActivationPolicy(CommandLine.arguments.contains("--background") ? .accessory : .regular)
signal(SIGPIPE, SIG_IGN)
app.run()
