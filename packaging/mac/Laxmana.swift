// Laxmana.app: starts the server inside this app, puts an icon in the menu bar and opens the page.
// It holds the private link in memory only.
import AppKit

final class Launcher: NSObject, NSApplicationDelegate {
    private let server = Process()
    private let input = Pipe()
    private let output = Pipe()
    private var item: NSStatusItem?
    private var openItem: NSMenuItem?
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
        start()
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
                if wanted { show() }
            } else if text.hasPrefix("ERROR ") {
                problem = String(text.dropFirst(6))
            }
        }
    }

    @objc private func show() {
        wanted = true
        guard let link else { return }  // it opens as soon as it is ready
        if !NSWorkspace.shared.open(link) { tell("No browser could be started. Choose a default browser in System Settings and try again.") }
    }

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
app.setActivationPolicy(.accessory)
signal(SIGPIPE, SIG_IGN)
app.run()
