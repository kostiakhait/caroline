// The viewer windows (DocumentViewerWindow.xaml(.cs)): image, video, code editor, slideshow, office document, the
// SquirrelWisdom login form and the payment page.
import AppKit
import AVKit
import WebKit

@MainActor
final class ViewerCenter {
    private weak var owner: MainWindowController?
    private var windows: [String: ViewerWindow] = [:]
    private let loginKey = "squirrelwisdom-login", paymentKey = "squirrelwisdom-payment"

    init(owner: MainWindowController) { self.owner = owner }

    private func present(_ viewer: ViewerWindow, _ key: String) {
        windows[key] = viewer
        viewer.onClosed = { [weak self, weak viewer] in
            if let self, self.windows[key] === viewer { self.windows[key] = nil }
        }
        viewer.show()
    }

    func handle(_ source: WKWebView, _ message: [String: Any]) {
        let type = message["type"] as? String ?? ""
        let path = message["path"] as? String ?? ""
        if type == "close_editor" {
            windows[path]?.close()
            return
        }
        let requestId = message["requestId"] as? String ?? ""
        let key = path.isEmpty ? requestId : path
        let kind = message["kind"] as? String ?? ""
        if type == "open_editor", kind == "image", let existing = windows[key], existing.kind == "image" {
            existing.showImage(path)   // a refreshed picture (a QR code) stays in its window
            existing.raise()
            return
        }
        windows[key]?.close()
        let report: (String, String?) -> Void = { [weak source] outcome, error in
            source?.post(["type": "editor_result", "requestId": requestId, "outcome": outcome, "path": path, "message": error as Any? ?? NSNull()])
        }
        if type == "open_office_editor" {
            let viewer = ViewerWindow(title: (path as NSString).lastPathComponent, kind: "office", path: path)
            viewer.onDone = report
            viewer.showOffice(message["config"] as? [String: Any] ?? [:])
            present(viewer, key)
            return
        }
        let title = (message["title"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? (path.isEmpty ? kind : (path as NSString).lastPathComponent)
        let viewer = ViewerWindow(title: title, kind: kind, path: path)
        viewer.onDone = report
        switch kind {
        case "code": viewer.showPage("monaco_viewer.html", payload: message)
        case "slideshow": viewer.showPage("slideshow.html", payload: message)
        case "image": viewer.showImage(path)
        case "video": viewer.showVideo(path)
        default: viewer.showFailure("Unsupported viewer kind: \(kind)")
        }
        present(viewer, key)
    }

    func openPayment(_ source: WKWebView, _ message: [String: Any]) {
        guard let text = message["checkoutUrl"] as? String, let url = URL(string: text), url.scheme == "https" else { return }
        windows[paymentKey]?.close()
        let viewer = ViewerWindow(title: "Top up SquirrelWisdom balance", kind: "payment", path: "")
        viewer.onDone = { [weak source] _, _ in source?.post(["type": "payment_result"]) }
        viewer.showPayment(url)
        present(viewer, paymentKey)
    }

    func openLogin(_ source: WKWebView, _ message: [String: Any]) {
        let requestId = message["requestId"] as? String ?? ""
        windows[loginKey]?.close()
        let viewer = ViewerWindow(title: "Log in to SquirrelWisdom", kind: "login", path: "")
        viewer.onLogin = { [weak self, weak source] email, password, cancelled, register, section in
            source?.post(["type": "login_result", "requestId": requestId, "email": email as Any? ?? NSNull(),
                          "password": password as Any? ?? NSNull(), "cancelled": cancelled, "isRegister": register])
            if let section { self?.owner?.openSettings(section: section) }
        }
        viewer.showLogin(error: message["error"] as? String, noAiAtAll: message["noAiAtAll"] as? Bool ?? false)
        present(viewer, loginKey)
    }
}

private final class ActionButton: NSButton {
    private var handler: () -> Void = {}
    convenience init(_ title: String, _ handler: @escaping () -> Void) {
        self.init(title: title, target: nil, action: nil)
        self.handler = handler
        target = self
        action = #selector(fire)
    }
    @objc private func fire() { handler() }
}

@MainActor
final class ViewerWindow: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    let kind: String
    private var path: String
    private let window: NSWindow
    private let host = NSView()
    private let bar = NSStackView()
    private let status = NSTextField(wrappingLabelWithString: "")
    private let proxy = PageMessageProxy()
    private var web: WKWebView?
    private var player: AVPlayerView?
    private var payload: [String: Any]?
    private var officeError: String?
    private var reported = false
    private var flushed = false
    var onDone: ((String, String?) -> Void)?
    var onLogin: ((String?, String?, Bool, Bool, String?) -> Void)?
    var onClosed: (() -> Void)?

    private let email = NSTextField()
    private let password = NSSecureTextField()
    private let register = NSButton(checkboxWithTitle: "I am new: register", target: nil, action: nil)

    init(title: String, kind: String, path: String) {
        self.kind = kind
        self.path = path
        let size = kind == "login" ? NSSize(width: 380, height: 360) : NSSize(width: 900, height: 700)
        window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                          styleMask: kind == "login" ? [.titled, .closable] : [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        super.init()
        window.title = title
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.level = .floating
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(hex: 0x0D1720)
        let root = NSView()
        window.contentView = root
        bar.orientation = .horizontal
        bar.edgeInsets = NSEdgeInsets(top: 6, left: 8, bottom: 6, right: 8)
        status.alignment = .center
        status.textColor = NSColor(hex: 0xE6E1DA)
        status.isHidden = true
        for view in [host, bar, status] as [NSView] { view.translatesAutoresizingMaskIntoConstraints = false; root.addSubview(view) }
        NSLayoutConstraint.activate([
            host.topAnchor.constraint(equalTo: root.topAnchor), host.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            host.trailingAnchor.constraint(equalTo: root.trailingAnchor), host.bottomAnchor.constraint(equalTo: bar.topAnchor),
            bar.trailingAnchor.constraint(equalTo: root.trailingAnchor), bar.bottomAnchor.constraint(equalTo: root.bottomAnchor),
            status.centerYAnchor.constraint(equalTo: host.centerYAnchor), status.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 20),
            status.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -20),
        ])
        if kind == "office" {
            bar.addArrangedSubview(ActionButton("Done") { [weak self] in self?.report("saved"); self?.close() })
        } else if kind != "login" {
            bar.addArrangedSubview(ActionButton("Close") { [weak self] in self?.close() })
        }
    }

