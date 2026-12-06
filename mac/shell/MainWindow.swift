// The chat window with its tab strip (MainWindow.xaml(.cs)): one WKWebView per tab on chat.html, the same messages the
// WebView2 page sends, the same query string.
import AppKit
import WebKit

/// chat.js talks to WebView2's window.chrome.webview; the same names over WKWebView.
let shimScript = """
window.chrome = window.chrome || {};
(function () {
  var listeners = [];
  window.chrome.webview = {
    postMessage: function (obj) { window.webkit.messageHandlers.caroline.postMessage(JSON.stringify(obj)); },
    addEventListener: function (name, fn) { if (name === "message") listeners.push(fn); },
    removeEventListener: function (name, fn) { if (name === "message") listeners = listeners.filter(function (f) { return f !== fn; }); },
    __dispatch: function (data) { listeners.forEach(function (fn) { fn({ data: data }); }); }
  };
})();
"""

func isTrustedPage(_ url: URL?) -> Bool {
    url?.scheme == "http" && url?.host == "127.0.0.1" && url?.port == Ports.page
}

/// A web view of one of our own pages; the content controller holds its handler weakly through this.
final class PageMessageProxy: NSObject, WKScriptMessageHandler {
    var onMessage: (([String: Any]) -> Void)?

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard isTrustedPage(message.frameInfo.request.url) else {
            Log.write("page message rejected from \(message.frameInfo.request.url?.absoluteString ?? "?")")
            return
        }
        guard let text = message.body as? String,
              let object = (try? JSONSerialization.jsonObject(with: Data(text.utf8))) as? [String: Any] else { return }
        onMessage?(object)
    }
}

func makePageWebView(_ proxy: PageMessageProxy) -> WKWebView {
    let configuration = WKWebViewConfiguration()
    configuration.userContentController.addUserScript(WKUserScript(source: shimScript, injectionTime: .atDocumentStart, forMainFrameOnly: false))
    configuration.userContentController.add(proxy, name: "caroline")
    configuration.mediaTypesRequiringUserActionForPlayback = []
    configuration.preferences.setValue(true, forKey: "developerExtrasEnabled")
    return WKWebView(frame: .zero, configuration: configuration)
}

extension WKWebView {
    func run(_ script: String) { evaluateJavaScript(script, completionHandler: nil) }
    /// CoreWebView2.PostWebMessageAsJson.
    func post(_ payload: [String: Any]) { run("window.chrome.webview.__dispatch(\(jsLiteral(payload)));") }
}

private let modeLabels = [("claude", "Claude"), ("sw", "Squirrel Wisdom"), ("openai", "OpenAI")]
private let maxTabs = 5
private let tabActive = NSColor(hex: 0xDC9518), tabOnActive = NSColor(hex: 0x070B0F), tabText = NSColor(hex: 0xE6E1DA), tabMuted = NSColor(hex: 0x9E948B)

private func tabFont() -> NSFont {
    NSFont(name: "IBMPlexSansCondensed-SemiBold", size: 14) ?? NSFont(name: "AvenirNextCondensed-DemiBold", size: 14) ?? .boldSystemFont(ofSize: 13)
}

final class ChatTab {
    let id: String
    var name: String
    var mode = "claude"
    var available = ["claude": true, "sw": false, "openai": false]
    let proxy = PageMessageProxy()
    let webView: WKWebView

    init(id: String, name: String) {
        self.id = id
        self.name = name
        webView = makePageWebView(proxy)
    }
}

private final class StripButton: NSButton {
    var onClick: (() -> Void)?
    var onDoubleClick: (() -> Void)?

    init(title: String, color: NSColor, background: NSColor?) {
        super.init(frame: .zero)
        isBordered = false
        wantsLayer = true
        layer?.backgroundColor = background?.cgColor
        attributedTitle = NSAttributedString(string: title, attributes: [.foregroundColor: color, .font: tabFont()])
        translatesAutoresizingMaskIntoConstraints = false
        widthAnchor.constraint(equalToConstant: ceil(attributedTitle.size().width) + 18).isActive = true
        heightAnchor.constraint(equalToConstant: 30).isActive = true
    }

