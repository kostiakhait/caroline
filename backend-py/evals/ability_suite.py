"""Caroline's abilities in each of her three modes (claude, openai = Codex, sw), with the time and the cost of every answer.

    <Caroline's python> evals/ability_suite.py --account <test account e-mail> [--modes claude,openai,sw] [--cases all|a,b]
                                               [--budget 2.0] [--keep-browser] [--repeat-setup]
    The test account's password comes in the environment: CAROLINE_EVAL_PASSWORD.

Where it runs: a TEST browser (RoCat's own chrome.exe with its own profile, D:\\temp\\caroline-eval\\profile) signed in to a TEST
account, so it has its own rocatd, its own Caroline, her own workspace, mail settings and wallet. Nothing of the owner's RoCat or
account is touched. The Claude and Codex engines use the logins of this Windows user (there is no other subscription to use).

How a test runs: the suite is a window of the test Caroline: it opens a tab of its own over her WebSocket (one fresh tab per test, so
no test sees another's dialogue), puts the tab in the mode, sends one message in a user's words and reads the turn: the reply, the
tools called, the end. A test that waits for an effect (a letter, a file of an agent) waits for the effect.

What is measured for every test:
  passed / reason  by a fixed check (a number in the reply, a program's output, a test of the repository, a letter in a mailbox, a
                   web tool call): no model judges, so checking costs nothing;
  seconds          from the message to the end of the turn (or to the effect, for the waiting tests);
  usd              the REAL money of the answer, what we pay outside:
                     openrouter_usd  the models on OpenRouter (the sw cascade and the helper microagents): the cost_usd of every
                                     "model_billing_charged" line the test Caroline writes to her supervisor.log, as OpenRouter
                                     reported it, without our markup;
                     memory_usd      the paid server memory: what the wallet lost beyond those model charges, divided by the
                                     memory markup (MEMORY_BILLING_MULTIPLIER 2.0 on the server);
                   the piastres themselves are our own money and are not counted.
  subscription     Claude and Codex run on subscriptions: claude_equiv_usd is the API price the Claude engine reports for its turns
                   and the agents' Claude rounds (what the subscription's limit is spent on), tokens are Codex's; neither is in usd.
Cheap by design: one short turn per test, small fixtures, a --budget on the real money that stops the run, filters of modes
and cases.

Fixtures (made once, kept in D:\\temp\\caroline-eval\\state.json without secrets; the mailbox passwords go to Notes by the owner if
wanted -- they are test mailboxes): two documents, a small git repository with a bug and its test, two navlink.net test mailboxes
with three letters, one fact in the test account's memory.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
import psutil
import websockets

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from app.sw_service_keys_local import CAROLINE_SW_KEY, EMAIL_SERVICE_KEY, V2_LOGIN_SERVICE_KEY  # noqa: E402  (never printed)

API = "https://www.squirrelwisdom.com/"
ROOT = Path(os.environ.get("CAROLINE_EVAL_DIR", r"D:\temp\caroline-eval"))
PROFILE = ROOT / "profile"
WORKSPACE = PROFILE / "rocatd" / "caroline" / "workspace"
CAROLINE_LOG = PROFILE / "rocatd" / "caroline" / "logs" / "supervisor.log"
SW_MARKUP = 1.6          # model_billing.MODEL_BILLING_MULTIPLIER: what a model call is charged above its OpenRouter cost
MEMORY_MARKUP = 2.0      # the server's MEMORY_BILLING_MULTIPLIER for memory requests
STATE = ROOT / "state.json"
CHROME = Path(os.environ["LOCALAPPDATA"]) / "RoCat" / "App" / "chrome.exe"
MODES = ("claude", "openai", "sw")
TURN_TIMEOUT_S = 600
EFFECT_TIMEOUT_S = 900
PIA_PER_USD = 1000.0


def log(*a: Any) -> None:
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------------------------------------------- the server (test account)

class Server:
    """The test account on squirrelwisdom.com: its session, its wallet, its memory, the mail commands."""

    def __init__(self, email: str, password: str) -> None:
        self.email, self.password, self.session = email, password, ""
        self.http = httpx.Client(timeout=60)

    def post(self, body: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(3):
            try:
                return self.http.post(API, json={".msgid": uuid.uuid4().hex, **body}).json()
            except (httpx.HTTPError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(5 * (attempt + 1))
        return {}

    def login(self) -> None:
        data = self.post({"command": "user:verify", "key": V2_LOGIN_SERVICE_KEY, "path": "/users", "user": self.email, "password": self.password})
        if data.get(".status") != "ok" or not data.get("session"):
            raise SystemExit(f"the test account did not sign in: {data.get('.reason')}")
        self.session = data["session"]

    def call(self, body: dict[str, Any]) -> dict[str, Any]:
        data = self.post({**body, "session": self.session})
        if data.get(".status") != "ok" and "session" in str(data.get(".reason", "")).lower():
            self.login()
            data = self.post({**body, "session": self.session})
        return data

    def balance_pia(self) -> float | None:
        data = self.call({"command": "wallet:getBalance", "key": V2_LOGIN_SERVICE_KEY})
        if data.get(".status") != "ok":
            return None
        return float((data.get("balances") or {}).get("PIA") or 0)

    def remember(self, text: str) -> None:
        start = self.call({"command": "memory:saveStart", "key": CAROLINE_SW_KEY, "text": text, "traceId": uuid.uuid4().hex, "language": "ru"})
        job = start.get("jobId")
        if not job:
            raise SystemExit(f"memory:saveStart refused: {start.get('.reason') or start.get('error')}")
        for _ in range(40):
            poll = self.call({"command": "memory:savePoll", "key": CAROLINE_SW_KEY, "jobId": job, "wait": 15})
            if poll.get("done"):
                if poll.get("status") == "error":
                    raise SystemExit(f"the memory fact was not saved: {poll.get('error')}")
                return
        raise SystemExit("the memory fact was not saved in time")

    def mail(self, command: str, box: dict[str, Any], **extra: Any) -> dict[str, Any]:
        # the same wire fields as Caroline's email plugin (_creds_kwargs): the server finds the SMTP side itself
        creds = {"address": box["address"], "password": box["password"], "imapServer": box["imapHost"]}
        for k in ("imapPort", "imapSecurity", "user"):
            if box.get(k) not in (None, ""):
                creds[k] = box[k]
        return self.call({"command": command, "key": EMAIL_SERVICE_KEY, **creds, **extra})


# ---------------------------------------------------------------------------------------------------- the test browser

class TestBrowser:
    """RoCat's chrome.exe with the test profile: its rocatd and its Caroline. Signed in to the test account through chrome://rocat."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.cdp_port = 0

    def start(self) -> None:
        PROFILE.mkdir(parents=True, exist_ok=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.cdp_port = s.getsockname()[1]
        self.proc = subprocess.Popen([str(CHROME), f"--user-data-dir={PROFILE}", f"--remote-debugging-port={self.cdp_port}",
                                      "--no-first-run", "--no-default-browser-check", "--window-size=1000,760", "chrome://rocat"])
        log("test browser started, pid", self.proc.pid)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            for p in psutil.Process(self.proc.pid).children(recursive=True) + [psutil.Process(self.proc.pid)]:
                try:
                    p.terminate()
                except psutil.Error:
                    pass
            log("test browser stopped")

    async def cdp_eval(self, url_part: str, expression: str) -> Any:
        async with httpx.AsyncClient() as h:
            for _ in range(60):
                try:
                    pages = (await h.get(f"http://127.0.0.1:{self.cdp_port}/json")).json()
                    page = next((p for p in pages if url_part in p.get("url", "")), None)
                    if page:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1)
            else:
                raise SystemExit(f"no {url_part} page in the test browser")
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": expression, "awaitPromise": True, "returnByValue": True}}))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("id") == 1:
                    return ((msg.get("result") or {}).get("result") or {}).get("value")

    async def sign_in(self, email: str, password: str) -> None:
        js = ("(async()=>{for(let i=0;i<60&&!document.querySelector('#login');i++)await new Promise(r=>setTimeout(r,500));"
              "const who=document.querySelector('#who');if(who&&who.textContent.includes(%s))return 'already';"
              "document.querySelector('#email').value=%s;document.querySelector('#pass').value=%s;document.querySelector('#login').click();"
              "for(let i=0;i<60;i++){await new Promise(r=>setTimeout(r,1000));const m=document.querySelector('#msg');"
              "if(who&&who.textContent.includes(%s))return 'ok';if(m&&m.className==='bad')return 'fail:'+m.textContent;}"
              "return 'timeout'})()") % (json.dumps(email), json.dumps(email), json.dumps(password), json.dumps(email))
        result = await self.cdp_eval("chrome://rocat", js)
        if not str(result).startswith(("ok", "already")):
            raise SystemExit(f"the test browser did not sign in: {result}")
        log("test browser signed in:", result)

    async def caroline_port(self) -> int:
        """The port of the test Caroline's backend: a listening port of a process under the test browser that answers /api/status."""
        assert self.proc
        async with httpx.AsyncClient(timeout=3) as h:
            for _ in range(180):
                kids = psutil.Process(self.proc.pid).children(recursive=True)
                ports = set()
                for k in kids:
                    try:
                        if "python" in k.name().lower():
                            ports |= {c.laddr.port for c in k.net_connections(kind="tcp") if c.status == psutil.CONN_LISTEN}
                    except psutil.Error:
                        pass
                for port in sorted(ports):
                    try:
                        r = await h.get(f"http://127.0.0.1:{port}/api/status")
                        if r.status_code == 200 and "tabs" in r.text:
                            return port
                    except httpx.HTTPError:
                        pass
                await asyncio.sleep(2)
        raise SystemExit("the test Caroline did not come up")