    func show() {
        window.center()
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }

    func raise() { window.makeKeyAndOrderFront(nil) }

    func close() { window.performClose(nil) }

    func showFailure(_ message: String) {
        status.stringValue = message
        status.isHidden = false
    }

    private func fill(_ view: NSView) {
        for old in host.subviews { old.removeFromSuperview() }
        view.translatesAutoresizingMaskIntoConstraints = false
        host.addSubview(view)
        NSLayoutConstraint.activate([
            view.topAnchor.constraint(equalTo: host.topAnchor), view.bottomAnchor.constraint(equalTo: host.bottomAnchor),
            view.leadingAnchor.constraint(equalTo: host.leadingAnchor), view.trailingAnchor.constraint(equalTo: host.trailingAnchor),
        ])
    }

    func showImage(_ newPath: String) {
        path = newPath
        // Read whole into memory: the file is rewritten under us (a refreshed QR code).
        guard let data = try? Data(contentsOf: URL(fileURLWithPath: path)), let image = NSImage(data: data) else {
            return showFailure("Could not load image: \(path)")
        }
        let view = NSImageView()
        view.image = image
        view.imageScaling = .scaleProportionallyUpOrDown
        view.animates = true
        view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        view.setContentCompressionResistancePriority(.defaultLow, for: .vertical)
        fill(view)
    }

    func showVideo(_ file: String) {
        guard FileManager.default.fileExists(atPath: file) else { return showFailure("Could not load video: \(file)") }
        let view = AVPlayerView()
        view.player = AVPlayer(url: URL(fileURLWithPath: file))
        fill(view)
        player = view
        view.player?.play()
    }

    private func makeWeb(ourPage: Bool) -> WKWebView {
        let view: WKWebView
        if ourPage {
            view = makePageWebView(proxy)
            proxy.onMessage = { [weak self] message in self?.onPage(message) }
        } else {
            view = WKWebView()
        }
        view.navigationDelegate = self
        view.uiDelegate = self
        fill(view)
        web = view
        return view
    }

    func showPayment(_ url: URL) {
        _ = makeWeb(ourPage: false).load(URLRequest(url: url))
    }

    func showPage(_ page: String, payload: [String: Any]) {
        self.payload = payload
        _ = makeWeb(ourPage: true).load(URLRequest(url: URL(string: "http://127.0.0.1:\(Ports.page)/\(page)")!))
    }