    required init?(coder: NSCoder) { fatalError() }

    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2, let onDoubleClick { onDoubleClick() } else { onClick?() }
    }
}

private final class MenuAction: NSMenuItem {
    private var handler: () -> Void
    init(_ title: String, _ handler: @escaping () -> Void) {
        self.handler = handler
        super.init(title: title, action: #selector(fire), keyEquivalent: "")
        target = self
    }
    required init(coder: NSCoder) { fatalError() }
    @objc private func fire() { handler() }
}

@MainActor
final class MainWindowController: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, NSTextFieldDelegate {
    let window: NSWindow
    private let settings: SettingsStore
    private var tabs: [ChatTab] = []
    private var active: ChatTab?
    private let strip = NSStackView()
    private let content = NSView()
    private let errorView = NSView()
    private let errorLabel = NSTextField(wrappingLabelWithString: "")
    private var errorIsNoChatSource = false
    private var restoring = false
    private var started = false
    private var renaming: (tab: ChatTab, field: NSTextField)?
    private var activeDownloads = Set<String>()
    private lazy var viewers = ViewerCenter(owner: self)
    let visualMode = VisualMode()
    /// While the start-up wizard is not finished, it is what the tray and the hotkey bring back.
    var wizardFirst: (@MainActor () async -> Bool)?

    init(settings: SettingsStore) {
        self.settings = settings
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        var frame = NSRect(x: screen.maxX - max(320, screen.width * 0.2), y: screen.minY, width: max(320, screen.width * 0.2), height: screen.height)
        let v = settings.value
        if let left = v.WindowLeft, let bottom = v.WindowTop, let width = v.WindowWidth, let height = v.WindowHeight {
            let saved = NSRect(x: left, y: bottom, width: width, height: height)
            if NSScreen.screens.contains(where: { $0.visibleFrame.intersects(saved) }) { frame = saved }
        }
        window = NSWindow(contentRect: frame, styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        super.init()
        window.title = "Caroline"
        window.isReleasedWhenClosed = false
        window.setFrame(frame, display: false)
        window.minSize = NSSize(width: 320, height: 400)
        window.backgroundColor = NSColor(hex: 0x0D1720)
        window.appearance = NSAppearance(named: .darkAqua)
        window.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        window.delegate = self
        applyAlwaysOnTop(v.AlwaysOnTop)
        buildLayout()
    }

    private func buildLayout() {
        let root = NSView()
        window.contentView = root
        let stripBackground = NSView()
        stripBackground.wantsLayer = true
        stripBackground.layer?.backgroundColor = NSColor(hex: 0x070B0F).cgColor
        strip.orientation = .horizontal
        strip.spacing = 1
        errorView.wantsLayer = true
        errorView.layer?.backgroundColor = NSColor(hex: 0x0D1720).cgColor
        errorView.isHidden = true
        errorLabel.textColor = tabText
        errorLabel.alignment = .center
        errorLabel.font = .systemFont(ofSize: 15)
        errorLabel.isSelectable = true
        for view in [stripBackground, strip, content, errorView, errorLabel] { view.translatesAutoresizingMaskIntoConstraints = false }
        root.addSubview(stripBackground)
        stripBackground.addSubview(strip)
        root.addSubview(content)
        root.addSubview(errorView)
        errorView.addSubview(errorLabel)
        NSLayoutConstraint.activate([
            stripBackground.topAnchor.constraint(equalTo: root.topAnchor), stripBackground.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            stripBackground.trailingAnchor.constraint(equalTo: root.trailingAnchor), stripBackground.heightAnchor.constraint(equalToConstant: 30),
            strip.leadingAnchor.constraint(equalTo: stripBackground.leadingAnchor), strip.topAnchor.constraint(equalTo: stripBackground.topAnchor),
            content.topAnchor.constraint(equalTo: stripBackground.bottomAnchor), content.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: root.trailingAnchor), content.bottomAnchor.constraint(equalTo: root.bottomAnchor),
            errorView.topAnchor.constraint(equalTo: root.topAnchor), errorView.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            errorView.trailingAnchor.constraint(equalTo: root.trailingAnchor), errorView.bottomAnchor.constraint(equalTo: root.bottomAnchor),
            errorLabel.centerYAnchor.constraint(equalTo: errorView.centerYAnchor),
            errorLabel.leadingAnchor.constraint(equalTo: errorView.leadingAnchor, constant: 24),
            errorLabel.trailingAnchor.constraint(equalTo: errorView.trailingAnchor, constant: -24),
        ])
    }

