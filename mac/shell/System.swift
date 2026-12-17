// The menu-bar item and notifications (Native/TrayIconManager), global hot keys, the login item (Services/AutoStartService.cs)
// and the update checker (Services/UpdateChecker.cs).
import AppKit
import Carbon.HIToolbox
import ServiceManagement
import UserNotifications

@MainActor
final class Tray: NSObject, UNUserNotificationCenterDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let menu = NSMenu()
    private var updateItem: NSMenuItem?
    var onOpen: () -> Void = {}
    var onExit: () -> Void = {}
    private var onUpdate: () -> Void = {}

    override init() {
        super.init()
        if let image = NSImage(contentsOf: Paths.root.appendingPathComponent("MenuBar.png")) {
            image.size = NSSize(width: 18, height: 18)
            item.button?.image = image
        } else {
            item.button?.title = "C"
        }
        item.button?.toolTip = "Caroline"
        let open = NSMenuItem(title: "Open Caroline", action: #selector(openClicked), keyEquivalent: "")
        let exit = NSMenuItem(title: "Exit", action: #selector(exitClicked), keyEquivalent: "")
        open.target = self
        exit.target = self
        menu.addItem(open)
        menu.addItem(.separator())
        menu.addItem(exit)
        item.menu = menu
        UNUserNotificationCenter.current().delegate = self
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { granted, error in
            if !granted { Log.write("notifications are not allowed: \(error?.localizedDescription ?? "denied")") }
        }
    }

    @objc private func openClicked() { onOpen() }
    @objc private func exitClicked() { onExit() }
    @objc private func updateClicked() { onUpdate() }

    func showUpdate(_ version: String, _ action: @escaping () -> Void) {
        hideUpdate()
        onUpdate = action
        let update = NSMenuItem(title: "Update to \(version)", action: #selector(updateClicked), keyEquivalent: "")
        update.target = self
        menu.insertItem(update, at: 1)
        updateItem = update
    }

    func hideUpdate() {
        if let updateItem { menu.removeItem(updateItem) }
        updateItem = nil
    }

    func notify(_ text: String) {
        Log.write("notification: \(text)")
        let content = UNMutableNotificationContent()
        content.title = "Caroline"
        content.body = text
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler handler: @escaping (UNNotificationPresentationOptions) -> Void) {
        handler([.banner])
    }
}

/// Settings keep Windows virtual key codes (letters and digits are their ASCII codes).
private let keyCodes: [UInt32: Int] = [
    0x41: kVK_ANSI_A, 0x42: kVK_ANSI_B, 0x43: kVK_ANSI_C, 0x44: kVK_ANSI_D, 0x45: kVK_ANSI_E, 0x46: kVK_ANSI_F, 0x47: kVK_ANSI_G,
    0x48: kVK_ANSI_H, 0x49: kVK_ANSI_I, 0x4A: kVK_ANSI_J, 0x4B: kVK_ANSI_K, 0x4C: kVK_ANSI_L, 0x4D: kVK_ANSI_M, 0x4E: kVK_ANSI_N,
    0x4F: kVK_ANSI_O, 0x50: kVK_ANSI_P, 0x51: kVK_ANSI_Q, 0x52: kVK_ANSI_R, 0x53: kVK_ANSI_S, 0x54: kVK_ANSI_T, 0x55: kVK_ANSI_U,
    0x56: kVK_ANSI_V, 0x57: kVK_ANSI_W, 0x58: kVK_ANSI_X, 0x59: kVK_ANSI_Y, 0x5A: kVK_ANSI_Z, 0x30: kVK_ANSI_0, 0x31: kVK_ANSI_1,
    0x32: kVK_ANSI_2, 0x33: kVK_ANSI_3, 0x34: kVK_ANSI_4, 0x35: kVK_ANSI_5, 0x36: kVK_ANSI_6, 0x37: kVK_ANSI_7, 0x38: kVK_ANSI_8,
    0x39: kVK_ANSI_9, 0x20: kVK_Space,
]

private var hotKeyActions: [UInt32: () -> Void] = [:]

enum HotKeys {
    private static var installed = false

    static func register(id: UInt32, modifiers: UInt32, virtualKey: UInt32, action: @escaping () -> Void) {
        guard let code = keyCodes[virtualKey] else { Log.write("hotkey: unsupported key \(virtualKey)"); return }
        if !installed {
            installed = true
            var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
            InstallEventHandler(GetApplicationEventTarget(), { _, event, _ in
                var pressed = EventHotKeyID()
                GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                                  MemoryLayout<EventHotKeyID>.size, nil, &pressed)
                hotKeyActions[pressed.id]?()
                return noErr
            }, 1, &spec, nil, nil)
        }
        var carbon: UInt32 = 0
        if modifiers & 1 != 0 { carbon |= UInt32(optionKey) }
        if modifiers & 2 != 0 { carbon |= UInt32(controlKey) }
        if modifiers & 4 != 0 { carbon |= UInt32(shiftKey) }
        if modifiers & 8 != 0 { carbon |= UInt32(cmdKey) }
        hotKeyActions[id] = action
        var reference: EventHotKeyRef?
        let status = RegisterEventHotKey(UInt32(code), carbon, EventHotKeyID(signature: OSType(0x4341524C), id: id),
                                         GetApplicationEventTarget(), 0, &reference)
        if status != noErr { Log.write("hotkey \(id): could not be registered (\(status)), taken by another program?") }
    }
}

/// Installing registers the autostart on Windows; here the app does it at its first start from Applications. Once: if the
/// person switches it off in System Settings it stays off.
func registerLoginItemOnce() {
    guard Bundle.main.bundlePath.hasPrefix("/Applications/"), !UserDefaults.standard.bool(forKey: "loginItemRegistered") else { return }
    do {
        try SMAppService.mainApp.register()
        UserDefaults.standard.set(true, forKey: "loginItemRegistered")
    } catch {
        Log.write("login item: \(error)")
    }
}

@MainActor
final class UpdateChecker {
    private let tray: Tray
    private var timer: Timer?
    private var announced = ""
    private var downloadingAnnounced = false
    private var busy = false

    init(tray: Tray) { self.tray = tray }

    func start() {
        timer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in
            Task { @MainActor in await self?.check() }
        }
    }

    private func check() async {
        if busy { return }
        busy = true
        defer { busy = false }
        guard let state = await Http.object(Http.backend("/api/update/status")) else { return }
        let status = state["status"] as? String
        let version = state["version"] as? String ?? ""
        if status == "downloading" {
            if !downloadingAnnounced {
                downloadingAnnounced = true
                tray.notify("Update ongoing... this may take a couple of minutes.")
            }
            return
        }
        downloadingAnnounced = false
        guard status == "ready", let path = state["path"] as? String else { tray.hideUpdate(); return }
        switch state["action"] as? String {
        case "install":
            await install(path)
        case "ask":
            tray.showUpdate(version) {
                Task { _ = await Http.object(Http.backend("/api/update/confirm"), method: "POST") }
            }
            if announced != version {
                announced = version
                tray.notify("Update \(version) ready -- installs when you are done, or choose \"Update to \(version)\" in the menu bar")
            }
        default:
            break
        }
    }

    /// The verified disk image: the new app is copied out of it, checked to be signed by the same team as this one, put in
    /// this one's place once this one has quit, and started.
    private func install(_ image: String) async {
        let target = Bundle.main.bundleURL
        let work = Paths.data.appendingPathComponent("update")
        let mount = work.appendingPathComponent("mount")
        let staged = work.appendingPathComponent("Caroline.app")
        try? FileManager.default.removeItem(at: work)
        try? FileManager.default.createDirectory(at: mount, withIntermediateDirectories: true)
        guard target.pathExtension == "app", FileManager.default.isWritableFile(atPath: target.deletingLastPathComponent().path) else {
            Log.write("update: \(target.path) cannot be replaced, opening the image")
            NSWorkspace.shared.open(URL(fileURLWithPath: image))
            _ = await Http.object(Http.backend("/api/update/installing"), method: "POST")
            tray.notify("Drag the new Caroline into Applications to finish the update.")
            return
        }
        let ok = await Task.detached { () -> Bool in
            guard runTool("/usr/bin/hdiutil", ["attach", image, "-nobrowse", "-readonly", "-mountpoint", mount.path]) == 0 else { return false }
            defer { runTool("/usr/bin/hdiutil", ["detach", mount.path, "-force"]) }
            guard runTool("/usr/bin/ditto", [mount.appendingPathComponent("Caroline.app").path, staged.path]) == 0,
                  runTool("/usr/bin/codesign", ["--verify", "--deep", "--strict", staged.path]) == 0,
                  let mine = teamIdentifier(target), let theirs = teamIdentifier(staged) else { return false }
            return mine == theirs
        }.value
        guard ok else { Log.write("update: the image could not be verified or unpacked: \(image)"); return }
        _ = await Http.object(Http.backend("/api/update/installing"), method: "POST")
        let script = """
        while kill -0 "$1" 2>/dev/null; do sleep 0.5; done
        mv "$3" "$4/previous.app" && { mv "$2" "$3" || mv "$4/previous.app" "$3"; }
        rm -rf "$4/previous.app"
        /usr/bin/open -n "$3"
        """
        let swap = Process()
        swap.executableURL = URL(fileURLWithPath: "/bin/sh")
        swap.arguments = ["-c", script, "caroline-update", String(ProcessInfo.processInfo.processIdentifier), staged.path, target.path, work.path]
        do { try swap.run() } catch { Log.write("update: could not start the swap: \(error)"); return }
        Log.write("update: quitting to be replaced")
        NSApp.terminate(nil)
    }
}

@discardableResult
func runTool(_ tool: String, _ arguments: [String]) -> Int32 {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: tool)
    process.arguments = arguments
    process.standardOutput = FileHandle.nullDevice
    process.standardError = FileHandle.nullDevice
    guard (try? process.run()) != nil else { return -1 }
    process.waitUntilExit()
    return process.terminationStatus
}

func teamIdentifier(_ bundle: URL) -> String? {
    var code: SecStaticCode?
    var info: CFDictionary?
    guard SecStaticCodeCreateWithPath(bundle as CFURL, [], &code) == errSecSuccess, let code,
          SecCodeCopySigningInformation(code, SecCSFlags(rawValue: kSecCSSigningInformation), &info) == errSecSuccess else { return nil }
    return (info as? [String: Any])?[kSecCodeInfoTeamIdentifier as String] as? String
}