    func showOffice(_ config: [String: Any]) {
        var components = URLComponents(string: "http://127.0.0.1:\(Ports.page)/office_editor.html")!
        var items = ["documentType", "fileType", "key", "title", "documentUrl", "onlyofficeUrl", "callbackUrl", "token"].compactMap { name in
            (config[name] as? String).map { URLQueryItem(name: name, value: $0) }
        }
        items.append(URLQueryItem(name: "editable", value: config["editable"] as? Bool == true ? "true" : "false"))
        components.queryItems = items
        // "+" must travel as %2B: the page reads the query as a form.
        components.percentEncodedQuery = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        _ = makeWeb(ourPage: true).load(URLRequest(url: components.url!))
    }

    private func onPage(_ message: [String: Any]) {
        switch message["type"] as? String {
        case "save":
            save(message["content"] as? String ?? "")
        case "office_error":
            let text = message["message"] as? String ?? "OnlyOffice could not open this document."
            officeError = text
            showFailure(text)
        default:
            break
        }
    }

    private func save(_ content: String) {
        guard !path.isEmpty else { return showFailure("This code has no file to save to.") }
        let url = URL(fileURLWithPath: path)
        do {
            if FileManager.default.fileExists(atPath: path) {
                let backup = URL(fileURLWithPath: path + ".bak")
                try? FileManager.default.removeItem(at: backup)
                try FileManager.default.copyItem(at: url, to: backup)
            }
            try content.write(to: url, atomically: false, encoding: .utf8)
        } catch {
            showFailure("Could not save: \(error.localizedDescription)")
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if let payload { webView.post(payload) }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showFailure("Could not load the page: \(error.localizedDescription)")
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        webView.load(action.request)   // a bank's confirmation step opens in place
        return nil
    }

    // MARK: login

    func showLogin(error: String?, noAiAtAll: Bool) {
        let title = NSTextField(labelWithString: "Log in to SquirrelWisdom")
        title.font = .boldSystemFont(ofSize: 16)
        let subtitle = NSTextField(wrappingLabelWithString: noAiAtAll
            ? "Caroline can't talk to you right now. Log in or register, or connect your own Claude or OpenAI account."
            : "Your SquirrelWisdom account.")
        email.placeholderString = "Email"
        password.placeholderString = "Password"
        let message = NSTextField(wrappingLabelWithString: error ?? "")
        message.textColor = .systemOrange
        let login = ActionButton("Log In") { [weak self, weak message] in
            guard let self else { return }
            let address = self.email.stringValue.trimmingCharacters(in: .whitespaces)
            if address.isEmpty || self.password.stringValue.isEmpty {
                message?.stringValue = "Enter both email and password."
                return
            }
            self.finishLogin(address, self.password.stringValue, false, self.register.state == .on, nil)
        }
        login.keyEquivalent = "\r"
        let cancel = ActionButton("Cancel") { [weak self] in self?.close() }
        cancel.keyEquivalent = "\u{1b}"
        var views: [NSView] = [title, subtitle, email, password, register, message, NSStackView(views: [login, cancel])]
        if noAiAtAll {
            views.append(NSStackView(views: [
                ActionButton("Use my Claude account") { [weak self] in self?.finishLogin(nil, nil, true, false, "claude") },
                ActionButton("Use my OpenAI account") { [weak self] in self?.finishLogin(nil, nil, true, false, "openai") },
            ]))
        }
        let stack = NSStackView(views: views)
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 20, right: 20)
        fill(stack)
        for view in [subtitle, email, password, message] {
            view.widthAnchor.constraint(equalToConstant: 340).isActive = true
        }
    }

    private func finishLogin(_ address: String?, _ secret: String?, _ cancelled: Bool, _ isRegister: Bool, _ section: String?) {
        if reported { return }
        reported = true
        onLogin?(address, secret, cancelled, isRegister, section)
        window.close()
    }

    // MARK: closing

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        // The code editor may hold an edit not yet sent: it is saved before the window goes.
        if kind == "code", !flushed, let web {
            flushed = true
            web.evaluateJavaScript("window.getPendingContent ? window.getPendingContent() : null") { [weak self] value, _ in
                if let pending = value as? String { self?.save(pending) }
                self?.window.close()
            }
            return false
        }
        return true
    }

    private func report(_ outcome: String) {
        if reported { return }
        reported = true
        onDone?(officeError != nil ? "error" : outcome, officeError)
    }

    func windowWillClose(_ notification: Notification) {
        player?.player?.pause()
        if kind == "login" {
            if !reported { reported = true; onLogin?(nil, nil, true, false, nil) }
        } else {
            report(kind == "office" ? "saved" : "closed")
        }
        web?.configuration.userContentController.removeScriptMessageHandler(forName: "caroline")
        onClosed?()
    }
}