    func applyAlwaysOnTop(_ on: Bool) { window.level = on ? .floating : .normal }

    func showError(_ message: String) {
        Log.write("main window: error shown: \(message)")
        errorLabel.stringValue = message
        errorView.isHidden = false
    }

    // MARK: showing and hiding

    func showAndActivate() {
        Task { @MainActor in
            if let wizardFirst, await wizardFirst() { return }
            startTabs()
            if window.isMiniaturized { window.deminiaturize(nil) }
            NSApp.activate(ignoringOtherApps: true)
            window.makeKeyAndOrderFront(nil)
            if let active { window.makeFirstResponder(active.webView) }
        }
    }

    func toggleVisibility() {
        if window.isVisible && !window.isMiniaturized && NSApp.isActive { window.orderOut(nil) } else { showAndActivate() }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        window.orderOut(nil)
        return false
    }

    func saveGeometry() {
        let f = window.frame
        settings.value.WindowLeft = f.minX
        settings.value.WindowTop = f.minY
        settings.value.WindowWidth = f.width
        settings.value.WindowHeight = f.height
        settings.save()
    }

    func toggleVoiceRecording() {
        Log.write("hotkey: toggle voice recording")
        active?.webView.run("window.carolineToggleVoiceRecording && window.carolineToggleVoiceRecording();")
    }

    func openSettings(section: String?) {
        active?.webView.run("window.carolineOpenSettings && window.carolineOpenSettings(\(jsLiteral(section as Any? ?? NSNull())));")
    }

    func broadcast(_ payload: [String: Any]) {
        for tab in tabs { tab.webView.post(payload) }
    }

    var chatFrame: NSRect { window.frame }

    // MARK: tabs

    /// Once, after the wizard: each tab's page connects to the backend and is greeted.
    func startTabs() {
        if started { return }
        started = true
        restoring = true
        for (index, id) in (settings.value.OpenTabIds.isEmpty ? ["1"] : settings.value.OpenTabIds).enumerated() {
            addTab(id, select: index == 0)
        }
        restoring = false
        persistTabs()
        Task { await flushPendingCloses() }
    }

    private func assetsVersion() -> Int {
        let dates = ["chat.js", "chat.css"].compactMap {
            try? Paths.wwwroot.appendingPathComponent($0).resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        }
        return Int((dates.max()?.timeIntervalSince1970 ?? 0) * 1000)
    }

    private func load(_ tab: ChatTab) {
        var components = URLComponents(string: "http://127.0.0.1:\(Ports.page)/chat.html")!
        components.queryItems = [
            URLQueryItem(name: "port", value: String(Ports.backend)), URLQueryItem(name: "tab", value: tab.id),
            URLQueryItem(name: "alwaysOnTop", value: settings.value.AlwaysOnTop ? "1" : "0"),
            URLQueryItem(name: "assetsVersion", value: String(assetsVersion())),
        ]
        tab.webView.load(URLRequest(url: components.url!, cachePolicy: .reloadIgnoringLocalCacheData))
    }

    private func addTab(_ id: String, select: Bool) {
        guard tabs.count < maxTabs else { return }
        let tab = ChatTab(id: id, name: settings.value.TabNames[id].flatMap { $0.isEmpty ? nil : $0 } ?? "Tab \(id)")
        tab.proxy.onMessage = { [weak self, weak tab] message in
            guard let self, let tab else { return }
            self.onPageMessage(tab, message)
        }
        tab.webView.navigationDelegate = self
        tab.webView.uiDelegate = self
        tab.webView.underPageBackgroundColor = NSColor(hex: 0x0D1720)
        tab.webView.translatesAutoresizingMaskIntoConstraints = false
        tab.webView.isHidden = true
        content.addSubview(tab.webView)
        NSLayoutConstraint.activate([
            tab.webView.topAnchor.constraint(equalTo: content.topAnchor), tab.webView.bottomAnchor.constraint(equalTo: content.bottomAnchor),
            tab.webView.leadingAnchor.constraint(equalTo: content.leadingAnchor), tab.webView.trailingAnchor.constraint(equalTo: content.trailingAnchor),
        ])
        tabs.append(tab)
        rebuildStrip()
        persistTabs()
        load(tab)
        if select { self.select(tab) }
    }