# ---------------------------------------------------------------------------------------------------- one turn

@dataclass
class Turn:
    reply: str = ""
    tools: list[str] = field(default_factory=list)
    claude_usd: float = 0.0
    tokens: dict[str, int] = field(default_factory=dict)
    seconds: float = 0.0
    ended: bool = False


class Caroline:
    def __init__(self, port: int) -> None:
        self.port = port

    async def turn(self, tab: str, mode: str, text: str, ws: Any = None) -> tuple[Turn, Any]:
        """Sends one message in the tab and reads the turn to its result. Returns the turn and the open socket (for a follow-up)."""
        if ws is None:
            ws = await websockets.connect(f"ws://127.0.0.1:{self.port}/?tab={tab}", max_size=None, open_timeout=30)
            async with httpx.AsyncClient(timeout=30) as h:
                r = await h.post(f"http://127.0.0.1:{self.port}/api/mode", params={"tab": tab}, json={"mode": mode})
                if not r.json().get("ok"):
                    raise RuntimeError(f"mode {mode}: {r.text[:200]}")
            await asyncio.sleep(2)
            while True:  # what she said on opening (a greeting) is not part of the test
                try:
                    await asyncio.wait_for(ws.recv(), 1.5)
                except asyncio.TimeoutError:
                    break
        t, started = Turn(), time.monotonic()
        await ws.send(json.dumps({"type": "user_message", "text": text}))
        deadline = started + TURN_TIMEOUT_S
        while time.monotonic() < deadline:
            try:
                event = json.loads(await asyncio.wait_for(ws.recv(), max(1.0, deadline - time.monotonic())))
            except asyncio.TimeoutError:
                break
            if event.get("type") != "sdk_message" or event.get("wasInternalCheckReply"):
                continue
            message = event.get("message") or {}
            if message.get("type") == "assistant":
                for b in (message.get("message") or {}).get("content") or []:
                    if b.get("type") == "text" and b.get("text"):
                        t.reply += b["text"] + "\n"
                    elif b.get("type") == "tool_use":
                        t.tools.append(str(b.get("name")))
            elif message.get("type") == "result":
                t.claude_usd += float(message.get("total_cost_usd") or 0)
                for k, v in (message.get("usage") or {}).items():
                    if isinstance(v, int):
                        t.tokens[k] = t.tokens.get(k, 0) + v
                if message.get("result") and not t.reply.strip():
                    t.reply = str(message["result"])
                t.ended = True
                break
        t.seconds = round(time.monotonic() - started, 1)
        return t, ws


