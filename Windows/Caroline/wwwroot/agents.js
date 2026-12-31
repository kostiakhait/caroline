// Akinakes Agents (PLAN-AKINAKES-AGENTS section 5): the cards of Caroline's agents and one card opened. An opened card has
// the name and a menu in its head (mode, rename, suspend/start, delete: the same menu as on the card itself) and two text
// fields: the description (editable, it holds all the conditions of the agent's work) and the journal (a dialogue, live).
// The owner's controls only: there is no way to instruct an agent here, that goes through Caroline.
(() => {
  "use strict";
  const params = new URLSearchParams(location.search);
  const port = params.get("port") || location.port || "48765";
  const api = `http://127.0.0.1:${port}/api/control`;

  const RU = {
    title: "Akinakes Agents", create: "Создать агента", stopAll: "Остановить всё", resumeAll: "Запустить всё снова",
    stoppedNote: "Всё остановлено", empty: "Агентов пока нет. Их заводит Кэролайн по вашей просьбе, или создайте агента здесь.",
    name: "Имя", description: "Описание", mode: "Модель", save: "Сохранить", suspend: "Приостановить", resume: "Запустить",
    delete: "Удалить", rename: "Переименовать", cancel: "Отмена", journal: "Журнал", newAgent: "Новый агент", saved: "Сохранено",
    working: "работает", waiting: "ждёт", suspended: "приостановлен", interrupted: "прерван, продолжит при запуске", never: "ещё не работал", last: "последний раз",
    ok: "Готово", menu: "Меню", nothing: "Пока пусто.", minModel: "Модель не ниже", maxModel: "Модель не выше", anyModel: "любая",
    confirmDelete: (n) => `Удалить агента «${n}» со всей его памятью, календарём, папкой и журналом?`,
    renameText: "Новое имя агента", unreachable: "Не удаётся связаться с Кэролайн. Она запущена?",
  };
  const EN = {
    newAgent: "New agent", saved: "Saved", working: "working", waiting: "waiting", suspended: "suspended", interrupted: "interrupted, goes on at start", never: "not run yet",
    last: "last run", ok: "OK", nothing: "Nothing yet.",
    confirmDelete: (n) => `Delete the agent "${n}" with all its memory, calendar, folder and journal?`,
    renameText: "New name of the agent", unreachable: "Cannot reach Caroline. Is she running?",
    suspend: "Suspend", resume: "Start", delete: "Delete", rename: "Rename", mode: "Model", menu: "Menu",
    minModel: "Model not below", maxModel: "Model not above", anyModel: "any",
  };
  // The page speaks the browser's language, Russian or English; ?lang=ru|en overrides it.
  const ru = (params.get("lang") || navigator.language || "").toLowerCase().startsWith("ru");
  const T = (k) => (ru ? RU[k] : (EN[k] ?? k));
  if (ru) {
    document.documentElement.lang = "ru";
    document.querySelectorAll("[data-t]").forEach((el) => { if (typeof RU[el.dataset.t] === "string") el.textContent = RU[el.dataset.t]; });
  }

  const MODES = [["claude", "Claude"], ["sw", "SW"], ["openai", "OpenAI"]];
  // The lowest rung of the model ladder the agent's turns run on (plan 1e); "" lets the ladder start anywhere.
  const MIN_MODELS = [["", null], ["haiku", "Haiku"], ["sonnet", "Sonnet"], ["opus", "Opus"]];
  const modelLabel = (row) => row.mode + (row.minModel ? ` ≥ ${row.minModel}` : "") + (row.maxModel ? ` ≤ ${row.maxModel}` : "");
  const $ = (id) => document.getElementById(id);
  const cards = $("cards"), overlay = $("overlay"), panel = $("panel"), menu = $("menu");
  let openId = null, rowsCache = [], lastDetailKey = "", descDirty = false, openAgent = null;

  async function call(op, args = {}) {
    let res;
    try {
      res = await fetch(api, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ op, ...args }) });
    } catch (e) {
      showError(T("unreachable"));
      throw e;
    }
    const data = await res.json();
    if (!data.ok) {
      showError(data.stderr || data.error || `${op} failed`);
      throw new Error(data.stderr || op);
    }
    showError("");
    return data.stdout ? JSON.parse(data.stdout) : null;
  }

  function showError(text) {
    $("error").textContent = text;
    $("error").hidden = !text;
  }

  function when(iso) {
    if (!iso) return T("never");
    const d = new Date(iso);
    return `${T("last")} ${d.toLocaleString(ru ? "ru-RU" : undefined, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}`;
  }

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  // Every agent keeps its own frame colour: picked from its id, so it stays the same between visits and on every device.
  const COLOURS = ["#DC9518", "#4FA3E0", "#6FBF73", "#C46FD6", "#E0604F", "#3FC1B0", "#E0C84F", "#8C8FF0", "#E07FA8", "#9BC45A"];
  function colourOf(id) {
    let h = 0;
    for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    return COLOURS[h % COLOURS.length];
  }

  // The purpose shown on the card is the beginning of the description (the backend wants a purpose; the owner has one text).
  const purposeOf = (description) => description.trim().replace(/\s+/g, " ").slice(0, 240);

  // ------------------------------------------------------------------ the menu: the same on a card and in the opened card

  function closeMenu() { menu.hidden = true; }

  function openMenu(anchor, id) {
    const row = rowsCache.find((r) => r.id === id);
    if (!row) return;
    menu.textContent = "";
    menu.append(el("div", "menu-title", T("mode")));
    for (const [value, label] of MODES) {
      const item = el("button", `menu-item${row.mode === value ? " on" : ""}`, `${row.mode === value ? "✓ " : ""}${label}`);
      item.addEventListener("click", async () => { closeMenu(); await act(() => call("akinakes_update", { id, mode: value }), id); });
      menu.append(item);
    }
    menu.append(el("div", "menu-sep"));
    menu.append(el("div", "menu-title", T("minModel")));
    for (const [value, label] of MIN_MODELS) {
      const on = (row.minModel || "") === value;
      const item = el("button", `menu-item${on ? " on" : ""}`, `${on ? "✓ " : ""}${label || T("anyModel")}`);
      item.addEventListener("click", async () => { closeMenu(); await act(() => call("akinakes_update", { id, minModel: value }), id); });
      menu.append(item);
    }
    // The highest rung (2026-12-30): Caroline sets both by how hard the work is; here the owner sees and may change them.
    menu.append(el("div", "menu-sep"));
    menu.append(el("div", "menu-title", T("maxModel")));
    for (const [value, label] of MIN_MODELS) {
      const on = (row.maxModel || "") === value;
      const item = el("button", `menu-item${on ? " on" : ""}`, `${on ? "✓ " : ""}${label || T("anyModel")}`);
      item.addEventListener("click", async () => { closeMenu(); await act(() => call("akinakes_update", { id, maxModel: value }), id); });
      menu.append(item);
    }
    menu.append(el("div", "menu-sep"));
    const rename = el("button", "menu-item", T("rename"));
    rename.addEventListener("click", () => { closeMenu(); askRename(id, row.name); });
    menu.append(rename);
    const suspended = row.state === "suspended";
    const toggle = el("button", "menu-item", suspended ? T("resume") : T("suspend"));
    toggle.addEventListener("click", async () => { closeMenu(); await act(() => call(suspended ? "akinakes_resume" : "akinakes_suspend", { id }), id); });
    menu.append(toggle);
    menu.append(el("div", "menu-sep"));
    const del = el("button", "menu-item danger", T("delete"));
    del.addEventListener("click", () => { closeMenu(); askDelete(id, row.name); });
    menu.append(del);
    menu.hidden = false;
    const r = anchor.getBoundingClientRect();
    menu.style.top = `${Math.min(r.bottom + 4, window.innerHeight - menu.offsetHeight - 8)}px`;
    menu.style.left = `${Math.max(8, Math.min(r.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - 8))}px`;
  }

  async function act(fn, id) {
    try {
      await fn();
      await refresh();
      if (openId === id) await showDetail();
    } catch (_e) { /* shown */ }
  }

  function ask(text, yesLabel, inputValue, onYes) {
    $("confirmText").textContent = text;
    $("confirmYes").textContent = yesLabel;
    $("confirmYes").className = inputValue == null ? "danger" : "";
    const input = $("confirmInput");
    input.hidden = inputValue == null;
    input.value = inputValue ?? "";
    $("confirm").hidden = false;
    if (inputValue != null) { input.focus(); input.select(); }
    $("confirmYes").onclick = async () => { $("confirm").hidden = true; await onYes(input.value.trim()); };
  }

  function askRename(id, name) {
    ask(T("renameText"), T("ok"), name, async (value) => { if (value) await act(() => call("akinakes_update", { id, name: value }), id); });
  }

  function askDelete(id, name) {
    ask(T("confirmDelete")(name), T("delete"), null, async () => {
      try {
        await call("akinakes_delete", { id });
        if (openId === id) closeCard();
        await refresh();
      } catch (_e) { /* shown */ }
    });
  }

  // ------------------------------------------------------------------ the cards

  function renderCards(data) {
    rowsCache = data.rows || [];
    $("stoppedNote").hidden = !data.stopped;
    $("stopAllBtn").hidden = !!data.stopped;
    $("resumeAllBtn").hidden = !data.stopped;
    $("empty").hidden = rowsCache.length > 0;
    cards.textContent = "";
    for (const row of rowsCache) {
      const card = el("div", `card ${row.state}`);
      card.dataset.id = row.id;
      card.style.setProperty("--agent", colourOf(row.id));
      const head = el("div", "card-head");
      const burger = el("button", "icon menu-btn", "☰");
      burger.title = T("menu");
      burger.addEventListener("click", (e) => { e.stopPropagation(); openMenu(burger, row.id); });
      head.append(el("span", `lamp ${row.state}`), el("span", "card-name", row.name), el("span", "badge", modelLabel(row)), burger);
      const meta = el("div", "card-meta");
      meta.append(el("span", "", T(row.state)), el("span", "", when(row.lastRoundEnd)),
        el("span", "", `${Math.round(row.spend.pia)} PIA`));
      card.append(head, el("div", "card-purpose", row.purpose), meta);
      card.addEventListener("click", () => openCard(row.id));
      cards.append(card);
    }
  }

  async function refresh() {
    try {
      renderCards(await call("akinakes_list"));
    } catch (_e) { /* shown */ }
  }

  // ------------------------------------------------------------------ one card opened

  async function openCard(id) {
    openId = id;
    lastDetailKey = "";
    descDirty = false;
    $("formNote").textContent = "";
    $("saveBtn").hidden = true;
    history.replaceState(null, "", `#${encodeURIComponent(id)}`);
    overlay.hidden = false;
    const d = await call("akinakes_detail", { id }).catch(() => null);
    if (!d) { closeCard(); return; }
    $("desc").value = d.agent.description || d.agent.purpose || "";
    renderDetail(d);
  }

  async function showDetail() {
    renderDetail(await call("akinakes_detail", { id: openId }));
  }

  function closeCard() {
    overlay.hidden = true;
    openId = null;
    closeMenu();
    history.replaceState(null, "", location.pathname + location.search);
  }

  function renderDetail(d) {
    const a = d.agent;
    openAgent = a;
    const row = rowsCache.find((r) => r.id === a.id);
    const state = row ? row.state : (a.state === "suspended" ? "suspended" : "waiting");
    $("pTitle").textContent = a.name;
    $("pLamp").className = `lamp ${state}`;
    panel.style.setProperty("--agent", colourOf(a.id));
    $("pMeta").textContent = [T(state), modelLabel(a), row ? when(row.lastRoundEnd) : "", row ? `${Math.round(row.spend.pia)} PIA` : ""].filter(Boolean).join(" · ");
    const key = `${d.monologue.length}:${(d.monologue.at(-1) || {}).at}:${d.bus.length}:${(d.bus.at(-1) || {}).at}`;
    if (key === lastDetailKey) return;
    lastDetailKey = key;
    renderJournal(d);
  }

  // The journal is a dialogue exactly like Caroline's own tab: the agent's words on the left, whatever reaches it over the bus
  // in place of the user's text on the right in the amber bubbles. Nothing else (as in the tab, no tool lines, no rounds).
  function renderJournal(d) {
    const a = d.agent;
    const events = [];
    for (const m of d.monologue) if (m.kind !== "round" && m.kind !== "tool") events.push({ at: m.at || "", kind: m.kind, text: m.text });
    for (const m of d.bus) {
      const mine = m.from === `agent:${a.id}`;
      events.push({ at: m.at || "", kind: mine ? "out" : "in", text: m.text });
    }
    events.sort((x, y) => (x.at < y.at ? -1 : x.at > y.at ? 1 : 0));
    const box = $("journal");
    const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
    box.textContent = "";
    if (!events.length) box.append(el("div", "dialog-empty", T("nothing")));
    for (const ev of events) {
      const time = (ev.at || "").slice(11, 19);
      const bubble = el("div", `bubble ${ev.kind === "in" ? "user" : "assistant"}`);
      bubble.append(document.createTextNode(ev.text || ""), el("div", "bubble-time", time));
      box.append(bubble);
    }
    if (atEnd) box.scrollTop = box.scrollHeight;
  }

  // The description: edited here, saved with the button. The card's short purpose follows it.
  $("desc").addEventListener("input", () => {
    descDirty = true;
    $("saveBtn").hidden = false;
    $("formNote").textContent = "";
  });
  $("saveBtn").addEventListener("click", async () => {
    const text = $("desc").value.trim();
    if (!text || !openId) return;
    try {
      await call("akinakes_update", { id: openId, description: text, purpose: purposeOf(text) });
      descDirty = false;
      $("saveBtn").hidden = true;
      $("formNote").textContent = T("saved");
      refresh();
    } catch (_e) { /* shown */ }
  });

  $("pMenuBtn").addEventListener("click", (e) => { e.stopPropagation(); if (openId) openMenu($("pMenuBtn"), openId); });

  // ------------------------------------------------------------------ creating

  const createForm = $("createForm");
  $("createBtn").addEventListener("click", () => { createForm.reset(); $("createOverlay").hidden = false; createForm.elements.name.focus(); });
  $("createCancel").addEventListener("click", () => { $("createOverlay").hidden = true; });
  createForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const description = createForm.elements.description.value.trim();
    try {
      const rec = await call("akinakes_create", {
        name: createForm.elements.name.value.trim(), purpose: purposeOf(description), description,
        mode: createForm.elements.mode.value, minModel: createForm.elements.minModel.value, maxModel: createForm.elements.maxModel.value,
      });
      $("createOverlay").hidden = true;
      await refresh();
      openCard(rec.id);
    } catch (_e) { /* shown */ }
  });

  $("confirmNo").addEventListener("click", () => { $("confirm").hidden = true; });
  $("confirmInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("confirmYes").click(); });
  $("closeBtn").addEventListener("click", closeCard);
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closeCard(); });
  document.addEventListener("click", (e) => { if (!menu.hidden && !menu.contains(e.target)) closeMenu(); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!menu.hidden) closeMenu();
    else if (!$("confirm").hidden) $("confirm").hidden = true;
    else if (!$("createOverlay").hidden) $("createOverlay").hidden = true;
    else if (!overlay.hidden) closeCard();
  });
  $("stopAllBtn").addEventListener("click", async () => { await call("akinakes_stop_all"); refresh(); });
  $("resumeAllBtn").addEventListener("click", async () => { await call("akinakes_resume_all"); refresh(); });

  // Live: the cards every 5 s, the opened card's journal every 2 s.
  setInterval(refresh, 5000);
  setInterval(async () => {
    if (!openId || overlay.hidden) return;
    try { await showDetail(); } catch (_e) { /* shown */ }
  }, 2000);

  refresh().then(() => {
    const hash = decodeURIComponent(location.hash.slice(1));
    if (hash) openCard(hash);
  });
})();