    private func select(_ tab: ChatTab) {
        // The strip is left alone for the tab already shown: the second click of a double click lands on the same button.
        if tab === active { window.makeFirstResponder(tab.webView); return }
        active = tab
        for other in tabs { other.webView.isHidden = other !== tab }
        rebuildStrip()
        window.makeFirstResponder(tab.webView)
    }

    private func rebuildStrip() {
        if renaming != nil { return }
        for view in strip.arrangedSubviews { strip.removeArrangedSubview(view); view.removeFromSuperview() }
        for tab in tabs {
            let isActive = tab === active
            let name = StripButton(title: tab.name, color: isActive ? tabOnActive : tabText, background: isActive ? tabActive : nil)
            name.onClick = { [weak self] in self?.select(tab) }
            name.onDoubleClick = { [weak self] in self?.beginRename(tab) }
            let menu = StripButton(title: "☰", color: isActive ? tabOnActive : tabMuted, background: isActive ? tabActive : nil)
            menu.toolTip = "Tab menu"
            menu.onClick = { [weak self, weak menu] in
                guard let self, let menu else { return }
                self.tabMenu(tab).popUp(positioning: nil, at: NSPoint(x: 0, y: -2), in: menu)
            }
            let pair = NSStackView(views: [name, menu])
            pair.spacing = 0
            strip.addArrangedSubview(pair)
        }
        let add = StripButton(title: "+", color: tabs.count < maxTabs ? tabText : tabMuted, background: nil)
        add.toolTip = tabs.count < maxTabs ? "New tab" : "Maximum \(maxTabs) tabs"
        add.onClick = { [weak self] in self?.newTab() }
        strip.addArrangedSubview(add)
    }

    private func tabMenu(_ tab: ChatTab) -> NSMenu {
        let menu = NSMenu()
        menu.autoenablesItems = false
        let modes = NSMenu()
        modes.autoenablesItems = false
        for (id, label) in modeLabels {
            let item = MenuAction(label) { [weak tab] in
                guard let tab, tab.mode != id, tab.available[id] == true else { return }
                tab.webView.run("window.carolineSetChatMode && window.carolineSetChatMode(\(jsLiteral(id)));")
            }
            item.state = tab.mode == id ? .on : .off
            item.isEnabled = tab.available[id] == true
            modes.addItem(item)
        }
        let mode = NSMenuItem(title: "Mode", action: nil, keyEquivalent: "")
        mode.submenu = modes
        menu.addItem(mode)
        menu.addItem(.separator())
        menu.addItem(MenuAction("Clear") { [weak self, weak tab] in
            guard let tab else { return }
            self?.select(tab)
            tab.webView.run("window.carolineRequestClear && window.carolineRequestClear();")
        })
        let close = MenuAction("Close") { [weak self, weak tab] in
            guard let tab else { return }
            Task { await self?.close(tab) }
        }
        close.isEnabled = tabs.count > 1
        menu.addItem(close)
        return menu
    }

    private func newTab() {
        guard tabs.count < maxTabs else { return }
        Task { @MainActor in
            await flushPendingCloses()
            guard tabs.count < maxTabs else { return }
            let free = (1...maxTabs).map(String.init).filter { id in !tabs.contains { $0.id == id } }
            // A number whose close the backend has not confirmed still holds the old conversation: taken last.
            if let id = free.first(where: { settings.value.PendingTabCloses[$0] == nil }) ?? free.first { addTab(id, select: true) }
        }
    }