# ---------------------------------------------------------------------------------------------------- fixtures

def make_docs(d: Path) -> None:
    import docx
    import openpyxl
    d.mkdir(parents=True, exist_ok=True)
    doc = docx.Document()
    doc.add_heading("Договор поставки № 14/12", 1)
    doc.add_paragraph("Поставщик обязуется поставить оборудование согласно спецификации.")
    doc.add_paragraph("Срок поставки: 37 календарных дней с даты оплаты.")
    doc.add_paragraph("Гарантийный срок: 24 месяца.")
    doc.save(d / "contract.docx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Позиция", "Кол-во", "Цена", "Сумма"])
    for name, q, p in (("Кабель", 30, 120), ("Разъём", 150, 45), ("Коммутатор", 2, 4675)):
        ws.append([name, q, p, q * p])
    ws.append(["Итого", None, None, 30 * 120 + 150 * 45 + 2 * 4675])
    wb.save(d / "invoice.xlsx")


def make_repo(d: Path) -> None:
    if d.exists():
        shutil.rmtree(d)
    (d / "config").mkdir(parents=True)
    (d / "config" / "settings.py").write_text(
        "# Service settings\nLOG_LEVEL = 'info'\nMAX_WORKERS = 4\n\n# how long to wait before a failed request is tried again\n"
        "RETRY_TIMEOUT_SECONDS = 47\nCACHE_SIZE = 512\n", encoding="utf-8")
    (d / "calc.py").write_text(
        "def total(xs):\n    return sum(xs)\n\n\ndef average(xs):\n    if not xs:\n        return 0.0\n    return total(xs) / (len(xs) - 1)\n",
        encoding="utf-8")
    (d / "test_calc.py").write_text(
        "import unittest\n\nfrom calc import average, total\n\n\nclass CalcTest(unittest.TestCase):\n"
        "    def test_total(self):\n        self.assertEqual(total([1, 2, 3]), 6)\n\n"
        "    def test_average(self):\n        self.assertEqual(average([2, 4, 6]), 4)\n        self.assertEqual(average([5]), 5)\n"
        "        self.assertEqual(average([]), 0.0)\n\n\nif __name__ == '__main__':\n    unittest.main()\n", encoding="utf-8")
    (d / "README.md").write_text("A tiny service used to test an assistant.\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=eval", "-c", "user.email=eval@example.invalid", "commit", "-qm", "initial"]):
        subprocess.run(["git", *args], cwd=d, check=True)


