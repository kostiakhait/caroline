// The splash (SplashWindow.xaml(.cs)) and the start-up wizard window (WizardWindow.xaml.cs).
import AppKit
import WebKit

private final class ClickView: NSView {
    var onClick: (() -> Void)?
    override func mouseDown(with event: NSEvent) { onClick?() }
}

@MainActor
final class SplashWindow {
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 480, height: 320), styleMask: [.borderless], backing: .buffered, defer: false)
    private let picture = NSView(frame: NSRect(x: 0, y: 50, width: 480, height: 270))
    private var banners: [URL] = []
    private var index = 0
    private var timer: Timer?
    private(set) var dismissed = false

    init() {
        window.isOpaque = false
        window.backgroundColor = .clear
        window.level = .floating
        window.isReleasedWhenClosed = false
        let root = ClickView(frame: NSRect(x: 0, y: 0, width: 480, height: 320))
        root.onClick = { [weak self] in self?.dismiss() }
        picture.wantsLayer = true
        picture.layer?.cornerRadius = 18
        picture.layer?.masksToBounds = true
        picture.layer?.contentsGravity = .resizeAspectFill
        picture.layer?.backgroundColor = NSColor(hex: 0x0D1720).cgColor
        let label = NSTextField(labelWithString: "Connecting...")
        label.textColor = NSColor(hex: 0xE6E1DA)
        label.font = .systemFont(ofSize: 16)
        label.alignment = .center
        label.frame = NSRect(x: 0, y: 12, width: 480, height: 24)
        let shadow = NSShadow()
        shadow.shadowColor = .black
        shadow.shadowBlurRadius = 8
        label.shadow = shadow
        root.addSubview(picture)
        root.addSubview(label)
        window.contentView = root
        let folder = Paths.root.appendingPathComponent("SplashBanners")
        banners = ((try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? [])
            .filter { $0.pathExtension.lowercased() == "png" }.sorted { $0.path < $1.path }
        index = banners.isEmpty ? 0 : Int.random(in: 0..<banners.count)
    }

    private func showBanner() {
        guard !banners.isEmpty, let image = NSImage(contentsOf: banners[index]) else { return }
        picture.layer?.contents = image
    }

    func show() {
        showBanner()
        window.center()
        window.orderFrontRegardless()
        timer = Timer.scheduledTimer(withTimeInterval: 2.5, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.next() }
        }
    }

    private func next() {
        if banners.isEmpty { return }
        index = (index + 1) % banners.count
        showBanner()
    }

    func dismiss() {
        if dismissed { return }
        dismissed = true
        timer?.invalidate()
        window.orderOut(nil)
    }

    /// Held until the backend answers (at least 3 s), a click, or five minutes.
    func waitForBackend() async {
        let start = Date()
        while !dismissed && Date().timeIntervalSince(start) < 300 {
            let status = (try? await Http.request(Http.backend("/api/status"), timeout: 3))?.0 ?? 0
            if (200..<300).contains(status) && Date().timeIntervalSince(start) >= 3 { break }
            try? await Task.sleep(nanoseconds: 1_000_000_000)
        }
        dismiss()
    }
}

@MainActor
final class Wizard: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private var window: NSWindow?
    private var titleObservation: NSKeyValueObservation?
    private var waiting: [CheckedContinuation<Void, Never>] = []
    private var origin: String { "http://127.0.0.1:\(Ports.backend)/" }

    private func raise() {
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    /// True when the wizard is on screen (it was needed, or already open).
    func showIfNeeded() async -> Bool {
        if window != nil { raise(); return true }
        let state = await Http.object(Http.backend("/api/wizard/state"), timeout: 20)
        if state?["needed"] as? Bool != true { return false }
        if window != nil { return true }
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 560, height: 420), styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.title = "Caroline"
        window.isReleasedWhenClosed = false
        window.level = .floating
        window.delegate = self
        window.backgroundColor = NSColor(hex: 0x0D1720)
        let web = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
        web.navigationDelegate = self
        web.uiDelegate = self
        web.underPageBackgroundColor = NSColor(hex: 0x0D1720)
        window.contentView = web
        titleObservation = web.observe(\.title) { [weak self] view, _ in
            MainActor.assumeIsolated { self?.titled(view.title ?? "") }
        }
        web.load(URLRequest(url: URL(string: origin + "wizard")!))
        self.window = window
        window.center()
        raise()
        return true
    }

    func waitUntilClosed() async {
        if window == nil { return }
        await withCheckedContinuation { waiting.append($0) }
    }

    private func titled(_ title: String) {
        if title == "caroline-wizard-done" || title == "caroline-wizard-dismissed" { window?.close(); return }
        let prefix = "caroline-wizard-height:"
        guard title.hasPrefix(prefix), let height = Double(title.dropFirst(prefix.count)), let window, let screen = window.screen else { return }
        let area = screen.visibleFrame
        let chrome = window.frame.height - window.contentLayoutRect.height
        let wanted = max(300, min(height + chrome, area.height * 0.92))
        window.setFrame(NSRect(x: window.frame.minX, y: area.minY + (area.height - wanted) / 2, width: window.frame.width, height: wanted), display: true)
    }

    func windowWillClose(_ notification: Notification) {
        titleObservation = nil
        window = nil
        let resume = waiting
        waiting = []
        resume.forEach { $0.resume() }
    }

    /// The page stays on its own origin; a link it opens elsewhere (a sign-in page) goes to the person's browser.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping @MainActor (WKNavigationActionPolicy) -> Void) {
        guard action.targetFrame?.isMainFrame != false, let url = action.request.url, !url.absoluteString.hasPrefix(origin) else {
            return decisionHandler(.allow)
        }
        if url.scheme == "https" || url.scheme == "http" { NSWorkspace.shared.open(url) }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url, url.scheme == "https" || url.scheme == "http" { NSWorkspace.shared.open(url) }
        return nil
    }
}
