// Caroline's macOS shell (App.xaml.cs).
import AppKit
import ServiceManagement

let arguments = CommandLine.arguments
// The program that removes this app (RoCat's import of a standalone Caroline) asks it to take back its login item, which only
// the app itself can do, and to quit at once. Info.plist names this argument (CarolineUnregisterLoginItem).
if arguments.contains("--unregister-login-item") {
    do {
        try SMAppService.mainApp.unregister()
    } catch {
        FileHandle.standardError.write("login item: \(error)\n".data(using: .utf8)!)
    }
    UserDefaults.standard.removeObject(forKey: "loginItemRegistered")
    exit(0)
}
if let at = arguments.firstIndex(of: "--watchdog"), arguments.count > at + 2, let pid = pid_t(arguments[at + 1]) {
    runWatchdog(pid: pid, failures: Int(arguments[at + 2]) ?? 0)
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private let settings = SettingsStore()
    private let supervisor = Supervisor()
    private var pageServer: HttpServer?
    private var controlServer: HttpServer?
    private var tray: Tray!
    private var main: MainWindowController!
    private let wizard = Wizard()
    private var updates: UpdateChecker!
    private var watchdog: WatchdogLink!
    private var healthTimer: Timer?
    private var signals: [DispatchSourceSignal] = []
    private var gaveUpShown = false
    private var wizardPending = true

    func applicationDidFinishLaunching(_ notification: Notification) {
        let restarted = arguments.firstIndex(of: "--restarted")
        Log.write("Caroline \(Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "dev") starting, root=\(Paths.root.path)")
        CrashJournal.started()
        NSApp.mainMenu = makeMainMenu()
        watchdog = WatchdogLink(failures: restarted.flatMap { arguments.count > $0 + 1 ? Int(arguments[$0 + 1]) : nil } ?? 0)
        watchdog.start()
        for number in [SIGTERM, SIGINT] {
            signal(number, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: number, queue: .main)
            source.setEventHandler { NSApp.terminate(nil) }
            source.resume()
            signals.append(source)
        }
        pageServer = PageServer.start()
        tray = Tray()
        main = MainWindowController(settings: settings)
        tray.onOpen = { [weak self] in self?.main.showAndActivate() }
        tray.onExit = { NSApp.terminate(nil) }
        main.wizardFirst = { [weak self] in
            guard let self, self.wizardPending else { return false }
            return await self.wizard.showIfNeeded()
        }
        startControlServer()
        HotKeys.register(id: 1, modifiers: settings.value.HotkeyModifiers, virtualKey: settings.value.HotkeyVirtualKey) { [weak self] in
            MainActor.assumeIsolated { self?.main.toggleVisibility() }
        }
        HotKeys.register(id: 2, modifiers: 2 | 4, virtualKey: 0x43) { [weak self] in
            MainActor.assumeIsolated { self?.main.toggleVoiceRecording() }
        }
        registerLoginItemOnce()
        updates = UpdateChecker(tray: tray)
        if restarted != nil { tray.notify(CrashJournal.lastCrashNotice()) }
        if !supervisor.start() { showAlert("Caroline", "Caroline's runtime is missing or damaged. Please install Caroline again.") }

        Task { @MainActor in
            let splash = SplashWindow()
            splash.show()
            await splash.waitForBackend()
            // Nothing of the chat starts until the wizard is done.
            if await wizard.showIfNeeded() { await wizard.waitUntilClosed() }
            wizardPending = false
            main.showAndActivate()
            updates.start()
            startHealthPoll()
        }
    }

    private func startHealthPoll() {
        healthTimer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, !self.gaveUpShown else { return }
                let status = await Http.object("http://127.0.0.1:\(Ports.supervisor)/status")
                if status?["gaveUp"] as? Bool == true {
                    self.gaveUpShown = true
                    self.main.showError("Caroline's backend keeps failing to start. See the log: \(Paths.log.path)")
                }
            }
        }
    }

    private func startControlServer() {
        controlServer = HttpServer(port: Ports.appControl, name: "app-control") { [weak self] _, path, headers, reply in
            let answer = { (status: Int, body: [String: Any]) in
                reply(status, "application/json", (try? JSONSerialization.data(withJSONObject: body)) ?? Data(), [:])
            }
            // A web page's request carries Origin: only programs on this machine may drive the app.
            guard HttpServer.isLocalHost(headers, port: Ports.appControl), headers["origin"] == nil else {
                return answer(403, ["error": "forbidden"])
            }
            Log.write("app-control: \(path)")
            switch path {
            case "/shutdown":
                answer(200, ["ok": true])
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { NSApp.terminate(nil) }
            case "/test_visual_mode":
                let id = "test-" + UUID().uuidString.prefix(8).lowercased()
                DispatchQueue.main.async { MainActor.assumeIsolated { self?.main.visualMode.start(id) } }
                answer(200, ["requestId": id])
            default:
                answer(404, ["error": "Unknown op: \(path)"])
            }
        }
    }

    /// Without an Edit menu, copy and paste do not work in the web views.
    private func makeMainMenu() -> NSMenu {
        let menuBar = NSMenu()
        func submenu(_ title: String, _ items: [(String, Selector, String)]) {
            let menu = NSMenu(title: title)
            for (name, action, key) in items { menu.addItem(NSMenuItem(title: name, action: action, keyEquivalent: key)) }
            let item = NSMenuItem()
            item.submenu = menu
            menuBar.addItem(item)
        }
        submenu("Caroline", [("Hide Caroline", #selector(NSApplication.hide(_:)), "h"), ("Quit Caroline", #selector(NSApplication.terminate(_:)), "q")])
        submenu("Edit", [("Undo", Selector(("undo:")), "z"), ("Redo", Selector(("redo:")), "Z"), ("Cut", #selector(NSText.cut(_:)), "x"),
                         ("Copy", #selector(NSText.copy(_:)), "c"), ("Paste", #selector(NSText.paste(_:)), "v"),
                         ("Select All", #selector(NSText.selectAll(_:)), "a")])
        submenu("Window", [("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"), ("Close", #selector(NSWindow.performClose(_:)), "w")])
        return menuBar
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        main.showAndActivate()
        return false
    }

    func applicationWillTerminate(_ notification: Notification) {
        Log.write("shutting down")
        main.saveGeometry()
        main.visualMode.shutdown()
        supervisor.stop()
        watchdog.cleanExit()
        CrashJournal.stopped()
        Log.flush()
    }
}

let application = NSApplication.shared
// One instance for a person: a lock held as long as the process lives. Children do not inherit it.
let lockDescriptor = open(Paths.data.appendingPathComponent("instance.lock").path, O_CREAT | O_RDWR | O_CLOEXEC, 0o600)
if lockDescriptor < 0 || flock(lockDescriptor, LOCK_EX | LOCK_NB) != 0 {
    application.setActivationPolicy(.accessory)
    MainActor.assumeIsolated { showAlert("Caroline", "Caroline is already running.") }
    exit(0)
}
NSSetUncaughtExceptionHandler { exception in
    Log.write("uncaught exception: \(exception.name.rawValue) \(exception.reason ?? "")\n\(exception.callStackSymbols.joined(separator: "\n"))")
    Log.flush()
}
let delegate = MainActor.assumeIsolated { AppDelegate() }
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