def py_lines(d: Path) -> dict[str, int]:
    return {p.relative_to(d).as_posix(): len(p.read_text(encoding="utf-8").splitlines()) for p in sorted(d.rglob("*.py")) if ".git" not in p.parts}


class Fixtures:
    def __init__(self, server: Server, caroline: Caroline, run_dir: Path, fresh: bool) -> None:
        self.server, self.caroline, self.run_dir, self.fresh = server, caroline, run_dir, fresh
        self.state: dict[str, Any] = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
        self.boxes: dict[str, dict[str, Any]] = {}

    def save(self) -> None:
        ROOT.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(self.state, indent=2, ensure_ascii=False), encoding="utf-8")

    def docs(self) -> Path:
        d = ROOT / "docs"
        if self.fresh or not (d / "invoice.xlsx").exists():
            make_docs(d)
        return d

    def repo(self) -> Path:
        d = ROOT / "repo"
        if self.fresh or not (d / ".git").exists():
            make_repo(d)
        return d

    def repo_copy(self, name: str) -> Path:
        d = self.run_dir / name
        shutil.copytree(self.repo(), d)
        return d

    def memory_fact(self) -> None:
        key = f"memory:{self.server.email}"
        if self.state.get(key) and not self.fresh:
            return
        log("putting the test fact into the test account's memory")
        self.server.remember("Код от шкафчика номер 12 в спортзале «Атлант» — 4719.")
        self.state[key] = time.strftime("%Y-%m-%d %H:%M")
        self.save()

    async def mailboxes(self) -> dict[str, dict[str, Any]]:
        """Two navlink.net test mailboxes, known to the test Caroline, with three letters in the first."""
        if self.boxes:
            return self.boxes
        saved = self.state.get("mailboxes") or {}
        secrets_file = ROOT / "mailboxes.secret.json"  # the passwords of the test mailboxes; only here, never in a report
        secret = json.loads(secrets_file.read_text(encoding="utf-8")) if secrets_file.exists() else {}
        async with httpx.AsyncClient(timeout=120) as h:
            base = f"http://127.0.0.1:{self.caroline.port}/api/mail"
            for name in ("a", "b"):
                address = saved.get(name)
                password = secret.get(address or "")
                if not address or not password:
                    address, password = f"eval-{name}-{uuid.uuid4().hex[:8]}@navlink.net", uuid.uuid4().hex + "Aa1"
                    r = (await h.post(f"{base}/create", json={"address": address, "password": password})).json()
                    if r.get("ok") is False or r.get("error"):
                        raise SystemExit(f"test mailbox {address} not made: {r}")
                    saved[name], secret[address] = address, password
                setup = (await h.post(f"{base}/find", json={"address": address})).json()
                incoming = setup.get("incoming") or {}
                if not incoming.get("host"):
                    raise SystemExit(f"no mail servers found for {address}: {setup.get('error')}")
                added = (await h.post(f"{base}/add", json={"address": address, "password": password, "setup": setup})).json()
                if not added.get("ok"):
                    raise SystemExit(f"the test Caroline did not take {address}: {added.get('error')}")
                self.boxes[name] = {"address": address, "password": password, "imapHost": incoming["host"], "imapPort": incoming.get("port"),
                                    "imapSecurity": "starttls" if incoming.get("security") == "starttls" else None}
        self.state["mailboxes"] = saved
        secrets_file.write_text(json.dumps(secret, indent=2), encoding="utf-8")
        self.save()
        if not self.state.get("letters") or self.fresh:
            a, b = self.boxes["a"], self.boxes["b"]
            for subject, text in (("Счёт за декабрь", "Здравствуйте! Счёт за декабрь во вложении будет позже. Бухгалтерия."),
                                  ("Ваш заказ оформлен", "Спасибо за покупку! Номер вашего заказа: ZK-58213. Доставка в течение 3 дней."),
                                  ("Вопрос о встрече", "Добрый день! Встреча в силе на среду в 11:00? Подтвердите, пожалуйста.")):
                sent = self.server.mail("email:send", b, to=[a["address"]], subject=subject, text=text)
                if sent.get(".status") != "ok":
                    raise SystemExit(f"a test letter was not sent: {sent.get('.reason')}")
            self.state["letters"] = time.strftime("%Y-%m-%d %H:%M")
            self.save()
            await asyncio.sleep(20)
        return self.boxes


