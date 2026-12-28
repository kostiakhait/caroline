// Akinakes Agents (PLAN-AKINAKES-AGENTS section 5): the cards of Caroline's agents, one card opened with its settings, its
// monologue and its bus correspondence, live. The owner's controls only: create, change, suspend, start, delete, stop
// everything. There is no way to instruct an agent here: that goes through Caroline.
(() => {
  "use strict";
  const params = new URLSearchParams(location.search);
  const port = params.get("port") || location.port || "48765";
  const api = `http://127.0.0.1:${port}/api/control`;

  const RU = {
    title: "Akinakes Agents", create: "Создать агента", stopAll: "Остановить всё", resumeAll: "Запустить всё снова",
    stoppedNote: "Всё остановлено", empty: "Агентов пока нет. Их заводит Кэролайн по вашей просьбе, или создайте агента здесь.",
    name: "Имя", purpose: "Назначение", description: "Описание", conditions: "Условия работы", mode: "Модель",
    interval: "Проверка в простое, минут", tab: "Вкладка-хозяйка", domains: "Области на шине (через запятую)",
    save: "Сохранить", suspend: "Приостановить", resume: "Запустить", delete: "Удалить", cancel: "Отмена",
    monologue: "Монолог", bus: "Шина", journal: "Журнал", newAgent: "Новый агент", saved: "Сохранено",
    working: "работает", waiting: "ждёт", suspended: "приостановлен", never: "ещё не работал", last: "последний раз",
    rounds: "раундов", confirmDelete: (n) => `Удалить агента «${n}» со всей его памятью, календарём, папкой и журналом?`,
    nothing: "Пока пусто.", unreachable: "Не удаётся связаться с Кэролайн. Она запущена?",
  };
  const EN = {
    newAgent: "New agent", saved: "Saved", working: "working", waiting: "waiting", suspended: "suspended", never: "not run yet",
    last: "last run", rounds: "rounds", confirmDelete: (n) => `Delete the agent "${n}" with all its memory, calendar, folder and journal?`,
    nothing: "Nothing yet.", unreachable: "Cannot reach Caroline. Is she running?",
  };
  const ru = (navigator.language || "").toLowerCase().startsWith("ru");
  const T = (k) => (ru ? RU[k] : EN[k]);
  if (ru) {
    document.documentElement.lang = "ru";
    document.querySelectorAll("[data-t]").forEach((el) => { if (RU[el.dataset.t] && typeof RU[el.dataset.t] === "string") el.textContent = RU[el.dataset.t]; });
  }

  const $ = (id) => document.getElementById(id);
  const cards = $("cards"), overlay = $("overlay"), form = $("form"), panel = $("panel");
  let openId = null, rowsCache = [], lastDetailKey = "";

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
      const head = el("div", "card-head");
      head.append(el("span", `lamp ${row.state}`), el("span", "card-name", row.name), el("span", "badge", row.mode));
      const meta = el("div", "card-meta");
      meta.append(el("span", "", T(row.state)), el("span", "", when(row.lastRoundEnd)),
        el("span", "", `${row.spend.rounds} ${T("rounds")} · ${Math.round(row.spend.pia)} PIA ($${row.spend.usd.toFixed(2)})`));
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

  async function fillTabs(selected) {
    const select = form.elements.tabId;
    let tabs = ["1"];
    try { tabs = (await call("akinakes_tabs")) || tabs; } catch (_e) { /* the first tab */ }
    if (selected && !tabs.includes(selected)) tabs.push(selected);
    select.textContent = "";
    for (const t of tabs) select.append(new Option(t, t));
    select.value = selected || tabs[0];
  }

  function fillForm(a) {
    form.elements.name.value = a.name || "";
    form.elements.purpose.value = a.purpose || "";
    form.elements.description.value = a.description || "";
    form.elements.conditions.value = a.conditions || "";
    form.elements.mode.value = a.mode || "claude";
    form.elements.idleMin.value = Math.max(1, Math.round((a.idleS || 600) / 60));
    form.elements.domains.value = (a.domains || []).join(", ");
  }

  function formFields() {
    return {
      name: form.elements.name.value.trim(), purpose: form.elements.purpose.value.trim(),
      description: form.elements.description.value.trim(), conditions: form.elements.conditions.value.trim(),
      mode: form.elements.mode.value, idleS: Math.max(1, parseInt(form.elements.idleMin.value || "10", 10)) * 60,
      domains: form.elements.domains.value, tabId: form.elements.tabId.value,
    };
  }

  async function openCard(id) {
    openId = id;
    lastDetailKey = "";
    panel.classList.remove("creating");
    $("formNote").textContent = "";
    history.replaceState(null, "", `#${encodeURIComponent(id)}`);
    overlay.hidden = false;
    const d = await call("akinakes_detail", { id }).catch(() => null);
    if (!d) { closeCard(); return; }
    fillForm(d.agent);
    await fillTabs(d.agent.tabId);
    renderDetail(d);
  }

  function openCreate() {
    openId = null;
    panel.classList.add("creating");
    $("pTitle").textContent = T("newAgent") || "New agent";
    $("pLamp").className = "lamp";
    $("formNote").textContent = "";
    fillForm({});
    fillTabs("1");
    overlay.hidden = false;
    form.elements.name.focus();
  }

  function closeCard() {
    overlay.hidden = true;
    openId = null;
    history.replaceState(null, "", location.pathname + location.search);
  }

  function renderDetail(d) {
    const a = d.agent;
    const row = rowsCache.find((r) => r.id === a.id);
    const state = row ? row.state : (a.state === "suspended" ? "suspended" : "waiting");
    $("pTitle").textContent = a.name;
    $("pLamp").className = `lamp ${state}`;
    $("suspendBtn").hidden = a.state === "suspended";
    $("resumeBtn").hidden = a.state !== "suspended";
    const key = `${d.monologue.length}:${(d.monologue.at(-1) || {}).at}:${d.bus.length}:${d.journal.length}`;
    if (key === lastDetailKey) return;
    lastDetailKey = key;
    feed($("monologue"), d.monologue.map((m) => {
      const item = el("div", `item ${m.kind}`);
      item.append(el("time", "", (m.at || "").slice(11, 19)), document.createTextNode(m.kind === "tool" ? `→ ${m.text}` : m.text));
      return item;
    }));
    feed($("bus"), d.bus.map((m) => {
      const item = el("div", "item");
      const mine = m.from === `agent:${a.id}`;
      item.append(el("time", "", (m.at || "").slice(11, 19)), el("span", "who", mine ? `→ ${m.to || m.domain}` : `← ${m.from}`), document.createTextNode(m.text));
      return item;
    }));
    $("journal").textContent = d.journal;
  }

  function feed(box, items) {
    const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
    box.textContent = "";
    if (!items.length) box.append(el("div", "item", T("nothing")));
    for (const it of items) box.append(it);
    if (atEnd) box.scrollTop = box.scrollHeight;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fields = formFields();
    try {
      if (openId) {
        await call("akinakes_update", { id: openId, ...fields });
        $("formNote").textContent = T("saved") || "Saved";
      } else {
        const rec = await call("akinakes_create", fields);
        await refresh();
        openCard(rec.id);
        return;
      }
      refresh();
    } catch (_e) { /* shown */ }
  });

  $("suspendBtn").addEventListener("click", async () => { await call("akinakes_suspend", { id: openId }); await refresh(); openCard(openId); });
  $("resumeBtn").addEventListener("click", async () => { await call("akinakes_resume", { id: openId }); await refresh(); openCard(openId); });
  $("deleteBtn").addEventListener("click", () => {
    const id = openId;
    $("confirmText").textContent = T("confirmDelete")(form.elements.name.value);
    $("confirm").hidden = false;
    $("confirmYes").onclick = async () => {
      $("confirm").hidden = true;
      await call("akinakes_delete", { id });
      closeCard();
      refresh();
    };
  });
  $("confirmNo").addEventListener("click", () => { $("confirm").hidden = true; });
  $("closeBtn").addEventListener("click", closeCard);
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closeCard(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !overlay.hidden) closeCard(); });
  $("createBtn").addEventListener("click", openCreate);
  $("stopAllBtn").addEventListener("click", async () => { await call("akinakes_stop_all"); refresh(); });
  $("resumeAllBtn").addEventListener("click", async () => { await call("akinakes_resume_all"); refresh(); });

  // Live: the cards every 5 s, the opened card every 2 s.
  setInterval(refresh, 5000);
  setInterval(async () => {
    if (!openId || overlay.hidden) return;
    try { renderDetail(await call("akinakes_detail", { id: openId })); } catch (_e) { /* shown */ }
  }, 2000);

  refresh().then(() => {
    const hash = decodeURIComponent(location.hash.slice(1));
    if (hash) openCard(hash);
  });
})();