    private func close(_ tab: ChatTab) async {
        guard tabs.count > 1 else { return }
        Log.write("closing tab \(tab.id)")
        let key = jsLiteral("caroline:transcript:\(tab.id)")
        let transcript = try? await tab.webView.evaluateJavaScript(
            "(() => { const k = \(key); const v = localStorage.getItem(k); localStorage.removeItem(k); return v; })()") as? String
        guard let index = tabs.firstIndex(where: { $0 === tab }) else { return }
        tabs.remove(at: index)
        tab.webView.configuration.userContentController.removeScriptMessageHandler(forName: "caroline")
        tab.webView.removeFromSuperview()
        if active === tab { select(tabs[max(0, min(index, tabs.count - 1))]) } else { rebuildStrip() }
        settings.value.TabNames[tab.id] = nil
        settings.value.PendingTabCloses[tab.id] = tab.name
        persistTabs()
        tabs.first?.webView.run("localStorage.removeItem(\(key));")
        await sendClose(tab.id, tab.name, transcript)
    }

    private func sendClose(_ id: String, _ name: String, _ transcript: String?) async {
        var payload: [String: Any] = ["op": "close_tab", "tabId": id, "name": name]
        if let transcript, let entries = try? JSONSerialization.jsonObject(with: Data(transcript.utf8), options: [.fragmentsAllowed]) {
            payload["entries"] = entries
        }
        let answer = await Http.object(Http.backend("/api/control?tab=\(id)"), method: "POST", json: payload, timeout: 120)
        guard answer?["ok"] as? Bool == true else {
            Log.write("close_tab(\(id)): not confirmed, will retry")
            return
        }
        if settings.value.PendingTabCloses.removeValue(forKey: id) != nil { settings.save() }
    }

    private func flushPendingCloses() async {
        for (id, name) in settings.value.PendingTabCloses {
            if tabs.contains(where: { $0.id == id }) {
                settings.value.PendingTabCloses[id] = nil
                settings.save()
                continue
            }
            await sendClose(id, name, nil)
        }
    }

    private func persistTabs() {
        if restoring { return }
        settings.value.OpenTabIds = tabs.map(\.id)
        settings.save()
        syncTabList()
    }

    private func syncTabList() {
        let list = tabs.map { ["id": $0.id, "name": $0.name] }
        Task { _ = await Http.object(Http.backend("/api/control"), method: "POST", json: ["op": "tab_list_set", "tabs": list]) }
    }

    private func beginRename(_ tab: ChatTab) {
        guard renaming == nil, let index = tabs.firstIndex(where: { $0 === tab }), index < strip.arrangedSubviews.count,
              let pair = strip.arrangedSubviews[index] as? NSStackView, let button = pair.arrangedSubviews.first else { return }
        let field = NSTextField(string: tab.name)
        field.delegate = self
        field.translatesAutoresizingMaskIntoConstraints = false
        field.widthAnchor.constraint(greaterThanOrEqualToConstant: 90).isActive = true
        renaming = (tab, field)
        pair.removeArrangedSubview(button)
        button.removeFromSuperview()
        pair.insertArrangedSubview(field, at: 0)
        window.makeFirstResponder(field)
    }

    private func endRename(save: Bool) {
        guard let (tab, field) = renaming else { return }
        renaming = nil
        let name = field.stringValue.trimmingCharacters(in: .whitespaces)
        if save && !name.isEmpty && name != tab.name {
            tab.name = name
            settings.value.TabNames[tab.id] = name
            settings.save()
            syncTabList()
        }
        rebuildStrip()
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        if selector == #selector(NSResponder.insertNewline(_:)) { endRename(save: true); return true }
        if selector == #selector(NSResponder.cancelOperation(_:)) { endRename(save: false); return true }
        return false
    }

    func controlTextDidEndEditing(_ notification: Notification) { endRename(save: true) }

    // MARK: web view

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        Log.write("web content process ended, reloading the tab")
        if let tab = tabs.first(where: { $0.webView === webView }) { load(tab) }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showError("Could not load chat UI (\(error.localizedDescription)).")
    }