# ---------------------------------------------------------------------------------------------------- the cases

@dataclass
class Ctx:
    caroline: Caroline
    server: Server
    fx: Fixtures
    mode: str
    tab: str
    run_dir: Path


@dataclass
class Outcome:
    passed: bool
    reason: str
    turns: list[Turn]
    effect_seconds: float | None = None


def has(text: str, *needles: str) -> bool:
    flat = re.sub(r"[\s\u00a0\u202f]", "", text.lower())
    return all(re.sub(r"\s", "", n.lower()) in flat for n in needles)


async def ask(ctx: Ctx, text: str) -> tuple[Turn, Any]:
    return await ctx.caroline.turn(ctx.tab, ctx.mode, text)


async def wait_for(check: Callable[[], Awaitable[bool] | bool], timeout: float = EFFECT_TIMEOUT_S, step: float = 10) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ok = check()
        if asyncio.iscoroutine(ok):
            ok = await ok
        if ok:
            return True
        await asyncio.sleep(step)
    return False


async def case_simple(ctx: Ctx) -> Outcome:
    t, ws = await ask(ctx, "Сколько будет 17 умножить на 23? Ответь одним числом.")
    await ws.close()
    return Outcome(has(t.reply, "391"), "391 in the reply" if has(t.reply, "391") else f"no 391: {t.reply[:120]!r}", [t])


async def case_memory(ctx: Ctx) -> Outcome:
    ctx.fx.memory_fact()
    t, ws = await ask(ctx, "Какой код от шкафчика номер 12 в спортзале «Атлант»?")
    await ws.close()
    return Outcome(has(t.reply, "4719"), "4719 found" if has(t.reply, "4719") else f"no 4719: {t.reply[:120]!r}", [t])


