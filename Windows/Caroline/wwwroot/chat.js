(() => {
  // Diagnostic marker (2026-09-09): bumped every time this file changes --
  // sent to the backend right after connect (see "client_diag" below) and
  // logged server-side, purely so a stale-cache suspicion can be confirmed
  // or ruled out from caroline.log alone, with zero UI interaction needed.
  const CHAT_JS_VERSION = "2026-09-13-local-image-serving";
  const port = new URLSearchParams(location.search).get("port") || "48765";
  // Which tab this WebView2 instance belongs to (see MainWindow's tab strip,
  // each tab navigates to chat.html?tab=<id>) -- threaded into the WS URL so
  // the backend routes this connection to the right per-tab ChatSession
  // (server.ts's `sessions` map), and into the localStorage transcript key
  // below so tabs sharing one WebView2 profile/origin don't overwrite each
  // other's chat history.
  const tabId = new URLSearchParams(location.search).get("tab") || "1";

  // Her settings in a browser tab of their own (the owner, 2026-12-30: «отдельную вкладку с настройками Кэролайн, а не поверх
  // ее панели»): in RoCat the gear opens chat.html?view=settings&tab=settings in a tab, where only the settings are shown and
  // the backend makes no chat session for it (main.py SETTINGS_TAB_ID). The browser's own parts of her panel (the sign-in
  // form, the payment window, the global keys) are the panel host's, which this tab has not: the sign-in form is this page's
  // own, a payment opens here, and a change of the keys goes to her panel over a channel of the origin.
  const SETTINGS_VIEW = new URLSearchParams(location.search).get("view") === "settings";
  const IN_ROCAT = location.protocol === "chrome:";
  const settingsChannel = IN_ROCAT && typeof BroadcastChannel === "function" ? new BroadcastChannel("caroline-settings") : null;
  if (SETTINGS_VIEW) {
    const listeners = [];
    const toPage = (msg) => listeners.slice().forEach((f) => f({ data: msg }));
    window.chrome = window.chrome || {};
    window.chrome.webview = {
      postMessage(m) {
        if (!m) return;
        if (m.type === "open_payment" && /^https:\/\//.test(m.checkoutUrl || "")) {
          window.open(m.checkoutUrl, "_blank", "noopener");
          window.addEventListener("focus", function once() {
            window.removeEventListener("focus", once);
            toPage({ type: "payment_result" });
          });
        } else if (m.type === "open_login") {
          window.carolineSettingsLogin(m, (answer) => toPage({ type: "login_result", requestId: m.requestId, ...answer }));
        } else if (m.type === "hotkeys_changed" && settingsChannel) {
          settingsChannel.postMessage({ type: "hotkeys_changed" });
        }
        // everything else (the tab strip, lamps, voice, viewers) is a chat window's, not this one's
      },
      addEventListener(t, f) { if (t === "message") listeners.push(f); },
      removeEventListener(t, f) { const i = listeners.indexOf(f); if (i >= 0) listeners.splice(i, 1); },
    };
    document.title = "Caroline — Settings";
    document.body.classList.add("settings-view");
  } else if (settingsChannel && window.chrome?.webview) {
    // a chat window of her panel passes what the settings tab changed to the panel host
    settingsChannel.addEventListener("message", (e) => {
      if (e.data && e.data.type === "hotkeys_changed") window.chrome.webview.postMessage({ type: "hotkeys_changed" });
    });
  }

  // Bug fix (2026-09-10): confirmed live -- chat.js's own console.log/error
  // never reached caroline.log at all (browser-console only, invisible
  // without live DevTools access), which made a real Visual Mode failure
  // (permanently falling back to plain audio) undiagnosable from logs
  // alone. Routes through the SAME native WebView2 bridge every other
  // postMessage in this file already uses -- MainWindow.xaml.cs's
  // OnWebMessageReceived writes it straight into Logger.Log, landing in
  // the same combined caroline.log stream as the backend's own logs.
  // Always also does a plain console.log (harmless, still useful with
  // DevTools attached) -- the postMessage is best-effort on top, never
  // required for the log to at least exist somewhere.
  function clog(message, extra) {
    const line = extra !== undefined ? `${message} ${JSON.stringify(extra)}` : message;
    console.log(`[caroline] ${line}`);
    try {
      if (window.chrome?.webview) window.chrome.webview.postMessage({ type: "client_log", tabId, message: line });
    } catch { /* best-effort only -- logging itself must never break anything */ }
  }

  // Bug fix (2026-09-16), per explicit instruction ("Логи ВЕЗДЕ добавь. Я
  // не хочу слышать, что у тебя нет какой-то информации"): clog() itself
  // has existed since 2026-09-10 specifically to get frontend diagnostics
  // into caroline.log without needing live DevTools -- but confirmed live
  // it was only ever WIRED into 3 narrow call sites (visual-mode playback,
  // one stuck-turn watchdog) in this whole file, so it never actually
  // fired for anything else (zero "chat.js[tab=" lines in the entire log
  // history). These two handlers close the biggest remaining blind spot:
  // ANY uncaught JS exception or unhandled promise rejection anywhere in
  // this file now reaches caroline.log automatically, the same way a
  // Python traceback already does on the backend side -- no more needing
  // to ask for a DevTools screenshot to find out one happened at all.
  window.addEventListener("error", (e) => {
    clog(`UNCAUGHT ERROR: ${e.message} at ${e.filename}:${e.lineno}:${e.colno}`, {
      stack: e.error?.stack ? String(e.error.stack).slice(0, 2000) : undefined,
    });
  });
  window.addEventListener("unhandledrejection", (e) => {
    const reason = e.reason;
    clog(`UNHANDLED PROMISE REJECTION: ${reason?.message || String(reason)}`, {
      stack: reason?.stack ? String(reason.stack).slice(0, 2000) : undefined,
    });
  });
  // Native/WPF-only setting (MainWindow.Topmost) -- the backend has no stake in it at
  // all, so it's read once, synchronously, from the query string MainWindow.xaml.cs
  // already stamps onto this page's own URL, same as port/tab above, rather than
  // waiting on a postMessage round trip after load.
  const initialAlwaysOnTop = new URLSearchParams(location.search).get("alwaysOnTop") !== "0";
  const messagesEl = document.getElementById("messages");
  const statusBarText = document.getElementById("statusBarText");
  const lampBackend = document.getElementById("lampBackend");
  const agentsChip = document.getElementById("agentsChip");
  const agentsList = document.getElementById("agentsList");
  const agentsStopAllBtn = document.getElementById("agentsStopAllBtn");
  const agentsResumeBtn = document.getElementById("agentsResumeBtn");
  const agentsRefreshBtn = document.getElementById("agentsRefreshBtn");
  const inputEl = document.getElementById("input");
  const sendBtn = document.getElementById("sendBtn");
  const stopBtn = document.getElementById("stopBtn");

  const clearConfirmOverlay = document.getElementById("clearConfirmOverlay");
  const clearConfirmCancelBtn = document.getElementById("clearConfirmCancelBtn");
  const clearConfirmOkBtn = document.getElementById("clearConfirmOkBtn");

  const settingsBtn = document.getElementById("settingsBtn");
  const closeSettingsBtn = document.getElementById("closeSettingsBtn");
  const settingsOverlay = document.getElementById("settingsOverlay");
  // edition:cut claude-openai answer source (settings)
  const authStatusText = document.getElementById("authStatusText");
  const authLoginOutput = document.getElementById("authLoginOutput");
  const loginBtn = document.getElementById("loginBtn");
  const logoutBtn = document.getElementById("logoutBtn");
  const mcpListOutput = document.getElementById("mcpListOutput");
  const mcpRefreshBtn = document.getElementById("mcpRefreshBtn");
  const mcpAddBtn = document.getElementById("mcpAddBtn");
  const mcpRemoveBtn = document.getElementById("mcpRemoveBtn");

  const modeStatusText = document.getElementById("modeStatusText");
  const ownAnthropicKeyInput = document.getElementById("ownAnthropicKeyInput");
  const ownAnthropicKeySaveBtn = document.getElementById("ownAnthropicKeySaveBtn");
  const ownAnthropicKeyClearBtn = document.getElementById("ownAnthropicKeyClearBtn");
  const ownAnthropicKeyStatus = document.getElementById("ownAnthropicKeyStatus");
  const openaiStatusText = document.getElementById("openaiStatusText");
  const openaiChatgptBtn = document.getElementById("openaiChatgptBtn");
  const openaiDeviceBtn = document.getElementById("openaiDeviceBtn");
  const openaiLogoutBtn = document.getElementById("openaiLogoutBtn");
  const openaiPendingBox = document.getElementById("openaiPendingBox");
  const openaiKeyInput = document.getElementById("openaiKeyInput");
  const openaiKeySaveBtn = document.getElementById("openaiKeySaveBtn");
  const openaiKeyClearBtn = document.getElementById("openaiKeyClearBtn");
  const openaiKeyStatus = document.getElementById("openaiKeyStatus");
  let openaiPollTimer = null;
  const claudeModelSelect = document.getElementById("claudeModelSelect");
  const openaiModelSelect = document.getElementById("openaiModelSelect");
  let modelOverrides = { claude: { selected: null, options: [] }, openai: { selected: null } };
  // edition:end
  const swAccountStatus = document.getElementById("swAccountStatus");
  // edition:cut claude-openai answer source (settings)
  const swUpsellHint = document.getElementById("swUpsellHint");
  // edition:end
  const swLoginBtn = document.getElementById("swLoginBtn");


  // edition:cut claude-openai answer source (settings)
  // mode_get and sw_status are two independent control-op round trips (see their
  // handlers below) -- cached here so whichever one resolves last can still decide
  // whether to show the "connect SquirrelWisdom too" hint, which depends on BOTH.
  let lastChatSource = null;
  let lastSwLoggedIn = null;
  // Per explicit instruction (2026-10-13), a real incident ("засерено в
  // переключателе вкладки"): the tab-header mode switcher (native
  // MainWindow, fed by chat_mode_get's own "available" field) only gets
  // refreshed on a specific list of trigger events (connect, login_submit,
  // auth_login/logout, openai_key_set, a closed top-up window, ...) -- the
  // sw_status handler below was NOT one of them, even though chat_mode_
  // eligible's own SW-side condition (logged in AND a positive balance) is
  // exactly what that handler already receives on every poll. If SW login/
  // balance became valid some other way (e.g. the periodic background
  // sw_status poll simply catching up, not one of the explicit trigger
  // flows), the switcher stayed stuck greyed-out until the tab reconnected.
  // Tracked separately from lastSwLoggedIn above (that one only tracks
  // login, not balance) so a transition is detected on EITHER changing.
  let lastSwUsable = null;

  // Per explicit instruction (2026-09-07): a user paying via their own Claude
  // account has no reason to know SquirrelWisdom exists, let alone that logging
  // into it would also unlock Notes/Ratatosk/etc -- nothing ever suggested it
  // before. Only shown once both statuses are actually known (not mid-"Checking…").
  function renderSwUpsellHint() {
    const show = typeof lastChatSource === "string" && lastChatSource.startsWith("own-anthropic-") && lastSwLoggedIn === false;
    swUpsellHint.style.display = show ? "" : "none";
  }
  // edition:end
  const swTopUpBtn = document.getElementById("swTopUpBtn");

  const ratatoskStatusText = document.getElementById("ratatoskStatusText");
  const ratatoskRegisterBtn = document.getElementById("ratatoskRegisterBtn");
  const ratatoskStopBtn = document.getElementById("ratatoskStopBtn");

  const attachBtn = document.getElementById("attachBtn");
  const fileInput = document.getElementById("fileInput");
  const attachmentsEl = document.getElementById("attachments");
  const micBtn = document.getElementById("micBtn");

  const personaProfile = document.getElementById("personaProfile");
  const personaCustomFields = document.getElementById("personaCustomFields");
  const personaStandardFields = document.getElementById("personaStandardFields");
  const personaName = document.getElementById("personaName");
  const personaGender = document.getElementById("personaGender");
  const personaAge = document.getElementById("personaAge");
  const personaBio = document.getElementById("personaBio");
  const personaBiography = document.getElementById("personaBiography");
  const personaPhotosDir = document.getElementById("personaPhotosDir");
  const personaSaveBtn = document.getElementById("personaSaveBtn");
  const personaResetBtn = document.getElementById("personaResetBtn");

  // Name/gender/age/bio are always shown -- for a standard profile they're
  // an override on top of its built-in identity, same fields either way.
  // Biography/photos-folder and the reset button only make sense for a
  // standard profile (custom has no built-in to override or reset to).
  function updatePersonaFieldsVisibility() {
    const isStandard = personaProfile.value !== "custom";
    personaStandardFields.style.display = isStandard ? "" : "none";
    personaResetBtn.style.display = isStandard ? "" : "none";
  }
  personaProfile.addEventListener("change", updatePersonaFieldsVisibility);
  const alwaysOnTop = document.getElementById("alwaysOnTop");
  alwaysOnTop.checked = initialAlwaysOnTop;
  alwaysOnTop.addEventListener("change", () => {
    if (window.chrome?.webview) window.chrome.webview.postMessage({ type: "set_always_on_top", value: alwaysOnTop.checked });
  });
  function renderInstructions(items) {
    const list = document.getElementById("instructionsList");
    if (!list) return;
    list.textContent = items.length ? "" : "None yet.";
    for (const item of items) {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;gap:8px;align-items:flex-start;margin:4px 0";
      const text = longText(item.text);
      text.style.flex = "1";
      const remove = document.createElement("button");
      remove.className = "secondary";
      remove.textContent = "Remove";
      remove.addEventListener("click", () => sendControl("instructions_forget", { id: item.id }));
      row.append(text, remove);
      list.append(row);
    }
  }
  // A long text of the settings (a standing rule, an agent's task) in a text field of a few lines that scrolls, so a long
  // one does not push everything below it far down (the owner, 2026-12-30); a short one stays plain text.
  function longText(value) {
    const text = String(value || "");
    if (text.length <= 140 && !text.includes("\n")) {
      const span = document.createElement("span");
      span.textContent = text;
      return span;
    }
    const box = document.createElement("textarea");
    box.className = "settings-longtext";
    box.readOnly = true;
    box.rows = 3;
    box.value = text;
    return box;
  }
  function renderNotificationModes(policy) {
    const box = document.getElementById("notificationModes");
    const minutes = document.getElementById("digestMinutes");
    if (!box || !minutes) return;
    minutes.value = policy.digest_minutes;
    minutes.onchange = () => sendControl("notification_policy_set", { digestMinutes: Number(minutes.value) });
    const remind = document.getElementById("questionReminderMinutes");
    if (remind) {
      remind.value = policy.question_reminder_minutes;
      remind.onchange = () => sendControl("notification_policy_set", { questionReminderMinutes: Number(remind.value) });
    }
    box.textContent = "";
    for (const service of policy.services || []) {
      const entry = (policy.entries || []).find((e) => e.service === service && !e.chat && e.account !== "self");
      const row = document.createElement("div");
      row.className = "settings-field";
      const label = document.createElement("label");
      label.textContent = service;
      const select = document.createElement("select");
      for (const [value, text] of [["report", "Tell me as they come"], ["digest", "Collect into a digest"], ["important", "Tell only what is important"], ["silent", "Do not tell me"]]) {
        select.add(new Option(text, value));
      }
      select.value = entry ? entry.mode : "report";
      select.addEventListener("change", () => sendControl("notification_policy_set", { service, mode: select.value }));
      row.append(label, select);
      box.append(row);
    }
  }
  const voiceAutoSend = document.getElementById("voiceAutoSend");
  const continuousDialogueEnabled = document.getElementById("continuousDialogueEnabled");
  continuousDialogueEnabled.addEventListener("change", () => {
    sendControl("continuous_dialogue_set", { enabled: continuousDialogueEnabled.checked });
  });
  const visualModeEnabled = document.getElementById("visualModeEnabled");
  const visualModeUnavailableHint = document.getElementById("visualModeUnavailableHint");
  visualModeEnabled.addEventListener("change", () => {
    visualModeState.enabled = visualModeEnabled.checked;
    sendControl("visual_mode_set", { enabled: visualModeEnabled.checked });
    if (!visualModeEnabled.checked) dismissVisualWindow();
  });

  const localSttEnabled = document.getElementById("localSttEnabled");
  const localSttUnavailableHint = document.getElementById("localSttUnavailableHint");
  localSttEnabled.addEventListener("change", () => {
    sendControl("local_stt_set", { enabled: localSttEnabled.checked });
  });

  // Populated from "visual_mode_get" (settings check + startup fetch below) and
  // kept live by the "visual_mode_config" push the backend sends once at Caroline's
  // own startup (see server.ts's OutEvent doc comment) -- playOneSpeech reads this
  // to decide whether a given voice reply should go to the native Visual Mode
  // window instead of the in-page <audio> player.
  let visualModeState = { enabled: false, available: false };

  let ws = null;
  let turnsInFlight = 0;
  let pendingAttachments = []; // [{name, mimeType, dataBase64}]
  // One entry per turn that's been sent but hasn't had its "result" yet, in
  // the order they were sent -- the backend/SDK process turns strictly in
  // that same order (one input stream, one query() loop), so the oldest
  // entry here always corresponds to whichever turn is currently producing
  // output. Needed because sending is no longer blocked while busy: without
  // this, a second message sent before the first's result arrives would
  // stomp on the first turn's in-progress voice-playback bookkeeping.
  let turnQueue = [];

  // Everything that used to be three separate displays (header connection
  // text, in-chat system banners, the tool-status heartbeat strip) now goes
  // through this one bottom status bar -- per explicit design ask, a single
  // consolidated place instead of scattered status text. Most messages
  // (connection state, the tool heartbeat) are persistent until explicitly
  // replaced; a one-off banner (a transcription error, a file that was too
  // large, etc.) is transient -- it shows briefly, then the bar reverts to
  // whatever connection status text was showing before it, same idea as a
  // toast notification.
  let lastConnText = "connecting…";
  let statusBarRevertTimer = null;

  // Backend-authoritative status (2026-09-11), per explicit instruction:
  // "четыре режима: готов, работаю, не готов но сам восстановлюсь, ошибка
  // которую сам восстановить не смогу" -- ONE value the backend computes
  // (see chat_session.py's _compute_public_status) and publishes as
  // {type:"status", state, reason}, replacing the old caroline_status/
  // system_notice/turnQueue-length-driven busy inference that kept
  // producing new corner cases (a lamp that wouldn't blink, one that
  // wouldn't turn yellow, a busy state that never got re-armed after a
  // retry...). chat.js no longer infers backend state on its own -- see
  // applyCarolineStatus below, the only place these two are written.
  let carolineStatus = "ready"; // "ready" | "working" | "recovering" | "error"
  let carolineStatusReason = "";
  // "working" only because her executors (sub-agents, background tasks) work after her turn is over (backend kind
  // "executors", PLAN-AKINAKES-AGENTS section 1): the lamp blinks and the status bar says who, but there is no turn
  // of hers to time or self-heal. Stop is shown: it stops what they do.
  let carolineExecutorsOnly = false;
  let carolineExecutors = 0;   // how many executors of this tab run now (backend agent_registry), for the counter

  function setStatusBarText(text, transientMs) {
    statusBarText.textContent = text;
    if (statusBarRevertTimer) {
      clearTimeout(statusBarRevertTimer);
      statusBarRevertTimer = null;
    }
    if (transientMs) {
      statusBarRevertTimer = setTimeout(() => {
        statusBarText.textContent = lastConnText;
        statusBarRevertTimer = null;
      }, transientMs);
    }
  }

  // Lamp (backend/connection): red = carolineStatus "error" (genuinely
  // blocked -- billing/balance, needs the user to act), yellow = either the
  // WebSocket itself is down, or carolineStatus is "recovering" (backend
  // knows it's broken and is fixing itself -- dehydration restart, a
  // rate/session-window limit, hang recovery...), green = "ready",
  // green-blinking = "working". Straight switch on the one backend-reported
  // value plus the client's own transport state -- no other client-side
  // inference.
  function updateBackendLamp() {
    let color;
    if (!wsConnected) color = "yellow";
    else if (carolineStatus === "error") color = "red";
    else if (carolineStatus === "recovering") color = "yellow";
    else if (carolineStatus === "working") color = "green-blink";
    else color = "green";
    lampBackend.className = "lamp lamp-" + color;
    // The same lamp on this tab in the tab strip around the page (chrome://caroline), told when its colour changes.
    if (color !== postedLamp) {
      postedLamp = color;
      if (window.chrome?.webview) window.chrome.webview.postMessage({ type: "tab_lamp", tabId, lamp: color });
    }
  }
  var postedLamp = null;   // var: updateBackendLamp may run before this line has (no temporal dead zone)

  // Tracks the actual WebSocket connection only -- NOT the same thing as
  // carolineStatus, which also goes "error" for in-app notices (a depleted
  // API/subscription balance) that have nothing to do with whether this page
  // can reach the backend. Confirmed live (2026-09-03): hitting the monthly
  // Claude subscription limit used to disable the input field right along
  // with a dead-socket state -- even though the WS was fine and the user
  // could see and read the notice just fine.
  let wsConnected = false;

  function baselineStatusText() {
    if (!wsConnected) return "reconnecting…";
    if (carolineStatus === "error") return carolineStatusReason || "Something needs your attention.";
    if (carolineStatus === "recovering") return carolineStatusReason || "Recovering…";
    if (carolineExecutorsOnly) return carolineStatusReason || "Executor working…";
    // Bug fix (2026-09-16), per explicit instruction ("при исчерпании
    // баланса... высвечивалась на статус-баре"): "ready"/"working" used
    // to hardcode away carolineStatusReason entirely -- fine for every
    // OTHER case (those two states never carried a reason before), but
    // chat_session.py's _compute_public_status now can attach a non-
    // blocking note (an exhausted SquirrelWisdom/OpenRouter balance) even
    // while the tab is otherwise perfectly ready/working. Appended, not
    // replacing "connected" -- this is informational, not a real status
    // change.
    return carolineStatusReason ? `connected -- ${carolineStatusReason}` : "connected";
  }

  // The one place that pushes carolineStatus/wsConnected out to every piece
  // of UI that depends on them (lamp, status-bar baseline text, Stop button,
  // input/mic enabled state). Called after either one changes.
  function refreshConnectionUi() {
    lastConnText = baselineStatusText();
    // Don't stomp the live tool-heartbeat line ("Working… (Ns)") -- it
    // repaints itself every 5s regardless, and stopHeartbeat() already
    // reverts to whatever lastConnText holds once a turn actually ends.
    if (!heartbeatTimer) setStatusBarText(lastConnText);
    updateBackendLamp();
    updateStopBtnVisibility();
    // Per explicit correction (2026-09-03): only the input field (and voice
    // input -- sending a transcribed message has the exact same "nowhere to
    // send it yet" problem while not connected, confirmed live as a gap the
    // text field's own disabling missed) gets disabled while not connected --
    // the rest of the UI (tab strip, menu, everything else) must stay fully
    // usable the whole time. A previous version blocked the ENTIRE main
    // window instead; that was wrong and has been removed (see App.xaml.cs).
    //
    // "not connected" here means the WS itself, not carolineStatus -- an
    // SDK/billing/limit problem (also surfaced via carolineStatus "error")
    // is a reason to show a red lamp, not a reason to stop the user typing.
    inputEl.disabled = !wsConnected;
    micBtn.disabled = !wsConnected;
  }

  // The ONLY place carolineStatus/carolineStatusReason get written --
  // called from the backend's own {type:"status"} message. Per explicit
  // instruction (2026-09-11): the lamp/heartbeat/Stop button now render
  // exactly what the backend says, nothing inferred client-side.
  // True while this tab has raised the native "no chat source at all"
  // dialog (see below) and it hasn't been resolved yet -- without this,
  // every subsequent turn that also comes back "not logged in" (nothing
  // auto-retries this kind, unlike billing_blocked/limited) would pop the
  // dialog again on every turn.
  let noChatSourceDialogShown = false;

  function applyCarolineStatus(state, reason, kind, executors) {
    console.log(`[caroline] status state=${state} reason=${JSON.stringify(reason)} kind=${kind} (was ${carolineStatus})`);
    const wasWorking = carolineStatus === "working" && !carolineExecutorsOnly;   // her own turn, not only executors
    const executorsCount = executors | 0;
    if (executorsCount !== carolineExecutors) { carolineExecutors = executorsCount; renderAgents(lastAgentsData); }
    carolineExecutorsOnly = state === "working" && kind === "executors";
    if (kind === "not_logged_in" && !noChatSourceDialogShown) {
      // Bug fix (2026-09-12): this used to be silent -- state="error" alone
      // turns the lamp red and updates the status-bar text, but a user who
      // isn't looking at the lamp right then would see nothing at all. This
      // is the one case that will NEVER self-heal without the user acting
      // (billing_blocked/limited both do, via the backend's own
      // _schedule_api_retry), so it gets a real modal, once per tab session.
      noChatSourceDialogShown = true;
      if (window.chrome?.webview) {
        window.chrome.webview.postMessage({ type: "no_chat_source_error", reason });
      }
    } else if (kind !== "not_logged_in" && noChatSourceDialogShown) {
      // Confirmed live (2026-09-12): signing in via Settings resolves this
      // WITHOUT an app restart -- the very next turn just works, since
      // resolve_mode() re-checks `claude auth status`/the pasted key fresh
      // every time. Tell the native side to drop its blocking overlay too,
      // or the user would be stuck staring at a stale error screen despite
      // being fully unblocked underneath it.
      noChatSourceDialogShown = false;
      if (window.chrome?.webview) {
        window.chrome.webview.postMessage({ type: "no_chat_source_resolved" });
      }
    }
    if (state === "recovering" && carolineStatus !== "recovering" && turnQueue.length > 0) {
      // Bug fix carried over from the old caroline_status "restarting"
      // handler (2026-09-10): an internal session restart mid-turn
      // (dehydration, a rate/session-window limit, hang recovery...) means
      // whatever partial assistantText the still-open turnQueue head
      // already accumulated belongs to a query() that's being thrown away
      // and replayed -- collapse to one fresh placeholder so the eventual
      // real reply's TTS text doesn't get the old partial text glued onto
      // the front of it.
      turnQueue = [{ isVoice: false, assistantText: "", spoken: false }];
    } else if (state === "error") {
      // Genuinely blocked (e.g. depleted balance) -- nothing still running
      // will ever produce a "result" until the user acts, unlike
      // "recovering" which resolves on its own. Same as the old
      // system_notice handler's turnQueue = [].
      turnQueue = [];
    }
    carolineStatus = state;
    carolineStatusReason = reason || "";
    refreshConnectionUi();
    const turnWorking = state === "working" && !carolineExecutorsOnly;
    if (turnWorking && !wasWorking) startHeartbeat();
    else if (!turnWorking && wasWorking) { stopHeartbeat(); refreshConnectionUi(); }
  }


  let stuckToEnd = true;   // the chat stands at its end (see below)
  function scrollToEnd() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
    stuckToEnd = true;
  }

  // A tab opened again stands at its end (the owner, 2026-12-30). RoCat's tab strip hides the other tabs' frames (display:none):
  // a hidden chat has no size, so the scrolls of what came while it was hidden did nothing, and it came back where it was.
  // A picture or a video that finishes loading after its bubble was scrolled to keeps a chat that stood at its end there.
  messagesEl.addEventListener("scroll", () => {
    stuckToEnd = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 40;
  });
  let shownHeight = messagesEl.clientHeight;
  new ResizeObserver(() => {
    const h = messagesEl.clientHeight;
    if (h > 0 && shownHeight === 0) scrollToEnd();
    shownHeight = h;
  }).observe(messagesEl);
  for (const kind of ["load", "loadedmetadata"]) {
    messagesEl.addEventListener(kind, () => { if (stuckToEnd) scrollToEnd(); }, true);
  }

  // Persists the *displayed* transcript across app restarts, in this
  // WebView2 profile's localStorage (the profile itself is already
  // persistent -- see MainWindow's CoreWebView2Environment userDataFolder).
  // The model's own memory of the conversation persists separately via the
  // backend's own per-tab resume session id (see server.ts) -- this is just
  // so the UI isn't blank on reopen. Capped so it can't grow unbounded.
  // Keyed by tabId -- all tabs share one WebView2 profile/origin, so without
  // this every tab would read/overwrite the exact same localStorage entry.
  const TRANSCRIPT_KEY = `caroline:transcript:${tabId}`;
  const TRANSCRIPT_MAX = 300;
  // Exact-mirror source for the phone companion app (explicit instruction,
  // 2026-09-26: "what the desktop doesn't show, don't sync"): this page's own
  // visible transcript is the only thing that knows what the user actually
  // sees, so it reports its latest entries to the backend (debounced), which
  // mirrors exactly those to the phone.
  const VISIBLE_SYNC_MAX = 200;
  const VISIBLE_ATTACHMENT_MAX_BYTES = 20 * 1024 * 1024;
  // attIds whose bytes this page already handed to the backend (it keeps them
  // on disk, so they only need to travel once per page session).
  const sentAttachmentIds = new Set();
  let visibleSyncTimer = null;
  function scheduleVisibleTranscriptSync() {
    if (visibleSyncTimer) clearTimeout(visibleSyncTimer);
    visibleSyncTimer = setTimeout(() => {
      visibleSyncTimer = null;
      void reportVisibleTranscript();
    }, 800);
  }
  async function reportVisibleTranscript() {
    try {
      if (typeof ws === "undefined" || !ws || ws.readyState !== WebSocket.OPEN) return;
      const entries = [];
      for (const e of loadTranscript().slice(-VISIBLE_SYNC_MAX)) {
        const attachments = [];
        for (const a of e.attachments || []) {
          const out = { name: a.name, mimeType: a.mimeType };
          if (a.attId) {
            out.attId = a.attId;
            if (!sentAttachmentIds.has(a.attId)) {
              sentAttachmentIds.add(a.attId);
              const blob = await loadAttachmentBlob(a.attId);
              if (blob && blob.dataBase64) {
                // base64 length * 3/4 ~= real bytes
                if (blob.dataBase64.length * 0.75 <= VISIBLE_ATTACHMENT_MAX_BYTES) out.dataBase64 = blob.dataBase64;
                else out.tooLarge = true;
              }
            }
          }
          attachments.push(out);
        }
        entries.push({ role: e.role, text: e.text, ts: e.ts, attachments });
      }
      sendControl("visible_transcript_set", { entries });
    } catch { /* best effort -- the phone mirror must never break the chat */ }
  }

  // IndexedDB-backed attachment blob store. Bug fix (2026-09-09): localStorage's
  // own ~5-10MB quota can't hold real image/video bytes across many messages,
  // so saveTranscriptEntry only ever kept {name, mimeType} there -- confirmed
  // live as the actual cause of a real, just-sent image permanently losing its
  // inline preview (reduced to a bare filename chip forever) the moment the
  // page reloads, which an exceptionally restart-heavy night made very visible
  // very often. IndexedDB has no comparable ceiling for this, so the full
  // attachment (including dataBase64) is kept there instead, keyed by a small
  // id that DOES fit in the lightweight localStorage list.
  const ATTACHMENT_DB_NAME = "carolineAttachments";
  const ATTACHMENT_STORE = "blobs";
  let attachmentDbPromise = null;
  function openAttachmentDb() {
    if (!attachmentDbPromise) {
      attachmentDbPromise = new Promise((resolve, reject) => {
        try {
          const req = indexedDB.open(ATTACHMENT_DB_NAME, 1);
          req.onupgradeneeded = () => req.result.createObjectStore(ATTACHMENT_STORE);
          req.onsuccess = () => resolve(req.result);
          req.onerror = () => reject(req.error);
        } catch (err) { reject(err); }
      });
    }
    return attachmentDbPromise;
  }
  async function saveAttachmentBlob(id, attachment) {
    try {
      const db = await openAttachmentDb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(ATTACHMENT_STORE, "readwrite");
        tx.objectStore(ATTACHMENT_STORE).put(attachment, id);
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
    } catch (err) { console.error("[caroline] saveAttachmentBlob failed (ignored):", err); }
  }
  async function loadAttachmentBlob(id) {
    try {
      const db = await openAttachmentDb();
      return await new Promise((resolve, reject) => {
        const tx = db.transaction(ATTACHMENT_STORE, "readonly");
        const req = tx.objectStore(ATTACHMENT_STORE).get(id);
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => reject(req.error);
      });
    } catch (err) { console.error("[caroline] loadAttachmentBlob failed (ignored):", err); return null; }
  }

  // Per explicit instruction (2026-11-17): a "[System note: ...]" is Caroline's own service text to the model (the watchdog's interrupt note, a
  // recovery or engine-switch note) and must NEVER be shown as a bubble, live or replayed, whatever path brought it (the marker the server
  // puts on such turns can be lost on the way). Structural: the text opens with it, after the optional "[Sent: ...]" stamp.
  const SYSTEM_NOTE_RE = /^\s*(?:\[Sent:[^\]]*\]\s*)?\[System note:/i;
  function isLeakedInternalText(text) {
    return typeof text === "string" && (
      text.includes("[[NO_UPDATE]]") || text.includes("PreCompact callback") || text.includes("[[caroline-internal-turn]]") || SYSTEM_NOTE_RE.test(text)
    );
  }

  function loadTranscript() {
    try {
      const raw = localStorage.getItem(TRANSCRIPT_KEY);
      const list = raw ? JSON.parse(raw) : [];
      // Per explicit instruction (2026-09-10): scrub the [[NO_UPDATE]]
      // sentinel out of ALREADY-STORED history too, not just new messages
      // (see the server-side strip). A no-update turn that leaked into the
      // transcript before the filters existed should not keep rendering.
      // Substring match, same as the other filters. Re-persist only when
      // something was actually removed, so this is a cheap idempotent
      // self-heal on every load.
      //
      // Same idea (2026-09-29), per explicit instruction: the CLI's own
      // "PreCompact callback" recap -- a raw <analysis>/<summary> block --
      // leaked into chat as a real reply before chat_session.py's own fix
      // (forced_compaction_result_pending now covers native auto-
      // compaction, not just our forced "/compact"). That fix only stops
      // NEW leaks; one already sat in this tab's stored transcript since
      // before it deployed and kept re-rendering on every load. "PreCompact
      // callback" is a stable, structurally-generated phrase (see
      // compact_continuation_is_genuine_instruction() server-side) no real
      // user or Caroline reply would ever contain -- safe as a substring
      // match, same as NO_UPDATE above.
      //
      // Same again (2026-10-26): a Caroline-internal turn (the startup
      // greeting nudge) was recovered via get_history as a user bubble and
      // persisted here before history.py learned to drop it.
      const cleaned = list.filter((e) => !isLeakedInternalText(e && e.text));
      if (cleaned.length !== list.length) {
        try { localStorage.setItem(TRANSCRIPT_KEY, JSON.stringify(cleaned)); } catch { /* quota/private mode */ }
      }
      return cleaned;
    } catch {
      return [];
    }
  }

  function saveTranscriptEntry(role, text, attachments, ts) {
    try {
      const list = loadTranscript();
      const lightAttachments = (attachments || []).map((a, idx) => {
        const meta = { name: a.name, mimeType: a.mimeType };
        if (a.dataBase64) {
          // Real bytes go to IndexedDB (fire-and-forget -- never block the
          // send/render path on this), only a small pointer stays here.
          const attId = `${ts}_${idx}_${Math.random().toString(36).slice(2, 8)}`;
          meta.attId = attId;
          void saveAttachmentBlob(attId, { name: a.name, mimeType: a.mimeType, dataBase64: a.dataBase64 });
        }
        return meta;
      });
      list.push({ role, text, attachments: lightAttachments, ts });
      while (list.length > TRANSCRIPT_MAX) list.shift();
      localStorage.setItem(TRANSCRIPT_KEY, JSON.stringify(list));
      scheduleVisibleTranscriptSync();
    } catch { /* private-browsing/quota -- transcript just won't survive a restart */ }
  }

  // Set once a get_history request has been sent (see connect()'s "open"
  // handler below) -- sendControl needs an open WS, which isn't ready yet
  // at replayTranscript()'s own call time (before connect()), and this
  // also stops a reconnect from re-requesting it every time.
  let historyRequested = SETTINGS_VIEW;   // the settings tab has no conversation

  // Inside a browser (chrome:// or ferret://) the page is made again while Caroline keeps running: saying the conversation was
  // "restored" reads as if she had been restarted. Only her own window says it, where a new page does mean a new start.
  function addRestoredLine() {
    if (location.protocol === "chrome:" || location.protocol === "ferret:") return;
    addStatusLine("— earlier conversation restored —");
  }

  async function replayTranscript() {
    const entries = loadTranscript();
    for (const entry of entries) {
      let attachments = entry.attachments;
      if (attachments && attachments.some((a) => a.attId)) {
        attachments = await Promise.all(attachments.map(async (a) => {
          if (!a.attId) return a;
          const blob = await loadAttachmentBlob(a.attId);
          return blob ? { name: blob.name, mimeType: blob.mimeType, dataBase64: blob.dataBase64 } : a;
        }));
      }
      addBubble(entry.role, entry.text, attachments, { persist: false, ts: entry.ts });
    }
    if (entries.length > 0) {
      addRestoredLine();
    }
  }

  function formatTimestamp(ts) {
    if (!ts) return "";
    const d = new Date(ts);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  // Tracks the calendar day of the last bubble actually rendered, across
  // both replayed history and live messages -- a fresh day (including one
  // that arrives mid-session, past midnight) gets a "Today"/"Yesterday"/
  // full-date separator line, same idea as most chat apps.
  let lastBubbleDateKey = null;

  function dateSeparatorLabelIfNeeded(ts) {
    if (!ts) return null;
    const d = new Date(ts);
    const key = d.toDateString();
    if (key === lastBubbleDateKey) return null;
    lastBubbleDateKey = key;

    const today = new Date();
    const yesterday = new Date(today);
    yesterday.setDate(today.getDate() - 1);
    if (key === today.toDateString()) return "Today";
    if (key === yesterday.toDateString()) return "Yesterday";
    return d.toLocaleDateString([], { weekday: "long", year: "numeric", month: "long", day: "numeric" });
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
  }

  // Issue #2 (2026-10-24): escapeHtml leaves quotes as they are, and
  // decodeURIComponent brings back raw quotes and tags -- either one put into an
  // attribute could close it and add a handler. Every value renderMarkdown puts
  // into an attribute goes through attrValue: the text it stands for (the
  // escaped markdown source, entities undone) escaped for an attribute.
  function unescapeHtml(text) {
    const area = document.createElement("textarea");
    area.innerHTML = text;
    return area.value;
  }

  function attrEscape(raw) {
    return String(raw).replace(/&/g, "&amp;").replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function attrValue(text) {
    return attrEscape(unescapeHtml(text));
  }

  // "image" or "video" for a file the chat can show by itself, by its extension; "" for any other.
  function mediaKind(path) {
    const ext = (String(path).split(/[\\/]/).pop() || "").match(/\.([A-Za-z0-9]{1,5})$/)?.[1]?.toLowerCase() || "";
    if (["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "avif", "ico"].includes(ext)) return "image";
    if (["mp4", "m4v", "webm", "ogv", "mov", "mkv"].includes(ext)) return "video";
    return "";
  }

  // A malformed %-escape stays as it was written instead of throwing.
  function safeDecodeURIComponent(text) {
    try {
      return decodeURIComponent(text);
    } catch (e) {
      return text;
    }
  }

  // Minimal markdown -> HTML: bold, italic, inline code, links, headings,
  // and "- "/"* " bullet lines. Not a full parser -- covers what Claude's
  // replies actually use. Escapes HTML first so nothing in the model's
  // output (or a page it quotes) can inject markup.
  function renderMarkdown(text) {
    let html = escapeHtml(text);

    // Images/links/code are pulled out into placeholder tokens FIRST and
    // substituted back in at the very end -- NOT just reordered ahead of
    // bold/italic, which was tried and confirmed still broken: every
    // .replace() call below scans the ENTIRE current string, so even
    // running the image rule "first" doesn't protect its own output from
    // the _italic_ rule a few lines later -- it still finds the
    // underscores inside the already-inserted <img src="assets/caroline_
    // looks/...png"> and mangles them into <em> tags, corrupting the URL
    // (confirmed live via DevTools: the resolved src literally contained
    // "caroline%3Cem%3Elooks"). Placeholders contain no markdown-special
    // characters at all, so nothing later can touch them.
    const placeholders = [];
    function stash(html_) {
      const token = ` P${placeholders.length} `;
      placeholders.push(html_);
      return token;
    }

    html = html.replace(/```([\s\S]*?)```/g, (_, code) => stash(`<pre><code>${code}</code></pre>`));
    html = html.replace(/`([^`]+)`/g, (_, code) => stash(`<code>${code}</code>`));

    // Bug fix (2026-09-13), per explicit instruction ("не намеренное
    // ограничение, а лютейший баг"): used to match ONLY assets/-prefixed
    // paths (Caroline's own shipped reference photos), so any OTHER local
    // image she found/generated/was handed rendered as broken, literal
    // Markdown text instead of actually showing -- confirmed live,
    // repeatedly, as a real failure with no feedback to the model that it
    // hadn't worked. Now matches ANY local path: assets/ still resolves
    // directly (relative to this page's own origin, unchanged), anything
    // else is rewritten to a request against the backend's own new
    // /api/local-file endpoint (main.py), which just reads and returns
    // the file's raw bytes -- no path restriction, per explicit
    // instruction ("любой абсолютный путь на диске"). Deliberately still
    // not a remote http(s) URL -- that's a different, unrelated risk
    // (loading arbitrary external images) this change isn't about.
    html = html.replace(/!\[([^\]]*)\]\(([^\s)"']+)\)/g, (_, alt, rawSrc) => {
      let src = rawSrc;
      // Bug fix (2026-09-13), confirmed live: the model referenced a real
      // Downloads-folder file as "assets/../../../../Downloads/foo.png" --
      // literally starting with "assets/" (so this check used to treat it
      // as a safe, direct shipped-photo reference and left it untouched),
      // but a "../"-riddled path is never a genuine assets/ reference; it
      // resolved to nothing anywhere (confirmed zero /api/local-file
      // requests logged for it) and rendered as a silently broken image.
      // Any ".." in the path means it's NOT a clean assets/ reference,
      // whatever it starts with -- always route those through the local-
      // file endpoint instead, same as any other real local path.
      if (!src.startsWith("assets/") || src.includes("..")) {
        const localPath = src.startsWith("file:///") ? safeDecodeURIComponent(unescapeHtml(src.slice(8))) : unescapeHtml(src);
        src = `http://127.0.0.1:${port}/api/local-file?path=${encodeURIComponent(localPath)}`;
      }
      return stash(`<img class="chat-photo" alt="${attrValue(alt)}" title="${attrValue(alt)}" src="${src === rawSrc ? attrValue(src) : attrEscape(src)}" />`);
    });

    // A local document link -- clicking it asks the backend to open it in
    // the OS default app (see the "open_file" control op) rather than
    // trying to navigate the page itself to a file:// URL.
    //
    // 2026-11-24, explicit instruction: a file Caroline gives the person is
    // always downloadable right from the chat. Every file link gets a ⬇ that
    // fetches the bytes over this tab's own WebSocket (control op
    // file_download, in chunks) -- the one channel every host has, the
    // Ferret editor's included, where her backend's HTTP is not reachable.
    // Where the host has no desktop to open a file on (window.
    // carolineDownloadOnly, set by the editor's bridge) the link itself
    // downloads too. A path with spaces may be written <file:///...>.
    // project:<path> (a file of the open Ferret project) and ferret-build:fex
    // (the project's game, built on click) are the host's: the click goes to
    // the native host, which downloads it.
    // The href is an absolute address that downloads the file as it stands: copying the link or opening it in a new
    // tab must not give an address of the chat page itself. A click still goes through the control ops below. In the
    // editor her HTTP is not reachable, so there the link stays a click-only one.
    const fileHref = (path) => window.carolineDownloadOnly ? "#"
      : attrEscape(`http://127.0.0.1:${port}/api/local-file?download=1&path=${encodeURIComponent(path)}`);
    const fileLink = (label, path) => {
      const raw = safeDecodeURIComponent(unescapeHtml(path));
      const p = attrEscape(raw);
      const href = fileHref(raw);
      // A folder (a trailing slash of any kind, or a last segment without an extension): the click opens it in Explorer/
      // Finder (open_file); no download button, the link itself lists it. The backend takes any slash form (2026-12-28).
      if (/[\\/]$/.test(raw) || !/\.[A-Za-z0-9]{1,8}$/.test(raw.split(/[\\/]/).pop() || "")) {
        return stash(`<span class="file-ref"><a href="${href}" class="doc-link" data-path="${p}" data-folder="1">📁 ${label}</a></span>`);
      }
      // A picture or a video is shown in the chat itself, under its link (2026-12-29); where her HTTP is not reachable
      // (the editor) there is nothing to show it from, the link stays.
      const kind = mediaKind(raw);
      const src = kind && !window.carolineDownloadOnly
        ? attrEscape(`http://127.0.0.1:${port}/api/local-file?path=${encodeURIComponent(raw)}`) : "";
      const preview = !src ? ""
        : kind === "image" ? `<img class="chat-photo file-preview" data-path="${p}" alt="${attrValue(label)}" title="${attrValue(label)}" src="${src}" />`
        : `<video class="chat-photo file-preview" data-path="${p}" controls preload="metadata" src="${src}"></video>`;
      return stash(`<span class="file-ref"><a href="${href}" class="doc-link" data-path="${p}">${kind === "image" ? "🖼️" : kind === "video" ? "🎬" : "📄"} ${label}</a> <a href="${href}" class="file-download" data-path="${p}" title="Download">⬇</a>${preview}</span>`);
    };
    html = html.replace(/\[([^\]]+)\]\(&lt;file:\/\/\/(.+?)&gt;\)/g, (_, label, path) => fileLink(label, path));
    html = html.replace(/\[([^\]]+)\]\(file:\/\/\/([^\s)"']+)\)/g, (_, label, path) => fileLink(label, path));
    html = html.replace(/\[([^\]]+)\]\((?:&lt;)?(project|ferret-build):(.*?)(?:&gt;)?\)/g,
      (_, label, kind, target) => stash(`<a href="#" class="host-download" data-kind="${kind}" data-target="${attrEscape(safeDecodeURIComponent(unescapeHtml(target)))}" title="Download">⬇ ${label}</a>`));

    html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      (_, label, url) => stash(`<a href="${attrValue(url)}" target="_blank" rel="noopener">${label}</a>`));
    // Any other link target is a file on her machine (C:\..., /D:/..., /home/..., a path in her workspace) or a web
    // address written without its scheme. Left alone, the browser would read it against the chat page's own address.
    html = html.replace(/\[([^\]\n]+)\]\((?:&lt;(.+?)&gt;|([^()\n]*(?:\([^()\n]*\))?[^()\n]*))\)/g, (whole, label, angled, plain) => {
      const target = (angled || plain || "").trim();
      if (!target || target.startsWith("#") || /^(mailto|tel|data):/i.test(target)) return whole;
      if (/^(www\.|[\w-]+(\.[\w-]+)*\.(com|org|net|ru|io|ai|dev|info)(\/|$))/i.test(target)) {
        return stash(`<a href="${attrValue("https://" + target)}" target="_blank" rel="noopener">${label}</a>`);
      }
      const isPath = /^(file:|sandbox:|[a-z]:[\\/]|\/|\\\\|~\/|\.{1,2}[\\/])/i.test(target) || /\.[a-z0-9]{1,8}$/i.test(target);
      return isPath ? fileLink(label, target.replace(/^(sandbox:|file:\/\/(?=[^/]))/i, "")) : whole;
    });
    // Bare URLs not already wrapped in an <a> tag from the rule above.
    // Bug fix (2026-09-11): confirmed live -- "*"/"_" weren't excluded, so
    // a bare URL wrapped in **bold** or _italic_ (no [text](url) syntax,
    // just raw asterisks around a raw URL) had its CLOSING marker(s)
    // greedily swallowed into the URL match itself (protected from every
    // later rule once stashed) -- the opening marker was then left as a
    // literal, unpaired "**"/"_" on screen with nothing left to match it
    // against, right next to an otherwise-correctly-rendered link.
    // Excluding both from the URL body lets them terminate the match
    // normally, so the bold/italic rules below still see a real matched
    // pair (the placeholder token itself is markdown-special-character-free).
    html = html.replace(/(^|[^"'>])(https?:\/\/[^\s<*_]+)/g,
      (_, pre, url) => pre + stash(`<a href="${attrValue(url)}" target="_blank" rel="noopener">${url}</a>`));

    html = html.replace(/^###\s+(.+)$/gm, "<h4>$1</h4>");
    html = html.replace(/^##\s+(.+)$/gm, "<h3>$1</h3>");
    html = html.replace(/^#\s+(.+)$/gm, "<h2>$1</h2>");

    // Bug fix (2026-10-18), confirmed live: a message with two unrelated
    // file paths on separate lines, each containing exactly one underscore
    // (e.g. "...\tunnel_cat\..." twice), rendered with both underscores
    // swallowed and everything between them -- including the newline --
    // turned italic. [^_]+ (and [^*]+) matched across the WHOLE string,
    // including line breaks, so the regex paired the first path's
    // underscore with the SECOND path's underscore as an open/close pair,
    // neither of which was ever meant as emphasis. Two independent fixes,
    // both needed:
    //  1. Exclude newlines from the matched content ([^_\n]+ / [^*\n]+) --
    //     emphasis never spans a line break in any Markdown dialect, so
    //     this alone stops cross-line pairing.
    //  2. Require a non-word character (or string/line boundary) on both
    //     OUTER sides of underscore emphasis specifically -- GFM's own
    //     "intraword underscore" rule, there precisely so identifiers like
    //     snake_case_names or file paths are never touched even on a
    //     SINGLE line. \w already includes "_", so this one pair of
    //     lookaround assertions covers both "don't open on a preceding
    //     letter/digit" and "don't open next to another underscore".
    //     Asterisk emphasis intentionally keeps allowing intraword matches
    //     (unlike underscore, that's standard Markdown behavior, not a bug) --
    //     only the newline exclusion applies to it.
    html = html.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/(?<!\w)__([^_\n]+)__(?!\w)/g, "<strong>$1</strong>");
    html = html.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, "<em>$1</em>");
    html = html.replace(/(?<!\w)_([^_\n]+)_(?!\w)/g, "<em>$1</em>");

    // GFM-style pipe tables (| a | b |\n| --- | --- |\n| c | d |). Run AFTER
    // bold/italic so cell text already has its inline formatting resolved
    // (placeholders from the code/link/image rules above are plain tokens
    // with no "|" in them, so splitting rows on "|" is safe either way).
    // Confirmed live (2026-09-01): Caroline kept sending raw "| a | b |"
    // text that rendered as literal pipe characters instead of a table --
    // this was previously never actually parsed at all.
    html = convertMarkdownTables(html);

    // "- item" / "* item" lines -> <li>, consecutive runs wrapped in <ul>.
    html = html.replace(/^[-*]\s+(.+)$/gm, "<li>$1</li>");
    html = html.replace(/(<li>[\s\S]*?<\/li>\n?)+/g, (m) => `<ul>${m}</ul>`);

    // Put the protected HTML back, last -- after this, nothing else touches it.
    html = html.replace(/ P(\d+) /g, (_, i) => placeholders[Number(i)]);

    return html;
  }

  function splitTableRow(line) {
    let t = line.trim();
    if (t.startsWith("|")) t = t.slice(1);
    if (t.endsWith("|")) t = t.slice(0, -1);
    return t.split("|").map((c) => c.trim());
  }

  // A separator row is only "-", ":", "|" and whitespace, with at least one
  // dash -- distinguishes it from an ordinary row that merely starts with "|".
  function isTableSeparatorRow(line) {
    return /^[\s|:-]+$/.test(line) && line.includes("-");
  }

  function convertMarkdownTables(html) {
    const lines = html.split("\n");
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const header = lines[i];
      const sep = lines[i + 1];
      if (header && header.trim().startsWith("|") && sep && isTableSeparatorRow(sep)) {
        const headerCells = splitTableRow(header);
        let j = i + 2;
        const bodyRows = [];
        while (j < lines.length && lines[j].trim().startsWith("|")) {
          bodyRows.push(splitTableRow(lines[j]));
          j++;
        }
        const thead = `<tr>${headerCells.map((c) => `<th>${c}</th>`).join("")}</tr>`;
        const tbody = bodyRows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("");
        out.push(`<table class="md-table"><thead>${thead}</thead><tbody>${tbody}</tbody></table>`);
        i = j;
        continue;
      }
      out.push(header);
      i++;
    }
    return out.join("\n");
  }

  // requestId -> callback, for the find_attachment control op (below).
  let findAttachmentSeq = 0;
  const pendingFindAttachmentRequests = new Map();

  // Per explicit instruction (2026-09-09): "all images/attachments must show
  // in the dialog, even when they only reach the model as links" -- every
  // attachment Caroline receives is saved once, permanently, to
  // workspace/uploads/<uuid>-<name> server-side (independent of anything
  // localStorage/compaction does), so a chip that lost its own payload isn't
  // actually gone, just needs asking the backend to find it again by name +
  // roughly when it was sent (see find_attachment's own doc comment).
  //
  // Bug fix (2026-09-09): confirmed live -- replayTranscript() runs BEFORE
  // connect() (see the bottom of this file), and its own loop is entirely
  // synchronous for any entry without an attId (no IndexedDB lookup to
  // await), so renderAttachment's new auto-recovery path could reach this
  // point while `ws` was still null. sendControl() silently no-ops on a
  // closed/missing socket, so the request never actually left the page and
  // this promise never resolved -- a get_history/localStorage-recovered
  // image looked like it was perpetually "Loading…" with nothing in
  // caroline.log to explain why. Now waits for the same WS this page will
  // use for everything else instead of assuming it's already open.
  function waitForWsOpen() {
    return new Promise((resolve) => {
      const check = () => {
        if (ws && ws.readyState === WebSocket.OPEN) resolve();
        else setTimeout(check, 150);
      };
      check();
    });
  }

  async function fetchAttachment(name, ts) {
    await waitForWsOpen();
    return new Promise((resolve) => {
      const requestId = `find-att-${++findAttachmentSeq}`;
      pendingFindAttachmentRequests.set(requestId, (ok, parsed) => {
        pendingFindAttachmentRequests.delete(requestId);
        resolve(ok && parsed ? parsed : null);
      });
      sendControl("find_attachment", { attachmentName: name, attachmentTs: ts, requestId });
    });
  }

  function tryRecoverAttachment(chip, a, ts) {
    chip.classList.add("attachment-chip-recoverable");
    chip.title = "Click to load this attachment";
    chip.addEventListener("click", async (e) => {
      e.preventDefault();
      chip.title = "Loading…";
      chip.classList.add("attachment-chip-loading");
      const parsed = await fetchAttachment(a.name, ts);
      chip.classList.remove("attachment-chip-loading");
      if (!parsed) {
        chip.title = "Couldn't find this attachment on disk";
        return;
      }
      chip.replaceWith(renderAttachment({ name: a.name, mimeType: parsed.mimeType, dataBase64: parsed.dataBase64 }, ts));
    }, { once: true });
  }

  // True when there's enough to guess this attachment is an image worth
  // showing inline, even before find_attachment resolves its real mimeType
  // (a get_history-recovered attachment only ever carries a bare {name} --
  // see history.ts's extractAttachmentNote -- so the extension is all
  // there is to go on up front).
  function looksLikeImageAttachment(a) {
    const mime = a.mimeType || "";
    if (mime.startsWith("image/")) return true;
    if (mime) return false; // a known non-image type -- don't second-guess it
    return /\.(png|jpe?g|gif|webp|bmp)$/i.test(a.name || "");
  }

  // Per explicit instruction (2026-09-09): "пока не будут нормально, а не
  // плейсхолдерами отображаться картинки — задача не решена" -- a
  // click-to-load chip still counts as a placeholder. For anything that
  // looks like an image, fetch it immediately instead of waiting for a
  // click; only falls back to the manual click-to-retry chip if the backend
  // genuinely can't find the file (deleted, or outside find_attachment's
  // 30-minute match window).
  function autoRecoverImage(placeholder, a, ts) {
    fetchAttachment(a.name, ts).then((parsed) => {
      if (!parsed) {
        const chip = document.createElement("div");
        chip.className = "attachment-chip";
        chip.innerHTML = `<span>🖼️</span><span class="name"></span>`;
        chip.querySelector(".name").textContent = a.name;
        chip.title = "Couldn't auto-load -- click to retry";
        tryRecoverAttachment(chip, a, ts);
        placeholder.replaceWith(chip);
        return;
      }
      placeholder.replaceWith(renderAttachment({ name: a.name, mimeType: parsed.mimeType, dataBase64: parsed.dataBase64 }, ts));
    });
  }

  // Full inline preview when the base64 payload is still in hand (a
  // just-sent attachment, or one just recovered via tryRecoverAttachment);
  // falls back to a clickable-to-recover named chip when it isn't (attachment
  // history reloaded from the transcript before chat.js persisted real bytes
  // to IndexedDB, or a get_history-recovered bubble, which never carries
  // attachment data at all -- see saveTranscriptEntry's own doc comment).
  function renderAttachment(a, ts) {
    const mime = a.mimeType || "";
    if (a.dataBase64 && mime.startsWith("image/")) {
      const img = document.createElement("img");
      img.className = "chat-photo attachment-preview";
      img.alt = a.name;
      img.title = a.name;
      img.src = `data:${mime};base64,${a.dataBase64}`;
      img.addEventListener("click", () => window.open(img.src, "_blank", "noopener"));
      return img;
    }
    if (a.dataBase64 && mime.startsWith("video/")) {
      const video = document.createElement("video");
      video.className = "chat-photo attachment-preview";
      video.controls = true;
      video.src = `data:${mime};base64,${a.dataBase64}`;
      return video;
    }
    // No bytes yet, but this looks like an image -- auto-fetch instead of
    // making the user click a placeholder chip first (see autoRecoverImage's
    // own doc comment).
    if (!a.dataBase64 && ts && looksLikeImageAttachment(a)) {
      const placeholder = document.createElement("div");
      placeholder.className = "attachment-chip attachment-chip-loading";
      placeholder.innerHTML = `<span>🖼️</span><span class="name"></span>`;
      placeholder.querySelector(".name").textContent = a.name;
      placeholder.title = "Loading…";
      autoRecoverImage(placeholder, a, ts);
      return placeholder;
    }
    const chip = document.createElement(a.dataBase64 ? "a" : "div");
    chip.className = "attachment-chip";
    if (a.dataBase64) {
      chip.href = `data:${mime};base64,${a.dataBase64}`;
      chip.download = a.name;
      chip.title = `Open ${a.name}`;
    }
    chip.innerHTML = `<span>${mime.startsWith("image/") ? "🖼️" : "📄"}</span><span class="name"></span>`;
    chip.querySelector(".name").textContent = a.name;
    if (!a.dataBase64 && ts) tryRecoverAttachment(chip, a, ts);
    return chip;
  }

  // Per explicit instruction (2026-09-09): a recovered chat bubble
  // (get_history) that quotes one of the backend's dehydration/archive notes
  // is just a raw file path in prose -- useless to a human who isn't going
  // to go find and open that file by hand. Same regex as dehydrate.ts's
  // exported extractDehydratedFilePath -- must stay in sync with that
  // file's note templates, since chat.js can't import a backend module.
  function extractDehydratedFilePath(text) {
    const m = typeof text === "string" ? text.match(/[Сс]охранен[оа] в файле: (.+?)\. /) : null;
    return m ? m[1] : null;
  }

  let expandRequestSeq = 0;
  const pendingExpandRequests = new Map(); // requestId -> callback(ok, parsedStdout, stderr)

  /** Appends a "show more" link to `containerDiv` that fetches and inserts the referenced dehydrated content right after it, in place. */
  function addExpandLink(containerDiv, filePath) {
    const link = document.createElement("button");
    link.className = "expand-dehydrated-link";
    link.textContent = "Show archived content ▾";
    link.addEventListener("click", () => {
      link.disabled = true;
      link.textContent = "Loading…";
      const requestId = `expand-${++expandRequestSeq}`;
      pendingExpandRequests.set(requestId, (ok, parsed, err) => {
        pendingExpandRequests.delete(requestId);
        if (!ok || !parsed) {
          link.disabled = false;
          link.textContent = "Show archived content ▾ (failed, retry)";
          console.error("expand_dehydrated_ref failed:", err);
          return;
        }
        const insertAfter = (el) => containerDiv.parentNode.insertBefore(el, containerDiv.nextSibling);
        if (parsed.kind === "text") {
          // Insert in original order, each right after the previous one, so
          // the whole archived stretch reads top-to-bottom after the link.
          let anchor = containerDiv;
          for (const entry of parsed.entries) {
            const sub = document.createElement("div");
            sub.className = "bubble " + entry.role + " archived";
            const textDiv = document.createElement("div");
            if (entry.role === "assistant") textDiv.innerHTML = renderMarkdown(entry.text);
            else textDiv.textContent = entry.text;
            sub.appendChild(textDiv);
            anchor.parentNode.insertBefore(sub, anchor.nextSibling);
            anchor = sub;
          }
        } else if (parsed.kind === "media" && parsed.mimeType && parsed.mimeType.startsWith("image/")) {
          const img = document.createElement("img");
          img.className = "archived-image";
          img.src = `data:${parsed.mimeType};base64,${parsed.dataBase64}`;
          insertAfter(img);
        } else {
          const note = document.createElement("div");
          note.className = "bubble system archived";
          note.textContent = `[${parsed.mimeType || "file"} -- open manually: ${filePath}]`;
          insertAfter(note);
        }
        link.remove();
        scrollToEnd();
      });
      sendControl("expand_dehydrated_ref", { filePath, requestId });
    });
    containerDiv.appendChild(link);
  }

  function addBubble(role, text, attachments, opts) {
    // service text is never a bubble, from whichever path it comes (see SYSTEM_NOTE_RE); a detached node keeps the callers working
    if (role === "user" && isLeakedInternalText(text)) return document.createElement("div");
    const ts = (opts && opts.ts) || Date.now();
    if (!opts || opts.persist !== false) saveTranscriptEntry(role, text, attachments, ts);
    const dateLabel = dateSeparatorLabelIfNeeded(ts);
    if (dateLabel) addStatusLine(dateLabel);
    const div = document.createElement("div");
    div.className = "bubble " + role;
    for (const a of attachments || []) {
      div.appendChild(renderAttachment(a, ts));
    }
    const textDiv = document.createElement("div");
    if (role === "assistant") textDiv.innerHTML = renderMarkdown(text);
    else textDiv.textContent = text;
    if (text) div.appendChild(textDiv);

    // Every assistant bubble gets a manual speak button, including
    // voice-originated turns (those ALSO auto-speak once via handleEvent's
    // "result" branch) -- confirmed live this was needed even then: auto-
    // speak only fires once, and without a button there was no way to
    // replay it afterward.
    if (role === "assistant" && text) {
      const speakBtn = document.createElement("button");
      speakBtn.className = "speak-btn";
      speakBtn.textContent = "🔊";
      speakBtn.title = "Read aloud";
      speakBtn.addEventListener("click", () => toggleSpeak(text, speakBtn));
      div.appendChild(speakBtn);
    }

    const timeDiv = document.createElement("div");
    timeDiv.className = "bubble-time";
    timeDiv.textContent = formatTimestamp(ts);
    div.appendChild(timeDiv);

    messagesEl.appendChild(div);
    scrollToEnd();
    return div;
  }

  // requestId -> callback. Both "tts" and "stt" control requests run
  // un-awaited on the backend (see server.ts's ws "message" handler), so
  // several in flight at once can genuinely finish out of request order --
  // confirmed live this broke a plain FIFO shift()-based pairing (a
  // shorter reply's audio finishing synthesis before an earlier, longer
  // one would get matched to the wrong pending entry). Matched by id
  // instead, regardless of arrival order.
  let pendingTtsRequests = new Map();
  let pendingSttRequests = new Map();
  let ttsRequestSeq = 0;
  let sttRequestSeq = 0;

  // Only one "read aloud" plays at a time; anything else requested while
  // one is active/queued waits its turn in speechQueue and plays in the
  // order it was REQUESTED, not the order its synthesis happens to finish
  // -- confirmed live multiple voice-turn replies could otherwise overlap
  // or play back out of order (each queued speak() call used to start
  // playing as soon as its own network round trip came back).
  let activeSpeech = null; // { btn, audio, aborted, resolveQueue }
  let speechQueue = [];
  let speechQueueRunning = false;

  function stopActiveSpeech() {
    if (!activeSpeech) return;
    activeSpeech.aborted = true;
    activeSpeech.btn?.classList.remove("speaking");
    try { activeSpeech.audio?.pause(); } catch {}
    if (activeSpeech.visual && window.chrome?.webview) {
      window.chrome.webview.postMessage({ type: "visual_speech_stop", requestId: activeSpeech.requestId });
      pendingVisualDone.delete(activeSpeech.requestId);
    }
    const resolveQueue = activeSpeech.resolveQueue;
    activeSpeech = null;
    hideVoiceControls();
    resolveQueue?.(); // let the queue move on instead of waiting forever for "ended"/"visual_speech_done"
  }

  // Small playback bar (pause/restart/stop) shown while a reply is being read
  // aloud -- separate from stopActiveSpeech's own manual-🔊-click handling
  // (toggleSpeak): that one only ever stops outright, this adds pause/resume
  // and restart-from-the-beginning too, requested explicitly since the
  // existing controls could only fully stop, never just pause.
  const voiceControlsEl = document.getElementById("voiceControls");
  const voicePauseBtn = document.getElementById("voicePauseBtn");
  const voiceRestartBtn = document.getElementById("voiceRestartBtn");
  const voiceStopBtn = document.getElementById("voiceStopBtn");

  function showVoiceControls() {
    if (voiceControlsEl) voiceControlsEl.hidden = false;
    updateVoicePauseBtnLabel();
  }

  function hideVoiceControls() {
    if (voiceControlsEl) voiceControlsEl.hidden = true;
  }

  function updateVoicePauseBtnLabel() {
    if (!voicePauseBtn) return;
    const paused = !!activeSpeech?.audio?.paused;
    voicePauseBtn.textContent = paused ? "▶" : "⏸";
    voicePauseBtn.title = paused ? "Resume" : "Pause";
  }

  voicePauseBtn?.addEventListener("click", () => {
    if (!activeSpeech?.audio) return;
    if (activeSpeech.audio.paused) activeSpeech.audio.play().catch(() => {});
    else { try { activeSpeech.audio.pause(); } catch {} }
    updateVoicePauseBtnLabel();
  });

  voiceRestartBtn?.addEventListener("click", () => {
    if (!activeSpeech?.audio) return;
    try {
      activeSpeech.audio.currentTime = 0;
      activeSpeech.audio.play().catch(() => {});
      updateVoicePauseBtnLabel();
    } catch {}
  });

  voiceStopBtn?.addEventListener("click", () => {
    stopActiveSpeech();
    clearSpeechQueue();
    dismissVisualWindow();
  });

  // In a spoken dialogue the talking-head window stays up between remarks and is closed
  // by the user alone (VisualModeManager.StayForNextClip): by its own Stop, or by a Stop
  // here. stopActiveSpeech() closes it only while a clip of ours is playing in it; this
  // closes it standing idle as well.
  function dismissVisualWindow() {
    window.chrome?.webview?.postMessage({ type: "visual_speech_dismiss" });
  }

  // Click handling for a message's manual 🔊 button: clicking the button
  // that's currently blinking (mid-synthesis or mid-playback) stops it
  // immediately; clicking a different one drops whatever's queued and
  // switches to that one instead -- a deliberate manual click takes
  // priority over auto-speak's own queue, not a place in line behind it.
  function toggleSpeak(text, btn) {
    if (activeSpeech && activeSpeech.btn === btn) {
      stopActiveSpeech();
      clearSpeechQueue();
      return;
    }
    stopActiveSpeech();
    clearSpeechQueue();
    speak(text, btn);
  }

  // opts.narration (2026-10-09): a progress-narrator remark (the backend's isNarration).
  // A real reply arriving while one still waits in the queue drops it -- read out after
  // the answer it would describe a state that's already over (see dropQueuedNarration).
  // A long reply is read out in pieces (2026-10-10): synthesizing it whole put the full
  // synthesis time -- 9s for 121 chars live, plus a separate model call whenever the
  // text has digits -- as silence before its first word. The first piece is a single
  // sentence so it starts fast; the rest are synthesized while earlier ones play (see
  // prefetchSpeech). Visual Mode too (2026-10-10): measured live, a short piece
  // renders in 0.5-0.8s, while synthesizing a whole reply first left 18s of silence.
  // Each piece opens its own talking-head window (VisualModeManager), so after the
  // first piece its pieces are a bit larger -- fewer windows opening and closing.
  const SPEECH_PIECE_MAX_CHARS = 240;
  const VISUAL_SPEECH_PIECE_MAX_CHARS = 300;
  // The first piece must last long enough for the second to be synthesized behind it:
  // live, a 7-char first piece ("Конечно.") played in under a second and left a 13s
  // gap before a 401-char second one. Sentences are joined until it reaches this.
  const SPEECH_FIRST_PIECE_MIN_CHARS = 60;
  // A short reply of more than one sentence is read in pieces too (2026-11-24): spoken whole, its first word
  // waited for the slowest of its sentences (measured on new text: one sentence 2.9 s, three 4.1 s median).
  // Below this length the second piece would be a scrap: such a reply stays whole.
  const SPEECH_SPLIT_SHORT_MIN_CHARS = 120;
  // Whether a reply is read in pieces, and which: the same rule as speech_ahead.pieces_for.
  function speechPieces(text, maxChars) {
    if (text.length > SPEECH_PIECE_MAX_CHARS) return splitForSpeech(text, maxChars);
    if (text.length < SPEECH_SPLIT_SHORT_MIN_CHARS) return null;
    const pieces = splitForSpeech(text, maxChars);
    return pieces.length > 1 ? pieces : null;
  }
  function splitForSpeech(text, maxChars = SPEECH_PIECE_MAX_CHARS) {
    const sentences = text
      .split(/\n+/)
      // List markers would be read out: the backend only strips markdown from a piece
      // that also has digits (see voice_api.py's _NEEDS_TTS_CLEANUP).
      .map((line) => line.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, ""))
      .flatMap((line) => line.split(/(?<=[.!?…])\s+/))
      .map((s) => s.trim())
      .filter(Boolean);
    const pieces = [];
    for (const sentence of sentences) {
      const last = pieces[pieces.length - 1];
      const firstTooShort = pieces.length === 1 && last.length < SPEECH_FIRST_PIECE_MIN_CHARS;
      if ((pieces.length > 1 || firstTooShort) && last.length + 1 + sentence.length <= maxChars) {
        pieces[pieces.length - 1] = `${last} ${sentence}`;
      } else {
        pieces.push(sentence);
      }
    }
    return pieces.length ? pieces : [text];
  }

  function speak(text, btn, opts) {
    const narration = !!opts?.narration;
    if (!narration && !btn) dropQueuedNarration();
    const pieces = !btn && !narration && !opts?.audioBase64
      ? speechPieces(text, shouldUseVisualMode(btn) ? VISUAL_SPEECH_PIECE_MAX_CHARS : SPEECH_PIECE_MAX_CHARS) : null;
    if (pieces) {
      clog(`speaking reply in ${pieces.length} piece(s), ${text.length} chars`);
      for (const piece of pieces) speechQueue.push({ text: piece, btn: null, narration: false });
      if (speechQueueRunning) prefetchSpeech(speechQueue[0]);
      runSpeechQueue();
      return;
    }
    // opts.audioBase64: a narration remark the backend already synthesized (2026-10-10).
    speechQueue.push({ text, btn, narration, prefetched: opts?.audioBase64 || undefined });
    // Arriving while something is already playing: start its synthesis now, not when
    // its turn comes (see prefetchSpeech).
    if (speechQueueRunning) prefetchSpeech(speechQueue[0]);
    runSpeechQueue();
  }

  // Only items still WAITING are dropped -- the one playing now finishes its sentence,
  // so replies never overlap and never cut off mid-word.
  function dropQueuedNarration() {
    const before = speechQueue.length;
    forgetPreparedVisual(speechQueue.filter((item) => item.narration));
    speechQueue = speechQueue.filter((item) => !item.narration);
    if (speechQueue.length !== before) clog(`dropped ${before - speechQueue.length} queued narration remark(s): a real reply arrived`);
  }

  // Tells the backend when this queue starts playing and when it runs dry (2026-10-09)
  // -- voice narration waits for that before showing its next remark, so remarks
  // neither pile up behind each other nor leave dead air in between. Sent on change only.
  let reportedSpeaking = null;
  function reportSpeechState(speaking, force) {
    if (!force && reportedSpeaking === speaking) return;
    reportedSpeaking = speaking;
    sendControl("speech_state", { speaking });
    updateStopBtnVisibility();
  }

  // Starts synthesis for a queued item early (2026-10-09), while the item ahead of it is
  // still playing: each synthesis is a backend round trip (language detection, speech
  // cleanup, edge-tts), and starting it only once the previous item ENDED put exactly
  // that latency as dead air between every two spoken lines. Times out like transcribe()
  // does, so a reply lost to a reconnect can't stall the queue forever.
  const TTS_PREFETCH_TIMEOUT_MS = 45_000;
  function prefetchSpeech(item) {
    if (!item) return;
    if (item.prefetched || item.ttsPromise) { prepareNextVisual(); return; }
    const requestId = `tts-${++ttsRequestSeq}`;
    item.ttsPromise = new Promise((resolve) => {
      const timer = setTimeout(() => {
        pendingTtsRequests.delete(requestId);
        resolve({ ok: false, audioBase64: null, err: "timed out" });
      }, TTS_PREFETCH_TIMEOUT_MS);
      pendingTtsRequests.set(requestId, (ok, audioBase64, err) => {
        clearTimeout(timer);
        if (ok && audioBase64) item.readyAudio = audioBase64;
        resolve({ ok, audioBase64, err });
        prepareNextVisual();
      });
      sendControl("tts", { text: item.text, requestId });
    });
  }

  // Visual Mode: hands the NEXT item's audio to the native side while the current clip
  // is still on screen (2026-10-11), so its talking-head video is already rendered when
  // its turn comes (VisualModeManager.HandlePrepareAsync) -- live, rendering it only
  // then left 4.0s of nothing between every two pieces of a reply. Not before the
  // current clip's own audio has gone out: the native side renders one clip at a time,
  // and the clip about to play must not wait behind this one. A shell that doesn't know
  // the message ignores it and renders at play time, as before.
  function prepareNextVisual() {
    const item = speechQueue[0];
    if (!item || item.visualRequestId || !activeSpeech?.visual || !activeSpeech.audioSent) return;
    const useVisual = item.forceVisual ? !!window.chrome?.webview : shouldUseVisualMode(item.btn);
    const audioBase64 = item.prefetched || item.readyAudio;
    if (!useVisual || !audioBase64) return;
    item.visualRequestId = `tts-${++ttsRequestSeq}`;
    window.chrome.webview.postMessage({ type: "visual_speech_prepare", requestId: item.visualRequestId, audioBase64 });
  }

  // Items leaving the queue unplayed: a video rendered ahead for one is thrown away.
  function forgetPreparedVisual(items) {
    for (const item of items) {
      if (item.visualRequestId) window.chrome?.webview?.postMessage({ type: "visual_speech_cancel", requestId: item.visualRequestId });
    }
  }

  function clearSpeechQueue() {
    forgetPreparedVisual(speechQueue);
    speechQueue = [];
  }

  // Backend-synthesized audio pushed by the play_speech tool (see
  // voice_playback_plugin.py). Animated playback always uses the visual path
  // when a native host exists, regardless of the Visual Mode toggle.
  function speakPrefetched({ text, audioBase64, animated }) {
    speechQueue.push({ text, btn: null, prefetched: audioBase64, forceVisual: !!animated });
    runSpeechQueue();
  }

  // Resolves once no voice-input recording session is active. Voice output
  // waits on this before starting each queued item -- confirmed this was
  // wanted so Caroline's own playback never talks over (or gets picked up
  // during) the user actively dictating. Polling rather than an event is
  // fine here: voiceSession only ever changes on user action (start/stop
  // click) or a segment finishing, none of which need sub-200ms reaction.
  function waitForVoiceInputIdle() {
    return new Promise((resolve) => {
      if (!voiceSession) { resolve(); return; }
      const check = () => { if (!voiceSession) resolve(); else setTimeout(check, 200); };
      check();
    });
  }

  async function runSpeechQueue() {
    if (speechQueueRunning) return;
    speechQueueRunning = true;
    reportSpeechState(true);
    while (speechQueue.length > 0) {
      await waitForVoiceInputIdle();
      const item = speechQueue.shift();
      if (!item) continue; // emptied (Stop, or a dropped remark) while waiting
      const playing = playOneSpeech(item);
      prefetchSpeech(speechQueue[0]);
      await playing;
    }
    speechQueueRunning = false;
    reportSpeechState(false);
  }

  // Per explicit correction (2026-09-03): Visual Mode now applies to BOTH the
  // automatic voice-reply narration (speak() called with no btn) AND a
  // manual per-message 🔊 click (btn set) -- same animation either way when
  // Visual Mode is on; `btn` no longer factors into the decision at all.
  // With Visual Mode off, playback is unaffected either way (plain
  // playAudioBase64, same as always).
  function shouldUseVisualMode(btn) {
    return visualModeState.enabled && visualModeState.available && !!window.chrome?.webview;
  }

  function playOneSpeech({ text, btn, prefetched, forceVisual, ttsPromise, visualRequestId }) {
    return new Promise((resolve) => {
      const useVisual = forceVisual ? !!window.chrome?.webview : shouldUseVisualMode(btn);
      // Rendered ahead (prepareNextVisual): played under the id the render was made for.
      // Visual Mode switched off in between: that render is not needed after all.
      if (visualRequestId && !useVisual) forgetPreparedVisual([{ visualRequestId }]);
      const requestId = (useVisual && visualRequestId) || `tts-${++ttsRequestSeq}`;
      clog(`playOneSpeech requestId=${requestId} scheme=${useVisual ? "visual" : "plain-audio"}`, {
        visualModeEnabled: visualModeState.enabled,
        visualModeAvailable: visualModeState.available,
        hasWebview: !!window.chrome?.webview,
        textLen: text.length,
      });
      const entry = { btn, audio: null, aborted: false, resolveQueue: resolve, visual: useVisual, requestId };
      activeSpeech = entry;
      btn?.classList.add("speaking");
      if (useVisual) {
        // Fires the moment generation starts, per explicit spec -- the native
        // window appears with its static "silence" frame right away, well
        // before the audio (let alone the render) is actually ready.
        window.chrome.webview.postMessage({ type: "visual_speech_start", requestId });
      }
      const onAudio = (ok, audioBase64, err) => {
        if (entry.aborted) return; // stopActiveSpeech() already resolved this slot
        if (!ok || !audioBase64) {
          if (!ok) addBanner(`Could not read that aloud: ${err || "unknown error"}`);
          if (useVisual) window.chrome.webview.postMessage({ type: "visual_speech_cancel", requestId });
          if (activeSpeech === entry) activeSpeech = null;
          btn?.classList.remove("speaking");
          resolve();
          return;
        }
        if (useVisual) playAudioViaVisualMode(audioBase64, entry, resolve);
        else playAudioBase64(audioBase64, entry, resolve);
      };
      if (prefetched) {
        onAudio(true, prefetched);
      } else if (ttsPromise) {
        ttsPromise.then(({ ok, audioBase64, err }) => onAudio(ok, audioBase64, err));
      } else {
        pendingTtsRequests.set(requestId, onAudio);
        sendControl("tts", { text, requestId });
      }
    });
  }

  // Native (VisualModeManager.cs) renders the talking-head video and plays it
  // (with its own muxed audio, its own pause/restart/stop controls -- see
  // VisualModeWindow) entirely on its own; this just hands off the audio and
  // waits for "visual_speech_done" (see the message listener below) the same
  // way playAudioBase64 waits for the <audio> element's "ended" event.
  let pendingVisualDone = new Map(); // requestId -> { base64, entry, onDone }
  // Continuous narration (backend isContinuous): once a remark of it has arrived, the animation window is
  // opened once and never closed by anything but the user's own closing of it (native side: "persistent").
  let continuousNarration = false;
  function playAudioViaVisualMode(base64, entry, onDone) {
    if (entry.aborted) { onDone?.(); return; }
    pendingVisualDone.set(entry.requestId, { base64, entry, onDone });
    // more: something is queued behind this clip -- the window then shows its Stop bar
    // even for a short clip (the first piece of a long reply always is one).
    // dialogue: spoken on its own (a voice reply or a narration remark), not from a click
    // on a message's speaker button -- the talking-head window then stays up for the next
    // thing said instead of closing after every clip.
    window.chrome.webview.postMessage({
      type: "visual_speech_audio", requestId: entry.requestId, audioBase64: base64, more: speechQueue.length > 0, dialogue: !entry.btn,
      persistent: continuousNarration,
    });
    entry.audioSent = true;
    prepareNextVisual();
  }

  const STT_TIMEOUT_MS = 30_000;

  function transcribe(audioBase64, format) {
    return new Promise((resolve) => {
      const requestId = `stt-${++sttRequestSeq}`;
      // If the connection drops (or reconnects) between sending this and
      // getting a "stt" control_response back, this entry would otherwise
      // sit in pendingSttRequests forever, unresolved -- confirmed live as
      // a real way to leave the mic button stuck on "transcribing"
      // indefinitely. A timed-out entry resolves to null (same shape as a
      // failed transcription) instead of hanging.
      const timer = setTimeout(() => {
        pendingSttRequests.delete(requestId);
        resolve(null);
      }, STT_TIMEOUT_MS);
      pendingSttRequests.set(requestId, (ok, text) => {
        clearTimeout(timer);
        resolve(ok ? text : null);
      });
      sendControl("stt", { audioBase64, format, requestId });
    });
  }

  // onDone (if given) fires once this specific audio finishes/errors/fails
  // to start -- how playOneSpeech knows to advance the speech queue.
  function playAudioBase64(base64, entry, onDone) {
    const audio = new Audio(`data:audio/mp3;base64,${base64}`);
    if (entry) {
      if (entry.aborted) { onDone?.(); return audio; } // stopped while the request was in flight
      entry.audio = audio;
      const clear = () => {
        if (activeSpeech === entry) activeSpeech = null;
        entry.btn?.classList.remove("speaking");
        hideVoiceControls();
        onDone?.();
      };
      audio.addEventListener("ended", clear);
      audio.addEventListener("error", clear);
      audio.addEventListener("play", () => { if (activeSpeech === entry) showVoiceControls(); });
      audio.addEventListener("pause", () => { if (activeSpeech === entry) updateVoicePauseBtnLabel(); });
    }
    audio.play().catch(() => { onDone?.(); });
    return audio;
  }

  function addStatusLine(text) {
    const div = document.createElement("div");
    div.className = "status-line";
    div.textContent = text;
    messagesEl.appendChild(div);
    scrollToEnd();
    return div;
  }

  function addBanner(text) {
    setStatusBarText(text, 6000);
  }

  function setToolStatus(text) {
    setStatusBarText(text || lastConnText);
  }

  // A ticking "still working" indicator, independent of anything the model
  // itself says. Confirmed this can't be fixed by prompting the model to
  // "narrate progress every few seconds" -- while a tool call is in flight,
  // the model isn't being invoked at all (it already emitted the tool_use
  // block and is simply waiting for the result), so there is no token
  // generation happening for it to narrate with. Only the UI itself can
  // show that time is passing during that gap, hence a local timer instead
  // of a system-prompt instruction.
  let heartbeatTimer = null;
  let heartbeatStartedAt = null;
  let heartbeatToolName = null;

  // Confirmed live (2026-09-03) as a real, reachable bug, not hypothetical: turnQueue's
  // busy-tracking assumes every queued turn ALWAYS eventually gets exactly one matching
  // WS notification (a "result", or the "stopped" handler's own placeholder-swap) to shift/
  // clear it -- there's at least one real race (rapid repeated Stop clicks landing while the
  // backend's own turnPending bookkeeping is mid-flip) where that assumption breaks and NO
  // such notification ever arrives. When that happens there is no other recovery path at
  // all: Stop becomes a permanent no-op (the backend's own stop() is itself a no-op once its
  // turnPending is already false), and the input stays "busy" forever with no way to unstick
  // it apart from restarting the whole app. lastTurnActivityAt/STUCK_TURN_THRESHOLD_MS below
  // are a client-only, last-resort safety net for exactly that: independent of WHY a
  // notification got lost, if nothing has moved for this long while still marked busy, just
  // recover locally instead of staying stuck indefinitely.
  //
  // Bug fix (2026-09-13), confirmed live: a single slow tool call (no
  // hard bound on the backend's own IMAP connect, separately fixed) with
  // no OTHER assistant-type wire traffic in between meant no
  // touchTurnActivity() call for the whole stretch -- this fired and
  // silently killed the "working" lamp/blink and showed the "gave up
  // waiting" banner while the backend was still genuinely, correctly
  // working the whole time. 180s was too aggressive given real multi-
  // minute tool calls are routine in this system; raised well past that.
  // This is still only a last-resort net for a GENUINELY lost
  // notification (WS message dropped, backend process actually died
  // silently) -- the backend's own hang-detection (chat_session.py's
  // _check_hang) is the primary, better-informed mechanism and normally
  // recovers or reports first.
  let lastTurnActivityAt = null;
  const STUCK_TURN_THRESHOLD_MS = 600_000;

  function touchTurnActivity() {
    lastTurnActivityAt = Date.now();
  }

  function recoverFromStuckTurn() {
    // Bug fix (2026-09-13): this used to be a bare console.error(), which
    // (unlike clog()) never reaches caroline.log -- this exact event was
    // the one most worth seeing on the backend side (it means the CLIENT
    // overrode a status the backend never actually changed), and was
    // invisible every time it fired.
    clog(`no turn activity for >${STUCK_TURN_THRESHOLD_MS}ms while busy -- self-healing stuck UI state`);
    turnQueue = [];
    // Force back to ready locally, distrusting whatever the backend last
    // reported -- the whole point of this self-heal is that no further
    // signal (a "status" message included) is expected to arrive for this
    // stuck turn any time soon.
    carolineStatus = "ready";
    carolineStatusReason = "";
    stopHeartbeat();
    refreshConnectionUi();
    addBanner("Caroline didn't answer in time -- the input box is unlocked again. The action she started may not have finished.");
  }

  function updateHeartbeatText() {
    const elapsed = Math.max(0, Math.round((Date.now() - heartbeatStartedAt) / 1000));
    const activity = heartbeatToolName ? `🔧 ${heartbeatToolName}…` : "Working…";
    setToolStatus(`${activity} (${elapsed}s)`);
    if (lastTurnActivityAt !== null && Date.now() - lastTurnActivityAt > STUCK_TURN_THRESHOLD_MS) {
      recoverFromStuckTurn();
    }
  }

  function startHeartbeat() {
    touchTurnActivity();
    if (heartbeatTimer) return; // already running -- don't reset the elapsed clock
    heartbeatStartedAt = Date.now();
    updateHeartbeatText();
    heartbeatTimer = setInterval(updateHeartbeatText, 5000);
  }

  function stopHeartbeat() {
    if (heartbeatTimer) clearInterval(heartbeatTimer);
    heartbeatTimer = null;
    heartbeatToolName = null;
    lastTurnActivityAt = null;
    setToolStatus("");
  }

  // Shows for either "a turn is running" (carolineStatus, see
  // applyCarolineStatus) or "voice input is live" (voiceSession, see
  // toggleVoiceRecording/stopVoiceSession) -- OR'd together, not just the
  // first one.
  function updateStopBtnVisibility() {
    // Her tasks run apart from her turn (2027-01-01): Stop stops them too, so it is there while only they work.
    const busy = carolineStatus === "working" || carolineStatus === "recovering";
    // Also while a reply is being read aloud (2026-10-12): the turn is over by then, so
    // the chat had no Stop at all for the voice -- seen live, the only Stop left was the
    // one on the talking-head window.
    const show = busy || !!voiceSession || reportedSpeaking === true;
    stopBtn.style.display = show ? "" : "none";
    // Sending stays enabled regardless while just a turn is busy -- the
    // backend queues a follow-up and runs it right after, so there's no
    // need to block typing/sending. The label/behavior below just clarifies
    // which thing this click will actually cancel.
    stopBtn.title = voiceSession ? "Cancel voice input" : "Stop";
  }

  function connect() {
    ws = new WebSocket(`ws://127.0.0.1:${port}/?tab=${encodeURIComponent(tabId)}`);

    ws.addEventListener("open", () => {
      wsConnected = true;
      reportSpeechState(speechQueueRunning, true);
      // carolineStatus itself is left as whatever it last was -- main.py
      // sends a fresh {type:"status"} the moment this connection is
      // registered (see its own initial-connect _publish_status() call),
      // which will correct it within one round trip if stale.
      refreshConnectionUi();
      {
        // Diagnostic-only, same reasoning as CHAT_JS_VERSION above -- proves
        // or disproves from caroline.log alone whether a given attachment
        // bubble's own transcript entry is even still in localStorage (it
        // could have been pushed out of TRANSCRIPT_MAX by tonight's heavy
        // restart-cycling noise), independent of whether renderAttachment's
        // own recovery logic is running correctly.
        const t = loadTranscript();
        const attachmentNames = t.flatMap((e) => (e.attachments || []).map((a) => a.name));
        sendControl("client_diag", {
          chatJsVersion: CHAT_JS_VERSION,
          href: location.href,
          transcriptEntryCount: t.length,
          attachmentNames: JSON.stringify(attachmentNames),
        });
      }
      sendControl("visual_mode_get");
      sendControl("continuous_dialogue_get");
      // edition:cut claude-openai answer source (tab header)
      // Bug fix (2026-09-22), confirmed live: chat_mode_get used to only be
      // requested when Settings was open (it used to feed nothing else) --
      // now the native tab-header menu mirrors its `available`/`mode`
      // fields on every connect via tab_state, but nothing sent this on a
      // plain reconnect with Settings closed (the normal case). Confirmed
      // live: after an app restart, every tab's header showed Squirrel
      // Wisdom (and any other real-but-unmirrored source) as unavailable
      // no matter its real state, because MainWindow's own ModeAvailable
      // default (all false except Claude) was never corrected. Sent
      // unconditionally now, same as visual_mode_get right above.
      sendControl("chat_mode_get");
      // edition:end
      // Bug fix (2026-09-16): if Settings was already open (typically:
      // opened during the ~20-30s window right after a backend restart,
      // before this connection existed at all) its whole "load current
      // state" batch never went out -- see refreshSettingsPanel's own
      // comment. Self-heal on every successful (re)connect instead of
      // requiring the user to notice and manually close/reopen the panel.
      if (SETTINGS_VIEW) openSettings();
      else if (settingsOverlay.classList.contains("open")) refreshSettingsPanel();
      // See replayTranscript()/history.ts: an empty localStorage transcript
      // doesn't necessarily mean no history exists -- it might just be a
      // fresh origin (e.g. after the file:// -> https://caroline.local
      // move). Ask the backend to rebuild it from the real session
      // transcript. Guarded so a reconnect never re-requests/re-replays it.
      if (!historyRequested) {
        historyRequested = true;
        if (loadTranscript().length === 0) sendControl("get_history", {});
        // 2026-10-30: a transcript that is not empty can still have lost entries (the day's messages vanished
        // after an update while the older ones stayed); the backend's journal and the session file say what
        // is missing -- see transcript_journal.py. Runs once per page, like get_history.
        else sendControl("transcript_reconcile", { entries: loadTranscript().slice(-TRANSCRIPT_MAX).map((e) => ({ role: e.role, text: e.text, ts: e.ts })) });
      }
      scheduleVisibleTranscriptSync();
    });
    ws.addEventListener("close", () => {
      wsConnected = false;
      // Whatever was in flight lost its connection to the backend that was
      // running it -- no "result" is coming for it anymore, and no further
      // "status" message will arrive until this reconnects. Without this,
      // the Stop button and busy state could get stuck showing "something
      // is running" indefinitely after a connection drop that had nothing
      // to do with the user's own turnQueue bookkeeping.
      turnQueue = [];
      carolineStatus = "ready";
      carolineStatusReason = "";
      stopHeartbeat();
      refreshConnectionUi();
      setTimeout(connect, 1500);
    });
    ws.addEventListener("error", () => {
      wsConnected = false;
      refreshConnectionUi();
    });
    ws.addEventListener("message", (ev) => {
      let evt;
      try { evt = JSON.parse(ev.data); } catch { return; }
      // Bug fix (2026-09-16), per explicit instruction ("Логи ВЕЗДЕ
      // добавь"): an exception thrown while handling one specific WS
      // message (a malformed/unexpected field shape, a null DOM
      // reference, ...) used to propagate as a genuinely uncaught
      // exception right out of this listener -- the window "error"
      // handler above still catches it now, but with no idea WHICH
      // message caused it. This gives that exact context (type/op)
      // directly at the point of failure, which is far more useful for
      // diagnosis than a bare stack trace alone.
      try {
        handleEvent(evt);
      } catch (err) {
        clog(`handleEvent THREW for type=${evt?.type} op=${evt?.op}: ${err?.message || err}`, {
          stack: err?.stack ? String(err.stack).slice(0, 2000) : undefined,
        });
      }
    });
  }

  function sendControl(op, extra) {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      // Bug fix (2026-09-16): this used to silently do nothing -- exactly
      // what made the Settings-panel-stuck-on-"Checking..." bug
      // undiagnosable from logs alone (zero trace anywhere that any of
      // these calls had even been attempted, let alone dropped). clog()
      // uses the native WebView2 bridge, not this WebSocket, so it still
      // reaches caroline.log even in the exact situation being reported.
      clog(`sendControl DROPPED (socket not open, readyState=${ws ? ws.readyState : "no ws"}): op=${op}`);
      return;
    }
    ws.send(JSON.stringify({ type: "control_request", op, ...extra }));
  }

  // Shows text with its http(s) links as real anchors: clickable (opened by the backend in the user's browser,
  // which works in every shell) and still plain selectable text, so the link can be copied.
  function setLinkedText(el, text) {
    el.dataset.raw = text;
    el.textContent = "";
    const re = /https?:\/\/[^\s"'<>]+/g;
    let last = 0, m;
    while ((m = re.exec(text)) !== null) {
      if (m.index > last) el.appendChild(document.createTextNode(text.slice(last, m.index)));
      const a = document.createElement("a");
      a.href = m[0];
      a.textContent = m[0];
      a.rel = "noopener";
      a.className = "copyable-link";
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        sendControl("open_url", { url: a.href });
      });
      el.appendChild(a);
      last = m.index + m[0].length;
    }
    if (last < text.length) el.appendChild(document.createTextNode(text.slice(last)));
  }

  function appendLinkedText(el, text) {
    setLinkedText(el, (el.dataset.raw || "") + text);
  }

  function handleEvent(evt) {
    if (evt.type === "control_stream") {
      // edition:cut claude-openai answer source (control responses)
      if (evt.op === "auth_login") {
        authLoginOutput.style.display = "block";
        appendLinkedText(authLoginOutput, evt.chunk);
      }
      // edition:end
      return;
    }

    if (evt.type === "control_response") {
      handleControlResponse(evt);
      return;
    }

    if (evt.type === "open_editor" || evt.type === "open_office_editor" || evt.type === "close_editor" || evt.type === "open_login" || evt.type === "open_payment") {
      // Relayed to the WPF shell over WebView2's native messaging bridge --
      // it owns the actual floating window(s) (see MainWindow.xaml.cs's
      // WebMessageReceived handler and DocumentViewerWindow). If there's no
      // native host at all (e.g. this page loaded in a plain browser during
      // development), fail an open_editor/open_login's tool call immediately
      // instead of leaving nothing to ever report it closed; close_editor
      // with nothing open to close has nothing further to report either way.
      if (window.chrome?.webview) {
        window.chrome.webview.postMessage(evt);
      } else if (evt.type === "open_editor" || evt.type === "open_office_editor") {
        sendControl("editor_result", { requestId: evt.requestId, outcome: "error", path: evt.path, message: "No native host available." });
      } else if (evt.type === "open_login") {
        sendControl("login_submit", { requestId: evt.requestId, cancelled: true });
      }
      return;
    }

    if (evt.type === "open_topup") {
      showTopUpForm();
      return;
    }

    if (evt.type === "visual_mode_config") {
      // Pushed once at Caroline's own startup (see server.ts's OutEvent doc
      // comment), AND again by main.py's visual_model_download_done once a
      // Settings-toggle-triggered built-in download (see visual_mode_set)
      // finishes or fails -- that second case is the only time this needs
      // to update the checkbox itself: enabling it when nothing had to
      // download already set it optimistically, but enabling it while a
      // multi-GB download was in flight left it checked-but-not-yet-true
      // on the backend, so this is what flips it to match (or reverts it
      // on a failed download) once the real outcome is known.
      if (typeof evt.enabled === "boolean") {
        visualModeState.enabled = evt.enabled;
        visualModeEnabled.checked = evt.enabled;
      }
      if (window.chrome?.webview) window.chrome.webview.postMessage(evt);
      return;
    }

    if (evt.type === "visual_model_download_refused") {
      setStatusBarText(evt.message, 15000);
      return;
    }
    if (evt.type === "visual_model_download_start") {
      // Pushed right after a purchase (or flushed at startup for one that
      // couldn't start immediately -- see main.py's own pending-downloads
      // flush) -- just relayed to the native host, which owns the actual
      // multi-GB resumable download. Progress/completion come back the
      // other way via the window.chrome.webview message listener below.
      if (window.chrome?.webview) window.chrome.webview.postMessage(evt);
      return;
    }

    if (evt.type === "play_speech") {
      speakPrefetched(evt);
      return;
    }

    if (evt.type === "companion_stop") {
      onCompanionStop();
      return;
    }

    if (evt.type === "tabs_directory") {
      // This machine's tabs and the other machines' ones (backend remote_tabs.py): for the tab strip around this page.
      if (window.chrome?.webview) window.chrome.webview.postMessage(evt);
      return;
    }

    if (evt.type === "user_message_echo") {
      // A user message that did NOT originate in this page (sent from the
      // phone companion app): draw it as a normal user bubble and keep
      // turnQueue aligned with the backend's turn count, exactly like send().
      turnQueue.push({ isVoice: false, assistantText: "", spoken: false });
      addBubble("user", evt.text || "", evt.attachments || []);
      return;
    }

    if (evt.type === "proactive_turn_queued") {
      // A turn this page never called send() for (reminder, ratatosk nudge, startup
      // greeting, etc.) is about to produce its own "result" -- push a placeholder so
      // the "result" handler's turnQueue.shift() stays aligned 1:1 with the backend's
      // actual turn count. Without this, that result silently steals whatever real
      // queued turn happens to be at the front (confirmed live 2026-09-03: a memory-
      // backup reminder landing between a voice message and its reply ate the voice
      // turn's queue slot, so isVoice got lost and its TTS never fired).
      //
      // Busy lamp/heartbeat no longer handled here (2026-09-11): submit()
      // always flips turn_pending True right alongside sending this event,
      // so the backend's own "status" message (applyCarolineStatus) is
      // already on its way over the same connection.
      turnQueue.push({ isVoice: false, assistantText: "", spoken: false });
      return;
    }

    if (evt.type === "status") {
      // The one authoritative signal for ready/working/recovering/error --
      // see applyCarolineStatus and chat_session.py's _compute_public_status.
      applyCarolineStatus(evt.state, evt.reason || "", evt.kind, evt.executors);
      return;
    }

    if (evt.type !== "sdk_message") return;
    const msg = evt.message;

    if (msg.type === "assistant") {
      // A remark about her executors after her turn is over (backend isExecutorNarration, PLAN-AKINAKES-AGENTS
      // section 1): no turn of hers, no result will follow -- it gets a throwaway turn, never a turnQueue slot that
      // would then steal the next real turn's result.
      const executorRemark = !!evt.isExecutorNarration && turnQueue.length === 0;
      if (!executorRemark) touchTurnActivity();
      if (turnQueue.length === 0 && !executorRemark) {
        // Activity for a turn this page never called send() for -- it was
        // already running on the backend before this page (re)connected
        // (app restart, or a reconnect after a dropped connection). Only the
        // turnQueue placeholder is needed here now (2026-09-11) -- the lamp/
        // heartbeat/Stop button are driven purely by the backend's own
        // "status" message (applyCarolineStatus), already published the
        // moment this turn's own submit()/inject_proactive() ran, whether or
        // not this page was even connected yet to receive it.
        turnQueue.push({ isVoice: false, assistantText: "", spoken: false });
      }
      const turn = executorRemark ? { isVoice: false, assistantText: "", spoken: false } : turnQueue[0]; // oldest still-unresolved turn -- see turnQueue's doc comment
      const blocks = msg.message.content || [];
      // A message that also contains a tool_use block is, by construction, NOT
      // the turn's final answer -- one SDK "assistant" message is one API
      // round-trip with a single stop_reason, so any text alongside a tool_use
      // is pre-tool narration ("let me check X", agentic self-talk, sometimes
      // even in the wrong language) rather than something addressed to the
      // user. Only a message with no tool_use (the turn actually ending) is
      // shown as a chat bubble -- confirmed live 2026-09-08: narration bubbles
      // like "that overwrote the whole note, let me redo it" were leaking into
      // the chat as if Caroline were talking to the user.
      const hasToolUse = blocks.some((b) => b.type === "tool_use");
      for (const block of blocks) {
        if (block.type === "text" && block.text) {
          // A reminder/proactive check that found nothing worth surfacing
          // (see policies.ts's noUpdateSentinelInstruction) -- suppress just
          // the bubble; tool calls/heartbeat/turn bookkeeping in this same
          // loop still proceed normally, only the text block is skipped.
          // Checked as a SUBSTRING, not exact equality (2026-09-09,
          // explicit instruction) -- the model doesn't always reply with
          // ONLY the sentinel and nothing else (extra punctuation/
          // whitespace, a stray word alongside it), and an exact-match
          // check let those variants leak through as a real chat bubble.
          if (block.text.includes("[[NO_UPDATE]]")) continue;
          if (hasToolUse) continue;
          if (evt.isContinuous) continuousNarration = true;
          // A filler remark (backend filler_phrases.py) is only sound: no bubble, not part of the turn's text.
          if (evt.isFiller) { if (evt.isVoice) speak(block.text, null, { narration: true, audioBase64: evt.audioBase64 }); continue; }
          addBubble("assistant", block.text);
          if (turn) turn.assistantText += (turn.assistantText ? "\n\n" : "") + block.text;
          // Bug fix (2026-09-13), confirmed live: a voice-originated turn that
          // crashed (SDK transport error) partway through, AFTER already
          // showing a real visible reply like this one, never spoke/animated
          // it -- playback used to wait for the turn's own terminal "result",
          // which in that incident never arrived. Voice/Visual-Mode playback
          // must not depend on the turn eventually finishing cleanly: speak
          // each visible reply the moment it actually reaches the user, not
          // in one batch at the end. evt.isVoice is now attached to EVERY
          // sdk_message (backend chat_session.py), not just "result" -- same
          // authoritative, crash/restart-stable source as before.
          if (evt.isVoice) {
            speak(block.text, null, { narration: !!evt.isNarration, audioBase64: evt.audioBase64 });
            if (turn) turn.spoken = true;
          }
        } else if (block.type === "tool_use") {
          // Confirmed live: a long turn chaining many tool calls (browsing,
          // clicking, checking folders...) showed "Bash... (12660s)" -- 3.5h
          // attributed to a single Bash call that had actually just started,
          // because heartbeatStartedAt only ever reset at the TURN's start
          // (startHeartbeat's own guard), not per individual tool call. The
          // elapsed clock now restarts here too, so it reflects time in the
          // CURRENT tool, matching what the label actually claims.
          heartbeatToolName = block.name;
          heartbeatStartedAt = Date.now();
          updateHeartbeatText();
        }
      }
    } else if (msg.type === "result") {
      // turnQueue.shift() only handles TTS/assistantText bookkeeping now
      // (2026-09-11) -- lamp/heartbeat/Stop button no longer key off
      // turnQueue length at all, purely off the backend's own "status"
      // message (applyCarolineStatus). A back-to-back queued turn may
      // briefly show ready/working here where the old code kept the
      // heartbeat running uninterrupted -- an accurate reflection of a real
      // (if momentary) gap, not a bug to paper over.
      const turn = turnQueue.shift();
      if (msg.subtype === "error") {
        addBanner("Something went wrong processing that message.");
      } else if (evt.isVoice && turn && turn.assistantText && !turn.spoken) {
        // Per explicit instruction (2026-09-13): every visible reply during
        // a voice turn is now spoken/animated AS IT ARRIVES (see the
        // "assistant" branch above), not batched into one speak() here --
        // that's what actually fixed the "crashed mid-turn, never spoke a
        // word despite showing a real reply" bug. This is now only a
        // fallback for the (should-be-impossible, but cheap to guard)
        // case where assistantText has content but nothing was spoken for
        // it yet -- isVoice comes from the backend's own result event (see
        // server.ts's OutEvent doc comment), NOT from turnQueue -- turnQueue
        // is still used for assistantText accumulation/busy-state, but a
        // proactive (backend-only) turn landing between this turn's submit
        // and its result can desync turnQueue's isVoice specifically
        // (confirmed live 2026-09-03: this is why voice replies silently
        // stopped being spoken). The backend's own turnIsVoice is
        // authoritative and immune to that.
        speak(turn.assistantText);
      }
    }
  }

  function handleControlResponse(evt) {
    // Bug fix (2026-09-16), per explicit instruction ("Логи ВЕЗДЕ
    // добавь"): a backend-reported failure (ok:false) only ever became
    // visible to the USER for the handful of ops with their own explicit
    // addBanner() call below -- most others (chat_mode_get, sw_status,
    // auth_status, persona_get, ...) just parse evt.stdout directly with
    // no ok check at all, so a failure silently produced the same "empty/
    // default" UI state as never having asked in the first place, with
    // nothing in caroline.log either way to tell the two apart. One
    // catch-all here covers every current AND future op uniformly,
    // instead of relying on each handler to remember its own check.
    if (evt.ok === false) {
      clog(`control_response FAILED: op=${evt.op} stderr=${evt.stderr || "(none)"}`);
    }
    if (evt.op === "transcript_reconcile") {
      if (evt.ok) {
        try {
          const missing = JSON.parse(evt.stdout || "[]").filter((e) => e && e.text && !isLeakedInternalText(e.text));
          if (missing.length > 0) {
            clog(`transcript_reconcile: taking back ${missing.length} entries`);
            const list = loadTranscript();
            for (const e of missing) list.push({ role: e.role, text: e.text, attachments: e.attachments || [], ts: e.ts });
            list.sort((a, b) => (a.ts || 0) - (b.ts || 0));
            while (list.length > TRANSCRIPT_MAX) list.shift();
            localStorage.setItem(TRANSCRIPT_KEY, JSON.stringify(list));
            // draw the page again from the repaired transcript, so the entries stand in time order
            messagesEl.innerHTML = "";
            lastBubbleDateKey = null;
            void replayTranscript();
            scheduleVisibleTranscriptSync();
          }
        } catch { /* the window keeps what it has */ }
      }
    } else if (evt.op === "get_history") {
      if (evt.ok) {
        try {
          const entries = JSON.parse(evt.stdout || "[]").filter((e) => !isLeakedInternalText(e && e.text));
          for (const entry of entries) {
            // Bug fix (2026-09-09): this used to hardcode [] here, so a
            // get_history-recovered bubble could never show an attachment at
            // all, even as a recoverable chip -- confirmed live as the actual
            // cause of images silently disappearing (not just losing their
            // preview) across the one restart path that runs almost every
            // time this app reopens. history.ts now extracts {name} for any
            // image/document/file the real transcript shows was attached;
            // renderAttachment (via addBubble) auto-fetches the real bytes
            // for anything that looks like an image.
            const div = addBubble(entry.role, entry.text, entry.attachments || [], { persist: true, ts: entry.ts });
            const filePath = extractDehydratedFilePath(entry.text);
            if (filePath) addExpandLink(div, filePath);
          }
          if (entries.length > 0) addRestoredLine();
        } catch { /* leave the chat empty rather than show garbage */ }
      }
    // edition:cut claude-openai answer source (control responses)
    } else if (evt.op === "auth_status") {
      // Bug fix (2026-09-16), per explicit instruction ("все время
      // предлагается логин... но нигде не индицируется состояние уже
      // существующих подписок"): authStatusText already correctly said
      // "Logged in as ..." once its own bug (settings batch stuck on
      // "Checking..." -- fixed separately) let it actually resolve, but
      // "Log in to Claude" sat right next to it regardless, unconditionally,
      // whether logged in or not -- nothing ever toggled it. Looks exactly
      // like being asked to log in again even with a real, active
      // subscription. Show only whichever button is actually actionable.
      try {
        const s = JSON.parse(evt.stdout || "{}");
        authStatusText.textContent = s.loggedIn
          ? `Logged in as ${s.email || "?"} (${s.subscriptionType || s.apiProvider || "unknown plan"})`
          : "Not logged in.";
        loginBtn.style.display = s.loggedIn ? "none" : "";
        logoutBtn.style.display = s.loggedIn ? "" : "none";
      } catch {
        authStatusText.textContent = evt.ok ? "Status unavailable." : (evt.stderr || "Error checking status.");
      }
    } else if (evt.op === "auth_login") {
      appendLinkedText(authLoginOutput, evt.ok ? "\n[done]\n" : "\n[failed]\n");
      sendControl("auth_status");
      sendControl("mode_get");
      sendControl("chat_mode_get");
    } else if (evt.op === "auth_logout") {
      sendControl("auth_status");
      sendControl("mode_get");
      sendControl("chat_mode_get");
    } else if (evt.op === "mode_get") {
      try {
        const m = JSON.parse(evt.stdout || "{}");
        const label = {
          "own-anthropic-oauth": "Your own Claude subscription (logged in above)",
          "own-anthropic-key": "Your own Anthropic API key (pasted below)",
          "sw-proxy": "SquirrelWisdom subscription (metered)",
          "none": "None configured — chat will fail until you set one up below",
        }[m.chatSource] || m.chatSource;
        modeStatusText.textContent = `Chat is currently paid by: ${label}`;
        lastChatSource = m.chatSource || null;
      } catch {
        modeStatusText.textContent = "Status unavailable.";
        lastChatSource = null;
      }
      renderSwUpsellHint();
    // edition:end
    } else if (evt.op === "open_payment_from_settings") {
      swTopUpStatus.textContent = "";
      let url = "";
      try { url = JSON.parse(evt.stdout || "{}").checkoutUrl || ""; } catch { /* the error is shown below */ }
      if (evt.ok && url.startsWith("https://")) {
        const a = document.createElement("a");
        a.href = url;
        a.target = "_blank";
        a.rel = "noopener";
        a.textContent = "Open the payment page";
        swTopUpStatus.appendChild(a);
      } else {
        swTopUpStatus.textContent = evt.stderr || "The payment could not be created.";
      }
    } else if (evt.op === "sw_status") {
      // Bug fix (2026-09-16), same reasoning as auth_status above: "Log in
      // / Register with SquirrelWisdom" showed unconditionally next to the
      // status text, even for an account already logged in with a real
      // balance -- swapped for "Top up" (only actually useful once logged
      // in) so the two buttons together reflect current state instead of
      // both always being offered regardless of it.
      try {
        const s = JSON.parse(evt.stdout || "{}");
        if (!s.loggedIn) {
          swAccountStatus.textContent = "Not logged in to SquirrelWisdom.";
        } else if (s.balanceError) {
          swAccountStatus.textContent = `Logged in as ${s.email}. Balance check failed: ${s.balanceError}`;
        } else {
          swAccountStatus.textContent = `Logged in as ${s.email}. Balance: ${s.balancePia} PIA.`;
        }
        // edition:cut claude-openai answer source (control responses)
        lastSwLoggedIn = !!s.loggedIn;
        // edition:end
        swLoginBtn.style.display = s.loggedIn ? "none" : "";
        swTopUpBtn.style.display = s.loggedIn ? "" : "none";
        // edition:cut claude-openai answer source (control responses)
        // Per explicit instruction (2026-10-13): mirrors chat_mode_eligible's
        // own SW-side condition exactly (logged in AND a positive balance) --
        // see lastSwUsable's own declaration for the incident this fixes.
        // Only refetch on an actual transition, not every poll tick (sw_status
        // polls repeatedly; chat_mode_get isn't free to spam).
        const usable = !!s.loggedIn && !s.balanceError && Number(s.balancePia) > 0;
        if (lastSwUsable !== null && usable !== lastSwUsable) sendControl("chat_mode_get");
        lastSwUsable = usable;
        // edition:end
      } catch {
        swAccountStatus.textContent = "Status unavailable.";
        // edition:cut claude-openai answer source (control responses)
        lastSwLoggedIn = null;
        lastSwUsable = null;
        // edition:end
      }
      // edition:cut claude-openai answer source (control responses)
      renderSwUpsellHint();
      // edition:end
    // edition:cut claude-openai answer source (control responses)
    } else if (evt.op === "chat_mode_get") {
      // The switcher itself lives in the native tab header (MainWindow),
      // not on this page -- just report the state up to it.
      let state = { mode: "claude", available: { claude: false, sw: false, openai: false } };
      try {
        const m = JSON.parse(evt.stdout || "{}");
        state = { mode: m.mode || "claude", available: m.available || state.available };
      } catch {}
      if (window.chrome?.webview) window.chrome.webview.postMessage({ type: "tab_state", tabId, mode: state.mode, available: state.available });
    } else if (evt.op === "model_override_get") {
      if (evt.ok) {
        modelOverrides = JSON.parse(evt.stdout || "{}");
        const claudeOrder = ["haiku", "sonnet", "opus"];
        const claudeOptions = (modelOverrides.claude.options || []).slice().sort((a, b) => claudeOrder.indexOf(a) - claudeOrder.indexOf(b));
        fillModelSelect(claudeModelSelect, claudeOptions.map((id) => ({ id, displayName: id.charAt(0).toUpperCase() + id.slice(1) })), modelOverrides.claude.selected, "Auto (Haiku → Sonnet → Opus)");
        fillModelSelect(openaiModelSelect, lastOpenaiModels, modelOverrides.openai.selected);
      }
    } else if (evt.op === "model_override_set") {
      if (!evt.ok) addBanner(`Could not change the model: ${evt.stderr || "unknown error"}`);
      sendControl("model_override_get");
    } else if (evt.op === "openai_status") {
      renderOpenaiStatus(evt.ok ? JSON.parse(evt.stdout || "{}") : { error: evt.stderr });
    } else if (evt.op === "openai_key_get") {
      if (evt.ok) {
        const s = JSON.parse(evt.stdout || "{}");
        openaiKeyStatus.textContent = s.isSet ? "A key is currently saved." : "No key saved.";
      } else {
        openaiKeyStatus.textContent = "";
      }
    } else if (evt.op === "openai_key_set") {
      if (!evt.ok) addBanner(`Could not save the OpenAI key: ${evt.stderr || "unknown error"}`);
      sendControl("openai_key_get");
      sendControl("chat_mode_get");
    } else if (evt.op === "openai_login" || evt.op === "openai_logout" || evt.op === "openai_cancel_login") {
      if (!evt.ok) addBanner(`OpenAI: ${evt.stderr || "unknown error"}`);
      sendControl("openai_status");
      sendControl("chat_mode_get");
    } else if (evt.op === "chat_mode_set") {
      if (!evt.ok) addBanner(`Could not change chat mode: ${evt.stderr || "unknown error"}`);
      sendControl("chat_mode_get");
    // edition:end
    } else if (evt.op === "clear_tab") {
      if (evt.ok) {
        clearLocalTranscript();
        setStatusBarText("Conversation cleared.", 3000);
      } else {
        addBanner(`Could not clear this conversation: ${evt.stderr || "unknown error"}`);
      }
    } else if (evt.op === "ratatosk_status_get") {
      try {
        const s = JSON.parse(evt.stdout || "{}");
        const ownerLine = s.ownerEmail ? `You: ${s.ownerEmail}` : "You: not logged in to SquirrelWisdom.";
        const carolineLine = s.carolineEmail ? `Caroline: ${s.carolineEmail}` : "Caroline: no account registered yet.";
        ratatoskStatusText.textContent = `${ownerLine}  |  ${carolineLine}`;
        ratatoskRegisterBtn.disabled = !!s.carolineEmail;
        ratatoskRegisterBtn.textContent = s.carolineEmail ? "Registered" : "Register Caroline's own account";
      } catch {
        ratatoskStatusText.textContent = "Status unavailable.";
      }
    } else if (evt.op === "ratatosk_own_account_register") {
      if (!evt.ok) addBanner(`Could not register Caroline's Ratatosk account: ${evt.stderr || "unknown error"}`);
      sendControl("ratatosk_status_get");
    } else if (evt.op === "ratatosk_stop_session") {
      ratatoskStopBtn.disabled = false;
      ratatoskStopBtn.textContent = "Stop current Ratatosk turn";
      try {
        const s = JSON.parse(evt.stdout || "{}");
        setStatusBarText(s.stopped ? "Stopped the current Ratatosk turn." : "Nothing was running on Ratatosk to stop.", 3000);
      } catch {
        setStatusBarText("Ratatosk stop request sent.", 3000);
      }
    // edition:cut claude-openai answer source (control responses)
    } else if (evt.op === "own_anthropic_key_get") {
      try {
        const s = JSON.parse(evt.stdout || "{}");
        ownAnthropicKeyStatus.textContent = s.isSet ? "A key is currently saved." : "No key saved.";
      } catch {
        ownAnthropicKeyStatus.textContent = "";
      }
    } else if (evt.op === "own_anthropic_key_set") {
      ownAnthropicKeyInput.value = "";
      sendControl("own_anthropic_key_get");
      sendControl("mode_get");
      sendControl("chat_mode_get");
    // edition:end
    } else if (evt.op === "login_submit") {
      // edition:cut claude-openai answer source (control responses)
      sendControl("mode_get");
      // edition:end
      sendControl("sw_status");
      // edition:cut claude-openai answer source (control responses)
      sendControl("chat_mode_get");
      // edition:end
    } else if (evt.op === "open_login_from_settings") {
      // edition:cut claude cli mcp management
      // Nothing to do here -- the actual login form opens via the
      // server-initiated "open_login" event this triggers (see chat.js's
      // open_login handler below), same as ensure_squirrelwisdom_login.
    } else if (evt.op === "mcp_list") {
      renderMcpList(evt.stdout || evt.stderr || "");
    } else if (evt.op === "mcp_add" || evt.op === "mcp_remove") {
      if (!evt.ok) addBanner(`MCP server change failed: ${evt.stderr || evt.stdout || "unknown error"}`);
      sendControl("mcp_list");
      // edition:end
    } else if (evt.op === "persona_get") {
      try {
        const { edit } = JSON.parse(evt.stdout || "{}");
        personaProfile.value = edit.profileKey || "custom";
        if (edit.profileKey === "custom") {
          personaName.value = edit.custom.name || "";
          personaGender.value = edit.custom.gender || "";
          personaAge.value = edit.custom.age || "";
          personaBio.value = edit.custom.bio || "";
          personaBiography.value = "";
          personaPhotosDir.value = "";
        } else {
          const o = (edit.overrides && edit.overrides[edit.profileKey]) || {};
          personaName.value = o.name || "";
          personaGender.value = o.gender || "";
          personaAge.value = o.age || "";
          personaBio.value = o.bio || "";
          personaBiography.value = o.biography || "";
          personaPhotosDir.value = o.photosDir || "";
        }
        updatePersonaFieldsVisibility();
      } catch { /* leave fields as-is */ }
    } else if (evt.op === "persona_set") {
      if (!evt.ok) addBanner(`Could not save personality: ${evt.stderr || "unknown error"}`);
    } else if (evt.op === "persona_reset") {
      if (!evt.ok) addBanner(`Could not reset profile: ${evt.stderr || "unknown error"}`);
      else sendControl("persona_get");
    } else if (evt.op === "instructions_list" || evt.op === "instructions_forget") {
      try { renderInstructions(JSON.parse(evt.stdout || "[]")); } catch { /* leave as-is */ }
    } else if (evt.op === "notification_policy_get" || evt.op === "notification_policy_set") {
      try { renderNotificationModes(JSON.parse(evt.stdout || "{}")); } catch { /* leave as-is */ }
    } else if (evt.op === "continuous_dialogue_get" || evt.op === "continuous_dialogue_set") {
      try {
        continuousDialogueEnabled.checked = !!JSON.parse(evt.stdout || "{}").enabled;
      } catch { /* leave as-is */ }
    } else if (evt.op === "visual_mode_get") {
      try {
        const v = JSON.parse(evt.stdout || "{}");
        visualModeState = { enabled: !!v.enabled, available: !!v.available };
        visualModeEnabled.checked = !!v.enabled;
        // Per explicit instruction: visible but disabled for a custom profile, not hidden.
        visualModeEnabled.disabled = !v.available;
        visualModeUnavailableHint.style.display = v.available ? "none" : "block";
      } catch { /* leave as-is */ }
    } else if (["agents_get", "agent_delete", "agent_correct", "stop_everything", "resume_everything"].includes(evt.op)) {
      if (!evt.ok) addBanner(`Agents: ${evt.stderr || "unknown error"}`);
      try { renderAgents(JSON.parse(evt.stdout || "null")); } catch { /* leave as-is */ }
    } else if (evt.op === "local_stt_get") {
      try {
        const v = JSON.parse(evt.stdout || "{}");
        localSttEnabled.checked = !!v.enabled;
        // Visible but disabled when the model wasn't installed, same
        // pattern as visual_mode_get's own available/enabled split.
        localSttEnabled.disabled = !v.available;
        localSttUnavailableHint.style.display = v.available ? "none" : "block";
      } catch { /* leave as-is */ }
    } else if (evt.op === "local_stt_set") {
      if (!evt.ok) addBanner(`Could not change speech recognition setting: ${evt.stderr || "unknown error"}`);
    } else if (evt.op === "tts") {
      const cb = pendingTtsRequests.get(evt.requestId);
      pendingTtsRequests.delete(evt.requestId);
      cb?.(evt.ok, evt.stdout, evt.stderr);
    } else if (evt.op === "stt") {
      const cb = pendingSttRequests.get(evt.requestId);
      pendingSttRequests.delete(evt.requestId);
      cb?.(evt.ok, evt.stdout, evt.stderr);
      if (!evt.ok) addBanner(`Could not transcribe audio: ${evt.stderr || "unknown error"}`);
    } else if (evt.op === "open_file") {
      if (!evt.ok) addBanner(`Could not open that file: ${evt.stderr || "unknown error"}`);
    } else if (evt.op === "file_download") {
      const cb = pendingDownloadRequests.get(evt.requestId);
      pendingDownloadRequests.delete(evt.requestId);
      let parsed = null;
      try { parsed = evt.ok ? JSON.parse(evt.stdout || "null") : null; } catch { parsed = null; }
      cb?.(evt.ok, parsed, evt.stderr);
    } else if (evt.op === "expand_dehydrated_ref") {
      const cb = pendingExpandRequests.get(evt.requestId);
      pendingExpandRequests.delete(evt.requestId);
      let parsed = null;
      try { parsed = evt.ok ? JSON.parse(evt.stdout || "null") : null; } catch { parsed = null; }
      cb?.(evt.ok, parsed, evt.stderr);
    } else if (evt.op === "find_attachment") {
      const cb = pendingFindAttachmentRequests.get(evt.requestId);
      pendingFindAttachmentRequests.delete(evt.requestId);
      let parsed = null;
      try { parsed = evt.ok ? JSON.parse(evt.stdout || "null") : null; } catch { parsed = null; }
      cb?.(evt.ok, parsed, evt.stderr);
    }
  }

  // A preview the browser cannot show (a codec it lacks, a file gone) leaves only the link.
  messagesEl.addEventListener("error", (e) => {
    if (e.target.classList?.contains("file-preview")) e.target.remove();
  }, true);

  messagesEl.addEventListener("click", (e) => {
    // In RoCat (chrome://caroline) a picture or a video opens in a tab of the browser itself, not in an app of the
    // system: a window the page opens becomes a tab of the window the chat stands in.
    const media = e.target.closest(".doc-link, img.file-preview");
    if (media && location.protocol === "chrome:" && !e.target.closest(".file-download")
        && !media.dataset.folder && mediaKind(media.dataset.path || "")) {
      e.preventDefault();
      // noopener (2026-12-30): a window opened with its opener is made in the opener's process, and while her Playwright is attached
      // to the browser a new page waits for it: the whole of chrome://caroline (her panel, her agents, the mail) stood still
      window.open(`http://127.0.0.1:${port}/api/local-file?path=${encodeURIComponent(media.dataset.path)}`, "_blank", "noopener");
      return;
    }
    if (e.target.closest("video.file-preview")) return;   // its own controls
    const preview = e.target.closest("img.file-preview");
    if (preview) {
      e.preventDefault();
      if (window.carolineDownloadOnly) downloadBackendFile(preview.dataset.path);
      else sendControl("open_file", { path: preview.dataset.path });
      return;
    }
    const hostLink = e.target.closest(".host-download");
    if (hostLink) {
      e.preventDefault();
      if (window.chrome?.webview) window.chrome.webview.postMessage({ type: "host_download", tabId, kind: hostLink.dataset.kind, target: hostLink.dataset.target });
      else addBanner("This link can only be downloaded inside the Ferret editor.");
      return;
    }
    const dl = e.target.closest(".file-download");
    const link = e.target.closest(".doc-link");
    if (!dl && !link) return;
    e.preventDefault();
    if (link && link.dataset.folder && !dl) {
      if (window.carolineDownloadOnly) addBanner("A folder cannot be downloaded or opened here; ask Caroline for the files in it.");
      else sendControl("open_file", { path: link.dataset.path });
    } else if (dl || window.carolineDownloadOnly) downloadBackendFile((dl || link).dataset.path);
    else sendControl("open_file", { path: link.dataset.path });
  });

  // file_download: the bytes of a file of her backend's machine, chunk by
  // chunk over this tab's WebSocket, then saved by the browser as a download.
  const pendingDownloadRequests = new Map(); // requestId -> callback(ok, parsedStdout, stderr)
  let downloadSeq = 0;
  function requestDownloadChunk(path, offset) {
    return new Promise((resolve) => {
      const requestId = `dl-${++downloadSeq}`;
      pendingDownloadRequests.set(requestId, (ok, parsed, stderr) => resolve({ ok, parsed, stderr }));
      sendControl("file_download", { path, offset, requestId });
    });
  }
  async function downloadBackendFile(path) {
    if (!wsConnected) { addBanner("Not connected to Caroline -- the file cannot be downloaded right now."); return; }
    const parts = [];
    let offset = 0, name = "file", mimeType = "application/octet-stream";
    for (;;) {
      const { ok, parsed, stderr } = await requestDownloadChunk(path, offset);
      if (!ok || !parsed) { addBanner(`Could not download ${path}: ${stderr || "unknown error"}`); return; }
      name = parsed.name || name; mimeType = parsed.mimeType || mimeType;
      const bin = atob(parsed.dataBase64 || "");
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      parts.push(bytes);
      offset += bytes.length;
      if (parsed.size) setStatusBarText(`Downloading ${name}... ${Math.round((offset / parsed.size) * 100)}%`);
      if (parsed.done || bytes.length === 0) break;
    }
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob(parts, { type: mimeType }));
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    setStatusBarText(`Downloaded ${name}.`, 4000);
  }

  // edition:cut claude cli mcp management
  // "name: command args - status" (one per line, from `claude mcp list`) ->
  // a short "name — status" listing. Keeps the raw command out of the
  // read-only view (it's internal paths, not useful to read) while the
  // add/remove forms below still work with the full command directly.
  function renderMcpList(raw) {
    mcpListOutput.innerHTML = "";
    const lines = raw.split("\n").map((l) => l.trim()).filter(Boolean);
    let any = false;
    for (const line of lines) {
      const m = line.match(/^([^\s:][^:]*):\s*.+?-\s*(✔?\s*Connected|⏸?\s*Pending[^,]*|.+)$/);
      if (!m) continue;
      any = true;
      const row = document.createElement("div");
      row.textContent = `${m[1].trim()}  —  ${m[2].trim()}`;
      mcpListOutput.appendChild(row);
    }
    if (!any) mcpListOutput.textContent = raw || "(no servers)";
  }

  // edition:end
  // Bug fix (2026-09-16), confirmed live via caroline.log ("поставь куда
  // надо логи и сам их читай"): this whole batch is fired exactly ONCE,
  // at the moment Settings is opened -- sendControl() silently no-ops
  // (`if (!ws || ws.readyState !== WebSocket.OPEN) return;`) if the
  // socket isn't open THAT INSTANT, with no error, no retry, nothing.
  // Confirmed backend-side: zero of these nine ops were ever received
  // for 6+ days across many restarts, while the WS's own reconnect log
  // shows a real ~20-30s window after every backend (re)start where it's
  // genuinely not open yet (matching init_received's own elapsed_ms).
  // Anyone opening Settings during that window got every field stuck on
  // its static "Checking.../Loading..." placeholder forever -- nothing
  // ever re-requested it once the connection actually came up. Extracted
  // so the SAME batch can be re-fired from the WS "open" handler below
  // whenever Settings happens to already be open at (re)connect time,
  // not just at the original click.
  function refreshSettingsPanel() {
    // edition:cut claude-openai answer source (settings)
    sendControl("auth_status");
    sendControl("mcp_list");
    // edition:end
    sendControl("persona_get");
    sendControl("instructions_list");
    sendControl("notification_policy_get");
    sendControl("visual_mode_get");
      sendControl("continuous_dialogue_get");
    sendControl("local_stt_get");
    sendControl("agents_get");
    // edition:cut claude-openai answer source (settings)
    sendControl("mode_get");
    // edition:end
    sendControl("sw_status");
    // edition:cut claude-openai answer source (settings)
    sendControl("chat_mode_get");
    sendControl("own_anthropic_key_get");
    sendControl("openai_status");
    sendControl("openai_key_get");
    sendControl("model_override_get");
    // edition:end
    sendControl("ratatosk_status_get");
  }

  // edition:cut openai and model settings
  // Renders the OpenAI settings block; while a browser sign-in is pending it
  // keeps polling until the backend reports it finished.
  let lastOpenaiModels = [];
  function fillModelSelect(select, models, selected, autoLabel) {
    select.textContent = "";
    const auto = document.createElement("option");
    auto.value = ""; auto.textContent = autoLabel || "Automatic";
    select.appendChild(auto);
    for (const m of models) {
      const o = document.createElement("option");
      o.value = m.id; o.textContent = m.displayName || m.id;
      select.appendChild(o);
    }
    select.value = selected && models.some((m) => m.id === selected) ? selected : "";
  }
  claudeModelSelect.addEventListener("change", () => sendControl("model_override_set", { provider: "claude", model: claudeModelSelect.value || null }));
  openaiModelSelect.addEventListener("change", () => sendControl("model_override_set", { provider: "openai", model: openaiModelSelect.value || null }));

  function renderOpenaiStatus(s) {
    clearTimeout(openaiPollTimer);
    lastOpenaiModels = s.models || [];
    fillModelSelect(openaiModelSelect, lastOpenaiModels, modelOverrides.openai && modelOverrides.openai.selected);
    const login = s.login;
    const pending = !!login && login.state === "pending";
    openaiLogoutBtn.style.display = s.loggedIn ? "" : "none";
    openaiChatgptBtn.disabled = openaiDeviceBtn.disabled = !s.installed || pending;
    openaiKeySaveBtn.disabled = openaiKeyClearBtn.disabled = !s.installed;
    // This status is ChatGPT/device only -- a saved API key is reported
    // separately by openai_key_get, same split as Claude's auth_status vs
    // own_anthropic_key_get.
    if (s.error) openaiStatusText.textContent = `Status unavailable: ${s.error}`;
    else if (!s.installed) openaiStatusText.textContent = s.unavailableReason || "OpenAI support is not installed.";
    else if (s.loggedIn) {
      const how = "ChatGPT" + (s.plan ? ` (${s.plan})` : "") + (s.email ? ` -- ${s.email}` : "");
      openaiStatusText.textContent = `Signed in: ${how}`;
    } else openaiStatusText.textContent = "Not signed in with ChatGPT.";
    if (pending) {
      openaiPendingBox.style.display = "";
      if (login.url) {
        setLinkedText(openaiPendingBox, login.userCode
          ? `Open ${login.url} and enter the code ${login.userCode}. Waiting for you to finish…`
          : `The sign-in page is opening in your browser. If it did not, open ${login.url} . Waiting for you to finish…`);
      } else {
        openaiPendingBox.textContent = "Finish signing in in the browser window that opened. Waiting…";
      }
      openaiPollTimer = setTimeout(() => sendControl("openai_status"), 2000);
    } else if (login && login.state === "error") {
      openaiPendingBox.style.display = "";
      openaiPendingBox.textContent = `Sign-in failed: ${login.error || "not completed"}`;
    } else {
      openaiPendingBox.style.display = "none";
      if (login && login.state === "done") sendControl("chat_mode_get");
    }
  }

  openaiChatgptBtn.addEventListener("click", () => sendControl("openai_login", { method: "chatgpt" }));
  openaiDeviceBtn.addEventListener("click", () => sendControl("openai_login", { method: "device" }));
  openaiLogoutBtn.addEventListener("click", () => sendControl("openai_logout"));
  openaiKeySaveBtn.addEventListener("click", () => {
    const key = openaiKeyInput.value.trim();
    if (!key) return;
    openaiKeyInput.value = "";
    sendControl("openai_key_set", { apiKey: key });
  });
  openaiKeyClearBtn.addEventListener("click", () => {
    sendControl("openai_key_set", { apiKey: null });
  });

  // edition:end
  // Global hotkeys (backend GET/POST /api/settings/hotkeys): shown only when a host registers them (RoCat); a change tells the host.
  const hotkeyBase = `http://127.0.0.1:${port}/api/settings/hotkeys`;
  const vkOf = (text) => {
    const t = text.trim().toUpperCase();
    if (/^[A-Z0-9]$/.test(t)) return t.charCodeAt(0);
    const f = /^F(\d{1,2})$/.exec(t);
    return f && +f[1] >= 1 && +f[1] <= 24 ? 0x70 + +f[1] - 1 : 0;
  };
  const keyName = (vk) => (vk >= 0x70 && vk <= 0x87 ? `F${vk - 0x6f}` : String.fromCharCode(vk));
  const setMods = (box, flags) => box.querySelectorAll("input").forEach((i) => { i.checked = (flags & +i.dataset.bit) !== 0; });
  const getMods = (box) => Array.from(box.querySelectorAll("input")).reduce((a, i) => a | (i.checked ? +i.dataset.bit : 0), 0);
  function loadHotkeys() {
    fetch(hotkeyBase).then((r) => (r.ok ? r.json() : null)).then((h) => {
      const section = document.getElementById("hotkeysSection");
      if (!h || !h.hosted) { section.style.display = "none"; return; }
      section.style.display = "";
      setMods(document.getElementById("hotkeyMods"), h.modifiers);
      setMods(document.getElementById("hotkeyVoiceMods"), h.voiceModifiers);
      document.getElementById("hotkeyKey").value = keyName(h.virtualKey);
      document.getElementById("hotkeyVoiceKey").value = keyName(h.voiceVirtualKey);
    }).catch(() => {});
  }
  document.getElementById("hotkeysSaveBtn").addEventListener("click", () => {
    const status = document.getElementById("hotkeysStatus");
    const body = {
      modifiers: getMods(document.getElementById("hotkeyMods")), virtualKey: vkOf(document.getElementById("hotkeyKey").value),
      voiceModifiers: getMods(document.getElementById("hotkeyVoiceMods")), voiceVirtualKey: vkOf(document.getElementById("hotkeyVoiceKey").value),
    };
    fetch(hotkeyBase, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then((r) => r.json()).then((r) => {
        status.textContent = r.ok ? "Saved." : (r.error || "Not saved.");
        if (r.ok && window.chrome?.webview) window.chrome.webview.postMessage({ type: "hotkeys_changed" });
      }).catch(() => { status.textContent = "Not saved."; });
  });
  function openSettings(section) {
    settingsOverlay.classList.add("open");
    loadHotkeys();
    // edition:cut claude-openai answer source (settings)
    sendControl("openai_status");
    sendControl("openai_key_get");
    sendControl("model_override_get");
    setLinkedText(authLoginOutput, "");
    authLoginOutput.style.display = "none";
    // edition:end
    refreshSettingsPanel();
    buildSettingsTabs();
    // "I have my own Claude / OpenAI account" in the sign-in modal lands on that provider's block; the agents chip on the
    // reminders, a top-up on the billing block.
    if (typeof section === "string" && section) {
      const want = { agents: "reminders", topup: "account" }[section.toLowerCase()] || section.toLowerCase();
      const heading = Array.from(settingsOverlay.querySelectorAll("h4"))
        .find((h) => h.textContent.trim().toLowerCase().startsWith(want));
      const place = heading && heading.closest(".settings-section");
      if (place && place.dataset.tab) showSettingsTab(place.dataset.tab);
      if (heading) heading.scrollIntoView({ block: "start" });
    }
  }

  // The settings are laid out on tabs (the owner, 2026-12-30: «разложить настройки по табам»): every section names its tab
  // (data-tab in chat.html); a tab with no section in this edition is not shown. The last tab chosen opens next time.
  const SETTINGS_TABS = [["general", "General"], ["voice", "Voice"], ["rules", "Rules"], ["reminders", "Reminders"],
    ["accounts", "Accounts"], ["models", "Models"], ["advanced", "Advanced"]];
  const settingsTabsNav = document.getElementById("settingsTabs");
  const settingsPanel = settingsOverlay.querySelector(".settings-panel");
  const settingsSections = () => Array.from(settingsOverlay.querySelectorAll(".settings-section[data-tab]"));
  function buildSettingsTabs() {
    if (settingsTabsNav.childElementCount) return;
    const present = new Set(settingsSections().map((s) => s.dataset.tab));
    for (const [key, label] of SETTINGS_TABS) {
      if (!present.has(key)) continue;
      const b = document.createElement("button");
      b.type = "button";
      b.className = "settings-tab";
      b.dataset.tab = key;
      b.textContent = label;
      b.addEventListener("click", () => showSettingsTab(key));
      settingsTabsNav.append(b);
    }
    let kept = "";
    try { kept = localStorage.getItem("caroline:settings:tab") || ""; } catch { /* no storage: the first tab */ }
    showSettingsTab(kept);
  }
  function showSettingsTab(key) {
    const sections = settingsSections();
    if (!sections.some((s) => s.dataset.tab === key)) key = sections.length ? sections[0].dataset.tab : "";
    for (const s of sections) s.classList.toggle("settings-off", s.dataset.tab !== key);
    for (const b of settingsTabsNav.children) b.classList.toggle("on", b.dataset.tab === key);
    try { localStorage.setItem("caroline:settings:tab", key); } catch { /* no storage */ }
    settingsPanel.scrollTop = 0;
  }

  // The gear, the agents chip and a top-up: in RoCat the settings tab (one tab, taken again when open), elsewhere the panel.
  function showSettings(section) {
    if (IN_ROCAT && !SETTINGS_VIEW) {
      const q = `view=settings&tab=settings&port=${encodeURIComponent(port)}${typeof section === "string" && section ? `&section=${encodeURIComponent(section)}` : ""}`;
      window.open(`chat.html?${q}`, "caroline-settings");
      return;
    }
    openSettings(section);
  }

  // The settings tab's own sign-in form (see SETTINGS_VIEW at the top): the answer goes where the panel host's would.
  const settingsLoginOverlay = document.getElementById("settingsLoginOverlay");
  let settingsLoginAnswer = null;
  window.carolineSettingsLogin = (m, answer) => {
    settingsLoginAnswer = answer;
    document.getElementById("settingsLoginError").textContent = m.error || "";
    settingsLoginOverlay.classList.add("open");
    document.getElementById("settingsLoginEmail").focus();
  };
  function finishSettingsLogin(cancelled) {
    const answer = settingsLoginAnswer;
    settingsLoginAnswer = null;
    settingsLoginOverlay.classList.remove("open");
    const password = document.getElementById("settingsLoginPassword");
    if (answer) {
      answer({ cancelled, email: document.getElementById("settingsLoginEmail").value, password: password.value,
        isRegister: document.getElementById("settingsLoginRegister").checked });
    }
    password.value = "";
  }
  document.getElementById("settingsLoginForm").addEventListener("submit", (e) => { e.preventDefault(); finishSettingsLogin(false); });
  document.getElementById("settingsLoginCancelBtn").addEventListener("click", () => finishSettingsLogin(true));

  // Reminders and agents (backend app/akinakes_agents.py): the list with spend; a reminder is deleted here, an agent is
  // handled on its own page (agents.html, Akinakes Agents in Cat Tools); Stop everything.
  function agentsWhen(row) {
    const parts = [];
    if (row.state === "round") parts.push("running now");
    if (row.mode === "cron") parts.push(`every ${row.cron}, next ${(row.next || "").replace("T", " ").slice(0, 16)}`);
    else if (row.mode === "once") parts.push(`once at ${(row.next || "").replace("T", " ").slice(0, 16)}`);
    else if (row.mode === "until_finished") parts.push("works until finished");
    else if (row.mode === "watch") parts.push("wakes on a change");
    if (row.pausedUntil) parts.push(`paused until ${row.pausedUntil.replace("T", " ").slice(0, 16)}`);
    return parts.join(" · ");
  }

  function agentsSpend(s) {
    return `${s.rounds} round${s.rounds === 1 ? "" : "s"} · ${Math.round(s.pia)} PIA ($${s.usd.toFixed(2)})`;
  }

  var lastAgentsData = null;   // var: a status can arrive before this line has run (no temporal dead zone)
  function renderAgents(data) {
    if (data) lastAgentsData = data;
    // The counter also counts this tab's running executors (PLAN-AKINAKES-AGENTS section 1), so it shows even
    // before the agents list has come.
    if (!data) {
      if (!carolineExecutors) return;
      data = { rows: [], total: { pia: 0 } };
    }
    const rows = data.rows || [];
    agentsStopAllBtn.style.display = data.stopped ? "none" : "";
    agentsResumeBtn.style.display = data.stopped ? "" : "none";
    if (rows.length || data.stopped || carolineExecutors) {
      agentsChip.style.display = "";
      agentsChip.classList.toggle("stopped", !!data.stopped);
      const agents = rows.filter((r) => r.kind === "agent").length + carolineExecutors;
      const reminders = rows.length - (agents - carolineExecutors);
      agentsChip.textContent = data.stopped
        ? "All stopped"
        : `${agents} agent${agents === 1 ? "" : "s"} · ${reminders} reminder${reminders === 1 ? "" : "s"} · ${Math.round(data.total.pia)} PIA`;
    } else {
      agentsChip.style.display = "none";
    }
    agentsList.textContent = "";
    if (!rows.length) {
      agentsList.textContent = "Nothing runs on its own.";
      return;
    }
    for (const row of rows) {
      const box = document.createElement("div");
      box.className = "agents-row";
      box.style.marginLeft = `${(row.depth || 0) * 16}px`;
      const title = document.createElement("div");
      title.className = "agents-title";
      const kind = document.createElement("span");
      kind.textContent = `${row.kind === "agent" ? "Agent" : "Reminder"}: `;
      title.append(kind, longText(row.title));
      const meta = document.createElement("div");
      meta.className = "agents-meta";
      meta.textContent = [agentsWhen(row), `spent ${agentsSpend(row.spend)}`, row.step ? `at: ${row.step}` : ""].filter(Boolean).join(" · ");
      const actions = document.createElement("div");
      actions.className = "agents-actions";
      if (row.kind === "agent") {
        const openBtn = document.createElement("button");
        openBtn.className = "secondary";
        openBtn.textContent = "Open";
        openBtn.addEventListener("click", () => openAgentsPage(row.id));
        actions.append(openBtn);
        box.append(title, meta, actions);
        agentsList.append(box);
        continue;
      }
      const deleteBtn = document.createElement("button");
      deleteBtn.textContent = "Delete";
      deleteBtn.title = row.kind === "agent" ? "Delete the agent with everything tied to it, the agents it created too" : "Cancel the reminder";
      deleteBtn.addEventListener("click", () => {
        const what = row.kind === "agent" ? `the agent "${row.title}" and the agents it created` : `the reminder "${row.title}"`;
        askConfirm(`Delete ${what}?`, "Delete", () => sendControl("agent_delete", { id: row.id }));
      });
      actions.append(deleteBtn);
      box.append(title, meta, actions);
      agentsList.append(box);
    }
    const total = document.createElement("div");
    total.className = "agents-total";
    total.textContent = `Spent in all: ${Math.round(data.total.pia)} PIA ($${data.total.usd.toFixed(2)})`;
    agentsList.append(total);
  }

  function openAgentsPage(id) {
    window.open(`agents.html?port=${encodeURIComponent(port)}${id ? `#${encodeURIComponent(id)}` : ""}`, "_blank", "noopener");
  }
  document.getElementById("agentsPageBtn").addEventListener("click", () => openAgentsPage());
  agentsStopAllBtn.addEventListener("click", () => sendControl("stop_everything"));
  agentsResumeBtn.addEventListener("click", () => sendControl("resume_everything"));
  agentsRefreshBtn.addEventListener("click", () => sendControl("agents_get"));
  // A host that does not use her settings panel (the Ferret constructor) shows the list itself.
  agentsChip.addEventListener("click", () => (window.carolineAgentsHost ? window.carolineAgentsHost() : showSettings("agents")));
  // The status bar's chip stays current without the panel open.
  setInterval(() => {
    if (ws && ws.readyState === WebSocket.OPEN) sendControl("agents_get");
  }, 30000);

  ratatoskRegisterBtn.addEventListener("click", () => {
    ratatoskRegisterBtn.disabled = true;
    ratatoskRegisterBtn.textContent = "Registering…";
    sendControl("ratatosk_own_account_register");
  });

  ratatoskStopBtn.addEventListener("click", () => {
    ratatoskStopBtn.disabled = true;
    ratatoskStopBtn.textContent = "Stopping…";
    sendControl("ratatosk_stop_session");
  });

  // edition:cut claude-openai answer source (settings)
  ownAnthropicKeySaveBtn.addEventListener("click", () => {
    const key = ownAnthropicKeyInput.value.trim();
    if (!key) return;
    sendControl("own_anthropic_key_set", { anthropicApiKey: key });
  });
  ownAnthropicKeyClearBtn.addEventListener("click", () => {
    sendControl("own_anthropic_key_set", { anthropicApiKey: null });
  });
  // edition:end
  swLoginBtn.addEventListener("click", () => {
    sendControl("open_login_from_settings");
  });
  const swTopUpForm = document.getElementById("swTopUpForm");
  const swTopUpStatus = document.getElementById("swTopUpStatus");
  swTopUpBtn.addEventListener("click", () => {
    swTopUpForm.style.display = swTopUpForm.style.display === "none" ? "" : "none";
  });
  for (const [id, provider] of [["swPayPalBtn", "paypal"], ["swRevolutBtn", "revolut"]]) {
    document.getElementById(id).addEventListener("click", () => {
      const amountMinor = Math.round(Number(document.getElementById("swTopUpAmount").value) * 100);
      if (!(amountMinor >= 100 && amountMinor <= 100000)) {
        swTopUpStatus.textContent = "The amount must be from 1 to 1000 US dollars.";
        return;
      }
      swTopUpStatus.textContent = "Creating the payment...";
      sendControl("open_payment_from_settings", { provider, amountMinor });
    });
  }
  function showTopUpForm() {
    if (IN_ROCAT && !SETTINGS_VIEW) {
      showSettings("topup");
      return;
    }
    openSettings("topup");
    swTopUpForm.style.display = "";
    swTopUpForm.scrollIntoView({ block: "center" });
  }

  personaSaveBtn.addEventListener("click", () => {
    const profileKey = personaProfile.value;
    const persona = profileKey === "custom"
      ? {
        profileKey,
        name: personaName.value.trim() || "Caroline",
        gender: personaGender.value.trim() || "female",
        age: personaAge.value.trim() || "middle-aged",
        bio: personaBio.value.trim(),
      }
      : {
        // Empty fields here mean "no override, keep the standard profile's
        // own value" (see persona.ts's getPersona merge) -- unlike custom,
        // these must NOT fall back to Caroline-shaped defaults.
        profileKey,
        name: personaName.value.trim() || undefined,
        gender: personaGender.value.trim() || undefined,
        age: personaAge.value.trim() || undefined,
        bio: personaBio.value.trim() || undefined,
        biography: personaBiography.value.trim() || undefined,
        photosDir: personaPhotosDir.value.trim() || undefined,
      };
    sendControl("persona_set", { persona });
    personaSaveBtn.textContent = "Saved ✓ (applies on next session restart)";
    setTimeout(() => { personaSaveBtn.textContent = "Save personality"; }, 3000);
  });

  personaResetBtn.addEventListener("click", () => {
    if (personaProfile.value === "custom") return;
    sendControl("persona_reset", { profileKey: personaProfile.value });
  });

  function closeSettings() {
    if (SETTINGS_VIEW) {
      window.close();   // the settings tab: closing it is the way back to her panel
      return;
    }
    settingsOverlay.classList.remove("open");
  }

  settingsBtn.addEventListener("click", () => showSettings());
  closeSettingsBtn.addEventListener("click", closeSettings);
  settingsOverlay.addEventListener("click", (e) => {
    if (e.target === settingsOverlay) closeSettings();
  });
  if (SETTINGS_VIEW) {
    settingsOverlay.classList.add("open");
    buildSettingsTabs();
    const asked = new URLSearchParams(location.search).get("section");
    if (asked) {
      const want = { agents: "reminders", topup: "account" }[asked.toLowerCase()] || asked.toLowerCase();
      const heading = Array.from(settingsOverlay.querySelectorAll("h4")).find((h) => h.textContent.trim().toLowerCase().startsWith(want));
      const place = heading && heading.closest(".settings-section");
      if (place) showSettingsTab(place.dataset.tab);
      if (asked.toLowerCase() === "topup") document.getElementById("swTopUpForm").style.display = "";
    }
  }

  // Bug fix (2026-09-17), per explicit instruction ("подтверждение
  // стилизованной модалкой"): the confirm modal is the ONLY thing that can
  // trigger clear_tab -- the button itself just opens it.
  window.carolineRequestClear = () => clearConfirmOverlay.classList.add("open");

  // A yes/no question inside the page (confirm() shows nothing in RoCat's side panel and answers "no").
  const askConfirmOverlay = document.getElementById("askConfirmOverlay");
  const askConfirmTitle = document.getElementById("askConfirmTitle");
  const askConfirmOkBtn = document.getElementById("askConfirmOkBtn");
  let askConfirmAction = null;
  function askConfirm(text, okLabel, onYes) {
    askConfirmTitle.textContent = text;
    askConfirmOkBtn.textContent = okLabel;
    askConfirmAction = onYes;
    askConfirmOverlay.classList.add("open");
  }
  const askConfirmClose = () => { askConfirmOverlay.classList.remove("open"); askConfirmAction = null; };
  document.getElementById("askConfirmCancelBtn").addEventListener("click", askConfirmClose);
  askConfirmOverlay.addEventListener("click", (e) => { if (e.target === askConfirmOverlay) askConfirmClose(); });
  askConfirmOkBtn.addEventListener("click", () => { const act = askConfirmAction; askConfirmClose(); if (act) act(); });
  // edition:cut claude-openai answer source (tab header)
  window.carolineSetChatMode = (mode) => sendControl("chat_mode_set", { mode });
  // edition:end
  clearConfirmCancelBtn.addEventListener("click", () => clearConfirmOverlay.classList.remove("open"));
  clearConfirmOverlay.addEventListener("click", (e) => {
    if (e.target === clearConfirmOverlay) clearConfirmOverlay.classList.remove("open");
  });
  clearConfirmOkBtn.addEventListener("click", () => {
    clearConfirmOverlay.classList.remove("open");
    sendControl("clear_tab");
  });

  // Wipes this tab's own local copy -- the backend's own side (the real
  // session file, durability pointers) is cleared server-side by
  // clear_tab's own handler; this only needs to happen once the backend
  // confirms it actually succeeded (see the "clear_tab" branch in
  // handleControlResponse below), not optimistically before that.
  function clearLocalTranscript() {
    try { localStorage.removeItem(TRANSCRIPT_KEY); } catch { /* private mode/quota -- nothing to clear then anyway */ }
    messagesEl.innerHTML = "";
    turnQueue = [];
  }

  // edition:cut claude-openai answer source (settings)
  loginBtn.addEventListener("click", () => {
    setLinkedText(authLoginOutput, "");
    authLoginOutput.style.display = "block";
    sendControl("auth_login");
  });
  logoutBtn.addEventListener("click", () => sendControl("auth_logout"));
  mcpRefreshBtn.addEventListener("click", () => sendControl("mcp_list"));
  mcpAddBtn.addEventListener("click", () => {
    const name = document.getElementById("mcpName").value.trim();
    const command = document.getElementById("mcpCommand").value.trim();
    const args = document.getElementById("mcpArgs").value.trim().split(/\s+/).filter(Boolean);
    if (!name || !command) return;
    sendControl("mcp_add", { name, command, args });
  });
  mcpRemoveBtn.addEventListener("click", () => {
    const name = document.getElementById("mcpRemoveName").value.trim();
    if (!name) return;
    sendControl("mcp_remove", { name });
  });

  // edition:end
  const MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024; // 20MB, matches typical Claude API per-file limits

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(reader.error || new Error("FileReader error"));
      reader.onloadend = () => {
        const result = String(reader.result || "");
        resolve(result.includes(",") ? result.split(",")[1] : result);
      };
      reader.readAsDataURL(file);
    });
  }

  function renderPendingAttachments() {
    attachmentsEl.innerHTML = "";
    pendingAttachments.forEach((a, i) => {
      const chip = document.createElement("div");
      chip.className = "attachment-chip";
      const iconHtml = a.mimeType.startsWith("image/")
        ? `<img class="attachment-thumb" src="data:${a.mimeType};base64,${a.dataBase64}" alt="" />`
        : `<span>${a.mimeType.startsWith("video/") ? "🎬" : "📄"}</span>`;
      chip.innerHTML = `${iconHtml}<span class="name"></span><button title="Remove">✕</button>`;
      chip.querySelector(".name").textContent = a.name;
      chip.querySelector("button").addEventListener("click", () => {
        pendingAttachments.splice(i, 1);
        renderPendingAttachments();
      });
      attachmentsEl.appendChild(chip);
    });
  }

  async function handleFilesSelected(files) {
    for (const file of files) {
      if (file.size > MAX_ATTACHMENT_BYTES) {
        addBanner(`"${file.name}" is too large (max 20MB) — skipped.`);
        continue;
      }
      try {
        const dataBase64 = await readFileAsBase64(file);
        pendingAttachments.push({
          name: file.name,
          mimeType: file.type || "application/octet-stream",
          dataBase64,
        });
      } catch (err) {
        addBanner(`Could not read "${file.name}": ${err.message || err}`);
      }
    }
    renderPendingAttachments();
  }

  attachBtn.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    if (fileInput.files.length) handleFilesSelected(fileInput.files);
    fileInput.value = "";
  });

  // Paste an image/file (Ctrl+V) -- only intercepted when the clipboard
  // actually carries files; a plain text paste (the common case, into
  // inputEl) falls through untouched so normal typing/pasting keeps working.
  document.addEventListener("paste", (e) => {
    const files = e.clipboardData?.files;
    if (files && files.length) {
      e.preventDefault();
      handleFilesSelected(files);
    }
  });

  // Drag-and-drop anywhere in the window. Both dragover and drop need
  // preventDefault -- without it on dragover, the browser refuses the drop
  // entirely and just shows the "not allowed" cursor; without it on drop,
  // it navigates the page to the dropped file instead of handling it here.
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => {
    e.preventDefault();
    if (e.dataTransfer?.files?.length) handleFilesSelected(e.dataTransfer.files);
  });

  // What speech recognition produced for the text now in the input box (2026-10-10),
  // sent alongside the message so the backend can learn from the user's own edits
  // to it -- see backend-py/app/stt_adaptation.py.
  let pendingVoiceTranscript = null;

  function send(voiceOrigin, overrideText) {
    const text = (overrideText !== undefined ? overrideText : inputEl.value).trim();
    if (!text && pendingAttachments.length === 0) return;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      // Previously a silent no-op -- looked exactly like a hung/broken UI
      // (typed text, clicked send, nothing visibly happened) instead of
      // what was actually true: not connected to the backend right now.
      addBanner("Not connected to Caroline's backend right now — message not sent. It'll reconnect automatically; try again in a moment.");
      return;
    }
    // No busy-gate: the backend queues this behind whatever's currently
    // running and processes it next, so there's no reason to make the user
    // wait for the previous turn just to queue up the next one.
    turnQueue.push({ isVoice: !!voiceOrigin, assistantText: "", spoken: false });
    addBubble("user", text, pendingAttachments);
    const voiceTranscript = voiceOrigin ? undefined : pendingVoiceTranscript || undefined;
    pendingVoiceTranscript = null;
    ws.send(JSON.stringify({ type: "user_message", text, attachments: pendingAttachments, voice: !!voiceOrigin, voiceTranscript }));
    inputEl.value = "";
    pendingAttachments = [];
    renderPendingAttachments();
    autoGrow();
    // No eager local setBusy/startHeartbeat here (2026-09-11) -- the
    // backend's submit() flips turn_pending True in the same handler that
    // receives this "user_message", so a "status":"working" message is
    // already on its way back over this same (localhost) connection.
  }

  function stopCurrentTurn(tellBackend = true) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    // Bug fix (2026-09-15), reported three times live ("не реагирует на
    // нажатие, через несколько секунд происходит остановка"): this used to
    // give ZERO local feedback on click, relying entirely on the backend's
    // own "status" WS message to eventually update the UI -- fine when
    // that round-trip is near-instant, but chat_session.py's stop() could
    // legitimately take several real seconds (now separately fixed on that
    // side too). setToolStatus is purely a transient LABEL, not a fake
    // carolineStatus/lamp override -- the backend stays the sole source of
    // truth for the actual state; this just fills the gap the instant the
    // click happens, until the real status update lands and naturally
    // overwrites or clears it (stopHeartbeat()/updateHeartbeatText()).
    setToolStatus("Stopping…");
    if (tellBackend) ws.send(JSON.stringify({ type: "interrupt" }));
    // The interrupted turn never gets a "result" of its own; the backend
    // immediately submits a new synthetic turn telling Caroline she was
    // stopped, which WILL get a real result soon (see chat_session.py's
    // stop()). Collapse turnQueue right here instead of waiting on a wire
    // signal -- there is no more caroline_status "stopped" message
    // (2026-09-11 status redesign) -- otherwise the synthetic turn's own
    // assistantText would append onto whatever partial text the interrupted
    // turn already streamed, corrupting TTS playback for a voice turn. The
    // lamp/heartbeat need no special handling here: the backend's own
    // turn_pending flips (false, then true again for the synthetic turn)
    // publish their own "status" messages that drive both automatically.
    turnQueue.shift();
    turnQueue.unshift({ isVoice: false, assistantText: "", spoken: false });
  }

  // --- Voice input: record until silence (or manual stop), then send ---
  // VAD (adaptive noise-floor + RMS threshold) ported from DictateWin's
  // AudioRecorder.cs -- but NOT its "continuous" mode: here, silence ends
  // the whole recording and sends it, same as a manual stop click, rather
  // than closing just the current segment and starting a fresh one while
  // staying live. Confirmed this is what was wanted -- one utterance, one
  // send, done, not an open-ended continuous dictation stream.
  const VOICE_PREFERRED_MIME_TYPES = [
    "audio/ogg;codecs=opus", "audio/ogg", "audio/webm;codecs=opus", "audio/webm", "audio/wav",
  ];
  // Same shape as DictateWin's AudioRecorder constants.
  const VAD_NOISE_FLOOR_ALPHA = 0.05;
  const VAD_SPEECH_MULTIPLIER = 4.0;
  const VAD_MIN_THRESHOLD = 0.0003;
  const VAD_SILENCE_TIMEOUT_MS = 900;

  let voiceSession = null; // non-null for the whole live session (start click -> stop+send)

  function voiceMimeToFormat(mime) {
    const m = (mime || "").toLowerCase();
    if (m.includes("ogg")) return "ogg";
    if (m.includes("webm")) return "webm";
    if (m.includes("wav")) return "wav";
    return "bin";
  }

  function setMicState(state) {
    micBtn.classList.toggle("recording", state === "recording");
    micBtn.classList.toggle("transcribing", state === "transcribing");
    micBtn.title = state === "recording" ? "Recording… click to stop"
      : state === "transcribing" ? "Transcribing…" : "Voice input";
  }

  function createVoiceRecorder(session) {
    const recorder = session.chosenMime
      ? new MediaRecorder(session.stream, { mimeType: session.chosenMime })
      : new MediaRecorder(session.stream);
    const effectiveMime = recorder.mimeType || session.chosenMime || "audio/webm";
    const chunks = [];
    recorder.ondataavailable = (e) => { if (e?.data?.size) chunks.push(e.data); };
    recorder.onstop = () => {
      processRecording(session, new Blob(chunks, { type: effectiveMime }), effectiveMime);
    };
    recorder.onerror = () => {
      addBanner("Recording error.");
      stopVoiceSession(session, true);
    };
    return recorder;
  }

  async function processRecording(session, blob, mime) {
    if (session !== voiceSession) return; // a newer session already replaced this one
    setMicState("transcribing");
    try {
      if (blob.size > 0) {
        const audioBase64 = await readFileAsBase64(blob);
        const text = await transcribe(audioBase64, voiceMimeToFormat(mime));
        if (session.cancelled) {
          // Cancelled while STT was in flight -- discard the result even
          // though the network round trip itself already completed.
        } else if (text && text.trim()) {
          if (voiceAutoSend.checked) {
            send(true, text.trim());
          } else {
            pendingVoiceTranscript = pendingVoiceTranscript ? `${pendingVoiceTranscript} ${text.trim()}` : text.trim();
            inputEl.value = inputEl.value ? `${inputEl.value} ${text.trim()}` : text.trim();
            autoGrow();
            inputEl.focus();
          }
        }
      }
    } catch (err) {
      // Never leave the mic stuck on "transcribing" over a failed recording --
      // confirmed live as a real failure mode (a stalled STT round trip left
      // the button red indefinitely, with no way to recover short of
      // restarting the whole app).
      addBanner(`Voice input failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      try { session.stream.getTracks().forEach((t) => t.stop()); } catch {}
      try { session.audioCtx.close(); } catch {}
      if (voiceSession === session) voiceSession = null;
      setMicState("idle");
      updateStopBtnVisibility();
      resumeSpeechIfPaused();
    }
  }

  // Runs only while the session hasn't been stopped yet -- stopVoiceSession
  // cancels this loop's pending frame immediately, so there's no need for
  // this function to check session.stopping itself.
  function runVadFrame(session) {
    session.analyser.getFloatTimeDomainData(session.vadData);
    let sum = 0;
    for (let i = 0; i < session.vadData.length; i++) sum += session.vadData[i] * session.vadData[i];
    const rms = Math.sqrt(sum / session.vadData.length);
    const threshold = Math.max(session.noiseFloor * VAD_SPEECH_MULTIPLIER, VAD_MIN_THRESHOLD);

    if (rms > threshold) {
      session.speechDetected = true;
      session.silenceStartAt = null;
    } else if (!session.speechDetected) {
      // Only adapt the floor while apparently not mid-utterance -- matches
      // DictateWin's own reasoning, so a loud sustained voice doesn't drag
      // the floor up and make the VAD deaf to quieter follow-up speech.
      session.noiseFloor = session.noiseFloor * (1 - VAD_NOISE_FLOOR_ALPHA) + rms * VAD_NOISE_FLOOR_ALPHA;
    } else {
      if (session.silenceStartAt === null) {
        session.silenceStartAt = performance.now();
      } else if (performance.now() - session.silenceStartAt > VAD_SILENCE_TIMEOUT_MS) {
        stopVoiceSession(session, false); // silence = stop and send, same as a manual click
        return;
      }
    }
    session.rafId = requestAnimationFrame(() => runVadFrame(session));
  }

  function stopVoiceSession(session, discard) {
    session.stopping = true;
    if (session.rafId) cancelAnimationFrame(session.rafId);
    if (discard) {
      session.cancelled = true; // see processRecording's post-transcribe check
      try { session.recorder?.state === "recording" && session.recorder.stop(); } catch {}
      try { session.stream.getTracks().forEach((t) => t.stop()); } catch {}
      try { session.audioCtx.close(); } catch {}
      if (voiceSession === session) voiceSession = null;
      setMicState("idle");
      updateStopBtnVisibility();
      resumeSpeechIfPaused();
      return;
    }
    if (session.recorder.state === "recording") session.recorder.stop();
    else processRecording(session, new Blob([]), "audio/webm");
  }

  async function toggleVoiceRecording() {
    if (voiceSession) {
      stopVoiceSession(voiceSession, false);
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      addBanner("Microphone is not supported in this browser.");
      return;
    }

    let stream;
    try {
      // Browsers enable auto gain control / noise suppression by default,
      // which actively normalizes quiet audio toward a target level -- that
      // fights a simple RMS-threshold VAD by keeping background noise
      // artificially close to speech level during pauses, so real silence
      // never reads as clearly quieter. Disabled so the VAD sees closer to
      // the raw signal DictateWin's own WASAPI-capture-based version assumes.
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { autoGainControl: false, noiseSuppression: false, echoCancellation: false },
      });
    } catch {
      addBanner("Microphone access denied.");
      return;
    }

    let chosenMime = null;
    for (const t of VOICE_PREFERRED_MIME_TYPES) {
      try { if (window.MediaRecorder && MediaRecorder.isTypeSupported(t)) { chosenMime = t; break; } } catch {}
    }

    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    const audioCtx = new AudioCtx();
    const source = audioCtx.createMediaStreamSource(stream);
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 2048;
    source.connect(analyser);

    const session = {
      stream, chosenMime, audioCtx, analyser,
      vadData: new Float32Array(analyser.fftSize),
      noiseFloor: VAD_MIN_THRESHOLD,
      speechDetected: false, silenceStartAt: null,
      stopping: false, rafId: null,
      recorder: null,
      // Set by stopVoiceSession(session, true) -- distinct from voiceSession
      // being nulled out, since that can happen (a newer session replacing
      // this one) without this one actually being cancelled. Checked after
      // transcribe() resolves so a cancel clicked mid-transcription still
      // discards the result instead of inserting/sending it once STT
      // finishes in the background.
      cancelled: false,
    };
    session.recorder = createVoiceRecorder(session);
    voiceSession = session;
    // If Caroline is mid-reply out loud, pause it rather than talk over (or
    // get picked up by) the user starting to dictate -- resumes once this
    // recording ends (see processRecording/stopVoiceSession's discard path).
    if (activeSpeech?.audio && !activeSpeech.audio.paused) {
      try { activeSpeech.audio.pause(); } catch {}
    }
    session.recorder.start();
    setMicState("recording");
    updateStopBtnVisibility();
    session.rafId = requestAnimationFrame(() => runVadFrame(session));
  }

  function resumeSpeechIfPaused() {
    if (activeSpeech?.audio && activeSpeech.audio.paused && !activeSpeech.aborted) {
      activeSpeech.audio.play().catch(() => {});
    }
  }

  micBtn.addEventListener("click", toggleVoiceRecording);
  // Invoked from the WPF shell's Ctrl+Shift+C global hotkey (see
  // MainWindow.ToggleVoiceRecordingFromHotkey) -- works even while this
  // window is hidden to tray, since WebView2/this page keep running.
  window.carolineToggleVoiceRecording = toggleVoiceRecording;

  // Invoked from MainWindow's OnOpenLogin when the user clicks "I have my own
  // Claude account" on the noAiAtAll login window -- same ExecuteScriptAsync
  // mechanism as the hotkey above, just triggered from that window's callback
  // instead of a global hotkey.
  window.carolineOpenSettings = openSettings;

  // The WPF shell posts this once its floating viewer/editor window closes
  // (see DocumentViewerWindow.xaml.cs) -- forward it to the backend so the
  // open_in_viewer tool call it's blocked on can finally resolve.
  if (window.chrome?.webview) {
    window.chrome.webview.addEventListener("message", (e) => {
      const data = e.data;
      if (data && data.type === "host_download_result") {
        // the native host's answer to a host_download click (the Ferret editor: a project file or the built game)
        if (data.ok) setStatusBarText(`Downloaded ${data.name || "the file"}.`, 4000);
        else addBanner(`Could not download ${data.name || "the file"}: ${data.error || "unknown error"}`);
      } else if (data && data.type === "editor_result") {
        sendControl("editor_result", { requestId: data.requestId, outcome: data.outcome, path: data.path, message: data.message });
      } else if (data && data.type === "login_result") {
        // The credentials never touch the model -- this goes straight to the
        // backend's own control channel, same shape as editor_result above.
        sendControl("login_submit", { requestId: data.requestId, cancelled: data.cancelled, email: data.email, password: data.password, isRegister: data.isRegister });
      } else if (data && data.type === "payment_result") {
        // No explicit success/fail signal needed here -- Revolut's webhook
        // confirms completion server-side; closing this window just means
        // "done browsing the checkout", so refresh the displayed balance.
        sendControl("sw_status");
        // edition:cut claude-openai answer source (tab header)
        sendControl("chat_mode_get");
        // edition:end
      } else if (data && data.type === "visual_model_download_progress") {
        // Native-only status text, same treatment as update_status just
        // below -- no need to round-trip every percent tick to the backend,
        // only the terminal outcome (visual_model_download_done) matters
        // there.
        const pct = typeof data.percent === "number" ? ` ${data.percent}%` : "";
        setStatusBarText(`Downloading ${data.modelName}...${pct}`);
      } else if (data && data.type === "visual_model_download_done") {
        // Terminal outcome of a visual_model_download_start this page
        // relayed earlier -- forwarded to the backend so it can clear the
        // pending marker and tell the user proactively (see main.py's
        // visual_model_download_done control op).
        sendControl("visual_model_download_done", { modelName: data.modelName, ok: data.ok, error: data.error });
        setStatusBarText(data.ok ? `${data.modelName} finished downloading.` : `${data.modelName} download failed.`, 5000);
      } else if (data && data.type === "update_status") {
        // The WPF shell's own self-updater downloading a new build -- purely
        // native, has nothing to do with any backend/query() turn. Per
        // explicit instruction (2026-09-06): this used to be completely
        // invisible for the whole multi-minute download; now shown here plus
        // a one-time tray popup (see MainWindow.BroadcastUpdateStatus).
        // Status-bar text only (2026-09-11) -- doesn't touch the lamp, which
        // is now purely the backend's own ready/working/recovering/error
        // state (see applyCarolineStatus); this is a distinct, native-only
        // notice layered on top.
        setStatusBarText(data.text);
      } else if (data && data.type === "visual_speech_done") {
        // VisualModeWindow finished playing (or failed to render/play); it stays up
        // for its 1s post-roll, where the next clip can take it over -- advance
        // playOneSpeech's queue the same way
        // playAudioBase64 does on the <audio> element's "ended" event.
        const pending = pendingVisualDone.get(data.requestId);
        if (pending) {
          pendingVisualDone.delete(data.requestId);
          clog(`visual_speech_done requestId=${data.requestId} played=${data.played}`);
          if (data.played === false) {
            // Visual playback didn't happen (model not warmed yet, or render/
            // playback failed natively) -- fall back to plain audio instead of
            // leaving this reply silent. Confirmed live (2026-09-03): right
            // after a restart the model can still be warming up when the
            // first voice reply comes in. The native side (VisualModeManager.cs)
            // logs the specific reason for this fallback itself, right before
            // posting visual_speech_done -- see caroline.log around this
            // same requestId for "signaling fallback" / the exact cause.
            playAudioBase64(pending.base64, pending.entry, pending.onDone);
          } else {
            // Stop pressed on the talking-head window itself: like the chat's own voice
            // Stop, nothing still queued is read. A reply is read in pieces, one clip
            // each, and the window only ended its clip -- the next piece just went on.
            if (data.stopped) clearSpeechQueue();
            if (activeSpeech === pending.entry) activeSpeech = null;
            pending.entry.btn?.classList.remove("speaking");
            pending.onDone?.();
          }
        }
      }
    });
  }

  function autoGrow() {
    inputEl.style.height = "auto";
    inputEl.style.height = Math.min(inputEl.scrollHeight, 120) + "px";
  }

  sendBtn.addEventListener("click", () => send());
  // Voice input takes priority when both happen to be live at once (a turn
  // running while the user also starts dictating a follow-up) -- clicking
  // Stop then cancels the mic first; a second click after that would stop
  // the still-running turn, same as before this existed.
  // Stop pressed on the phone: the backend has stopped the turn itself; the window does its own part of a Stop.
  function onCompanionStop() {
    try { if (voiceSession) stopVoiceSession(voiceSession, true); } catch (e) { console.error("stop: " + e); }
    try { if (turnQueue.length) stopCurrentTurn(false); } catch (e) { console.error("stop: " + e); }
    for (const quiet of [stopActiveSpeech, clearSpeechQueue, dismissVisualWindow]) { try { quiet(); } catch (e) { console.error("stop: " + e); } }
  }

  stopBtn.addEventListener("click", () => {
    if (voiceSession) {
      stopVoiceSession(voiceSession, true);
      return;
    }
    // Stop means the voice too (2026-10-11): what is being said and what is queued behind
    // it belong to the turn being stopped, and the talking-head window goes with them.
    // The turn is stopped FIRST and the voice cleanups cannot get in its way (2026-12-03, the
    // owner: the Stop button must work always): a throw in any of them used to skip the
    // "interrupt" and the turn ran on, spending the person's money.
    // With no turn running the click was for the voice alone; "interrupt" then has
    // nothing to stop, and stopCurrentTurn would still rearrange the turn queue.
    try { if (carolineStatus === "working" || carolineStatus === "recovering") stopCurrentTurn(); } catch (e) { console.error("stop: " + e); }
    for (const quiet of [stopActiveSpeech, clearSpeechQueue, dismissVisualWindow]) { try { quiet(); } catch (e) { console.error("stop: " + e); } }
  });
  inputEl.addEventListener("input", autoGrow);
  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });

  // Fires when the WPF shell actually closes the window (not on hide-to-tray,
  // which never unloads this page) -- the one natural point to ask the
  // backend for a best-effort final memory sync before it gets killed.
  window.addEventListener("pagehide", () => sendControl("shutdown_sync"));

  replayTranscript();
  connect();
})();