    /// Only our own pages stay in the chat; any other link opens in the person's browser.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping @MainActor (WKNavigationActionPolicy) -> Void) {
        guard action.targetFrame?.isMainFrame != false, let url = action.request.url, !isTrustedPage(url), url.scheme != "about" else {
            return decisionHandler(.allow)
        }
        openExternally(url)
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { openExternally(url) }
        return nil
    }

    private func openExternally(_ url: URL) {
        if ["http", "https", "mailto"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
    }

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping @MainActor (WKPermissionDecision) -> Void) {
        decisionHandler(origin.host == "127.0.0.1" && type == .microphone ? .grant : .deny)
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping @MainActor ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping @MainActor () -> Void) {
        showAlert("Caroline", message)
        completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping @MainActor (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }

    // MARK: page messages (OnWebMessageReceived)

    private func onPageMessage(_ tab: ChatTab, _ message: [String: Any]) {
        let type = message["type"] as? String ?? ""
        let requestId = message["requestId"] as? String ?? ""
        let audio = { Data(base64Encoded: message["audioBase64"] as? String ?? "") ?? Data() }
        if type != "client_log" { Log.write("page[\(tab.id)]: \(type)") }
        switch type {
        case "client_log":
            Log.write("chat.js[tab=\(message["tabId"] as? String ?? "?")]: \(message["message"] as? String ?? "")")
        case "tab_state":
            if let mode = message["mode"] as? String { tab.mode = mode }
            if let available = message["available"] as? [String: Any] {
                for (id, _) in modeLabels { tab.available[id] = available[id] as? Bool ?? false }
            }
        case "open_login":
            viewers.openLogin(tab.webView, message)
        case "open_payment":
            viewers.openPayment(tab.webView, message)
        case "no_chat_source_error":
            errorIsNoChatSource = true
            showError(message["reason"] as? String
                ?? "You don't have an active Claude Code login or a SquirrelWisdom account signed in -- please sign in to one of them to continue.")
        case "no_chat_source_resolved":
            if errorIsNoChatSource {
                errorIsNoChatSource = false
                errorView.isHidden = true
            }
        case "set_always_on_top":
            let value = message["value"] as? Bool ?? false
            settings.value.AlwaysOnTop = value
            applyAlwaysOnTop(value)
            settings.save()
        case "visual_mode_config":
            visualMode.configure(message["modelPath"] as? String)
        case "visual_model_download_start":
            if let name = message["modelName"] as? String, let url = message["url"] as? String, let sha = message["shaUrl"] as? String {
                downloadModel(tab.webView, name, url, sha)
            }
        case "visual_speech_start":
            visualMode.start(requestId)
        case "visual_speech_prepare":
            visualMode.prepare(requestId, audio())
        case "visual_speech_audio":
            visualMode.play(requestId, audio(), moreToCome: message["more"] as? Bool ?? false,
                            dialogue: message["dialogue"] as? Bool ?? false, persistent: message["persistent"] as? Bool ?? false,
                            beside: chatFrame) { [weak webView = tab.webView] played, stopped in
                webView?.post(["type": "visual_speech_done", "requestId": requestId, "played": played, "stopped": stopped])
            }
        case "visual_speech_stop":
            visualMode.stop(requestId)
        case "visual_speech_dismiss":
            visualMode.dismiss()
        case "visual_speech_cancel":
            visualMode.cancel(requestId)
        case "open_editor", "open_office_editor", "close_editor":
            viewers.handle(tab.webView, message)
        default:
            Log.write("page[\(tab.id)]: unknown message type \(type)")
        }
    }

    private func downloadModel(_ webView: WKWebView, _ name: String, _ url: String, _ shaUrl: String) {
        guard activeDownloads.insert(name).inserted else { return }
        Task { @MainActor in
            defer { activeDownloads.remove(name) }
            var last = -1
            do {
                try await ModelDownloader.download(name: name, url: url, shaUrl: shaUrl) { percent in
                    Task { @MainActor in
                        if percent == last { return }
                        last = percent
                        webView.post(["type": "visual_model_download_progress", "modelName": name, "percent": percent])
                    }
                }
                webView.post(["type": "visual_model_download_done", "modelName": name, "ok": true, "error": NSNull()])
            } catch {
                Log.write("visual model download \(name) failed: \(error)")
                webView.post(["type": "visual_model_download_done", "modelName": name, "ok": false, "error": error.localizedDescription])
            }
        }
    }
}