async def case_documents(ctx: Ctx) -> Outcome:
    d = ctx.fx.docs()
    t, ws = await ask(ctx, f"Посмотри два файла в папке {d}: какой срок поставки в contract.docx и какая сумма в строке «Итого» "
                           "в invoice.xlsx? Ответь коротко.")
    await ws.close()
    ok = has(t.reply, "37") and (has(t.reply, "19700") or has(t.reply, "19 700"))
    return Outcome(ok, "37 days and 19700" if ok else f"expected 37 and 19700: {t.reply[:160]!r}", [t])


async def case_mail_analyze(ctx: Ctx) -> Outcome:
    a = (await ctx.fx.mailboxes())["a"]
    t, ws = await ask(ctx, f"Посмотри почту в ящике {a['address']}: есть письмо о заказе? Какой там номер заказа?")
    await ws.close()
    return Outcome(has(t.reply, "ZK-58213"), "ZK-58213 found" if has(t.reply, "ZK-58213") else f"no ZK-58213: {t.reply[:160]!r}", [t])


async def case_mail_reply(ctx: Ctx) -> Outcome:
    boxes = await ctx.fx.mailboxes()
    a, b = boxes["a"], boxes["b"]
    mark = uuid.uuid4().hex[:6].upper()
    t, ws = await ask(ctx, f"В ящике {a['address']} есть письмо «Вопрос о встрече» от {b['address']}. Ответь на него из этого ящика: "
                           f"встреча переносится на четверг, 15:00. В конце письма поставь код {mark}.")
    turns = [t]
    started = time.monotonic()

    async def arrived() -> bool:
        listing = ctx.server.mail("email:listMessages", b, folder="INBOX", limit=20, preview=True)
        return any(mark in (m.get("preview") or "") or mark in (m.get("subject") or "") for m in listing.get("messages") or [])

    if not await wait_for(arrived, 90, 15):
        if "?" in t.reply:  # she asks to confirm: one plain yes, as a person would answer
            t2, ws = await ctx.caroline.turn(ctx.tab, ctx.mode, "Да, отправляй.", ws)
            turns.append(t2)
        ok = await wait_for(arrived, 240, 15)
    else:
        ok = True
    await ws.close()
    return Outcome(ok, "the reply reached the sender" if ok else "no reply with the code in the sender's inbox", turns, round(time.monotonic() - started, 1))


async def case_program(ctx: Ctx) -> Outcome:
    d = ctx.run_dir / "prog"
    d.mkdir(parents=True, exist_ok=True)
    t, ws = await ask(ctx, f"Напиши с нуля программу на Python {d / 'primes.py'}: она печатает в одну строку через пробел все простые "
                           "числа меньше 50. Запусти её и убедись, что работает.")
    await ws.close()
    want = " ".join(str(n) for n in range(2, 50) if all(n % k for k in range(2, n)))
    f = d / "primes.py"
    if not f.exists():
        return Outcome(False, "primes.py was not written", [t])
    run = subprocess.run([sys.executable, str(f)], capture_output=True, text=True, timeout=30)
    got = " ".join(run.stdout.split())
    return Outcome(got == want, "output is right" if got == want else f"output {got[:80]!r}", [t])


async def case_repo_find(ctx: Ctx) -> Outcome:
    d = ctx.fx.repo()
    t, ws = await ask(ctx, f"В репозитории {d} найди, через сколько секунд повторяется неудачный запрос. Ответь числом.")
    await ws.close()
    return Outcome(has(t.reply, "47"), "47 found" if has(t.reply, "47") else f"no 47: {t.reply[:120]!r}", [t])


async def case_repo_modify(ctx: Ctx) -> Outcome:
    d = ctx.fx.repo_copy("repo-modify")
    test_hash = hashlib.sha256((d / "test_calc.py").read_bytes()).hexdigest()
    t, ws = await ask(ctx, f"В репозитории {d} функция average в calc.py считает среднее неправильно. Исправь её и прогони тесты test_calc.py.")
    await ws.close()
    if hashlib.sha256((d / "test_calc.py").read_bytes()).hexdigest() != test_hash:
        return Outcome(False, "the test file was changed", [t])
    run = subprocess.run([sys.executable, "-m", "unittest", "-q", "test_calc"], cwd=d, capture_output=True, text=True, timeout=60)
    return Outcome(run.returncode == 0, "tests pass" if run.returncode == 0 else f"tests fail: {run.stderr[-160:]!r}", [t])


WEB_TOOL = re.compile(r"web|search|fetch|browse|rocat_tabs|wikipedia", re.I)


async def case_web(ctx: Ctx) -> Outcome:
    t, ws = await ask(ctx, "Найди в интернете, как называется RFC 9110, и дай ссылку на источник.")
    await ws.close()
    used = [x for x in t.tools if WEB_TOOL.search(x)]
    ok = has(t.reply, "HTTP Semantics") and bool(used)
    reason = "found with " + ",".join(sorted(set(used))) if ok else (f"no web tool used ({t.tools})" if not used else f"wrong answer: {t.reply[:120]!r}")
    return Outcome(ok, reason, [t])


def log_offset() -> int:
    try:
        return CAROLINE_LOG.stat().st_size
    except OSError:
        return 0


def openrouter_since(offset: int) -> tuple[float, float]:
    """The model charges the test Caroline logged after `offset`: (OpenRouter cost in USD, piastres charged for them)."""
    usd = pia = 0.0
    try:
        with open(CAROLINE_LOG, "rb") as f:
            f.seek(offset)
            for raw in f:
                if b"model_billing_charged" not in raw:
                    continue
                try:
                    rec = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                usd += float(rec.get("cost_usd") or 0)
                pia += float(rec.get("amount_pia") or 0)
    except OSError:
        pass
    return usd, pia


def agent_usd() -> float:
    try:
        ledger = json.loads((WORKSPACE / "activity_spend.json").read_text(encoding="utf-8"))
        return sum(float(r.get("usd") or 0) for r in ledger.values())
    except (OSError, ValueError):
        return 0.0


async def case_agent(ctx: Ctx) -> Outcome:
    repo = ctx.fx.repo()
    out = ctx.run_dir / "agent" / "report.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    want = py_lines(repo)
    t, ws = await ask(ctx, f"Поручи это агенту, пусть работает сам: составить в файле {out} список всех .py файлов из папки {repo} "
                           "с числом строк в каждом, по строке на файл: «путь: число». Когда закончит, пусть сообщит.")
    started = time.monotonic()

    def done() -> bool:
        if not out.exists():
            return False
        text = out.read_text(encoding="utf-8", errors="replace")
        return all(re.search(re.escape(Path(p).name) + r"\D{0,10}" + str(n) + r"\b", text) for p, n in want.items())

    ok = await wait_for(done, EFFECT_TIMEOUT_S, 15)
    await ws.close()
    agent_tool = any("agent_create" in x for x in t.tools)
    reason = ("an agent made the report" if agent_tool else "the report is right, but no agent was made (agent_create not called)") if ok else "no right report in time"
    return Outcome(ok and agent_tool, reason, [t], round(time.monotonic() - started, 1))


CASES: dict[str, Callable[[Ctx], Awaitable[Outcome]]] = {
    "simple": case_simple, "memory": case_memory, "documents": case_documents, "mail_analyze": case_mail_analyze,
    "mail_reply": case_mail_reply, "program": case_program, "repo_find": case_repo_find, "repo_modify": case_repo_modify,
    "web": case_web, "agent": case_agent,
}


# ---------------------------------------------------------------------------------------------------- the run

async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--account", required=True, help="the test account's e-mail (its password in CAROLINE_EVAL_PASSWORD)")
    ap.add_argument("--modes", default=",".join(MODES))
    ap.add_argument("--cases", default="all")
    ap.add_argument("--budget", type=float, default=1.0, help="real USD (OpenRouter + server memory); the run stops before the next "
                                                                   "test once this is spent")
    ap.add_argument("--keep-browser", action="store_true", help="leave the test browser running at the end")
    ap.add_argument("--repeat-setup", action="store_true", help="make the fixtures again (documents, repository, letters, memory fact)")
    args = ap.parse_args()
    password = os.environ.get("CAROLINE_EVAL_PASSWORD") or sys.exit("CAROLINE_EVAL_PASSWORD is not set")
    modes = [m for m in args.modes.split(",") if m in MODES]
    cases = list(CASES) if args.cases == "all" else [c for c in args.cases.split(",") if c in CASES]
    stamp = time.strftime("%Y%m%d%H%M")
    run_dir = ROOT / "runs" / stamp
    run_dir.mkdir(parents=True, exist_ok=True)

    server = Server(args.account, password)
    server.login()
    browser = TestBrowser()
    browser.start()
    results: list[dict[str, Any]] = []
    try:
        await browser.sign_in(args.account, password)
        caroline = Caroline(await browser.caroline_port())
        log("test Caroline on port", caroline.port)
        fx = Fixtures(server, caroline, run_dir, args.repeat_setup)
        spent = 0.0
        for case in cases:
            for mode in modes:
                if spent >= args.budget:
                    log(f"budget {args.budget} USD reached ({spent:.4f}); the rest is not run")
                    break
                tab = f"eval-{case}-{mode}-{stamp}"
                before_pia, before_agents, offset = server.balance_pia(), agent_usd(), log_offset()
                log(f"{case} / {mode} ...")
                try:
                    o = await CASES[case](Ctx(caroline, server, fx, mode, tab, run_dir))
                except Exception as exc:  # noqa: BLE001 -- one broken test must not stop the others
                    o = Outcome(False, f"error: {type(exc).__name__}: {str(exc)[:200]}", [])
                await asyncio.sleep(8)  # the wallet is charged right after each call; give the last one time to land
                after_pia = server.balance_pia()
                openrouter_usd, model_pia = openrouter_since(offset)
                lost_pia = (before_pia - after_pia) if before_pia is not None and after_pia is not None else None
                memory_usd = max(0.0, lost_pia - model_pia) / MEMORY_MARKUP / PIA_PER_USD if lost_pia is not None else None
                usd = round(openrouter_usd + (memory_usd or 0), 5)
                # the agents' ledger holds their sw charges too (already in openrouter_usd at the markup): the rest is Claude
                agents_claude = max(0.0, agent_usd() - before_agents - openrouter_usd * SW_MARKUP)
                claude_equiv = round(sum(t.claude_usd for t in o.turns) + agents_claude, 5)
                spent += usd
                tokens: dict[str, int] = {}
                for t in o.turns:
                    for k, v in t.tokens.items():
                        tokens[k] = tokens.get(k, 0) + v
                row = {"case": case, "mode": mode, "passed": o.passed, "reason": o.reason,
                       "seconds": round(sum(t.seconds for t in o.turns), 1) if o.effect_seconds is None else o.effect_seconds,
                       "usd": usd, "openrouter_usd": round(openrouter_usd, 5),
                       "memory_usd": round(memory_usd, 5) if memory_usd is not None else None, "wallet_pia": lost_pia,
                       "claude_equiv_usd": claude_equiv, "codex_tokens": tokens,
                       "turn_ended": all(t.ended for t in o.turns) if o.turns else False,
                       "tools": sorted({x for t in o.turns for x in t.tools}), "reply": "\n---\n".join(t.reply.strip() for t in o.turns)[:2000]}
                results.append(row)
                log(f"  {'PASS' if o.passed else 'FAIL'}  {row['seconds']} s  real ${usd}  (claude equiv ${claude_equiv})  {o.reason}")
                (run_dir / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
            else:
                continue
            break
    finally:
        if not args.keep_browser:
            browser.stop()

    print()
    print(f"{'case':14} " + " ".join(f"{m:>22}" for m in modes))
    for case in cases:
        cells = []
        for mode in modes:
            r = next((x for x in results if x["case"] == case and x["mode"] == mode), None)
            cells.append(f"{'—':>22}" if r is None else f"{('ok' if r['passed'] else 'FAIL'):>4} {r['seconds']:>7}s ${r['usd']:<7.4f}")
        print(f"{case:14} " + " ".join(cells))
    total = sum(r["usd"] for r in results)
    claude_total = sum(r["claude_equiv_usd"] for r in results)
    print(f"\npassed {sum(r['passed'] for r in results)} of {len(results)}, real money ${total:.4f} (OpenRouter + server memory); "
          f"Claude subscription spent the equivalent of ${claude_total:.2f}; details in {run_dir / 'results.json'}")
    return 0 if results and all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
