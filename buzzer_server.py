"""
Local buzzer server for DIY Jeopardy.

Runs a small FastAPI app (HTTP + WebSocket) in a background thread inside
the same process as the PySide6 GUI. Phones on the same WiFi network scan
a QR code, open a join page in their browser, type a name, and get a big
BUZZ button. This module reports buzz events (and Daily Double wagers)
back to the GUI thread via Qt signals.

No internet access required -- everyone just needs to be on the same
local network as the host machine.
"""

import asyncio
import hmac
import io
import json
import socket
import threading
import time
import uuid

import qrcode
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
import uvicorn

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QPixmap


PORT = 8000


def get_local_ip():
    """Best-effort guess at this machine's LAN IP address."""

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    try:
        # Doesn't actually send a packet -- just asks the OS which local
        # interface it would use to reach an outside address.
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]

    except Exception:
        return "127.0.0.1"

    finally:
        s.close()


JOIN_PAGE = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>Jeopardy Buzzer</title>
<style>
  html, body {
    margin: 0; padding: 0; height: 100%;
    background: #0a1e4d; color: white;
    font-family: -apple-system, Arial, sans-serif;
    display: flex; align-items: center; justify-content: center;
    text-align: center;
    -webkit-tap-highlight-color: transparent;
    user-select: none;
  }
  #joinScreen, #waitScreen, #buzzScreen, #wagerScreen, #adminLoginScreen,
  #finalWagerScreen, #finalAnswerScreen {
    width: 100%; padding: 24px; box-sizing: border-box;
  }
  h1 { font-size: 28px; margin-bottom: 24px; }
  input {
    font-size: 22px; padding: 14px; width: 80%; max-width: 320px;
    border-radius: 8px; border: none; text-align: center;
  }
  button.join {
    margin-top: 20px; font-size: 22px; padding: 14px 28px;
    border-radius: 8px; border: none; background: #f2c94c; font-weight: bold;
  }
  #buzzBtn {
    width: 85vw; height: 85vw; max-width: 420px; max-height: 420px;
    border-radius: 50%; border: none; font-size: 48px; font-weight: bold;
    background: #444; color: #999;
  }
  #buzzBtn.armed { background: #d92626; color: white; }
  #buzzBtn.pressed { background: #7a1414; color: #ccc; }
  #status { margin-top: 20px; font-size: 20px; color: #cbd5e1; }
  #wagerRange { font-size: 20px; margin-bottom: 12px; color: #f2c94c; }
  #wagerStatus { margin-top: 16px; font-size: 18px; color: #f87171; }
  #adminScreen {
    width: 100%; padding: 20px; box-sizing: border-box;
    max-height: 100%; overflow-y: auto;
  }
  #adminCategory { font-size: 20px; font-weight: bold; color: #f2c94c; }
  #adminStatus { font-size: 18px; color: #4ade80; margin: 6px 0 12px; }
  .adminLabel { font-size: 13px; letter-spacing: 2px; color: #94a3b8; margin-top: 14px; }
  #adminQuestion { font-size: 22px; margin-top: 4px; }
  #adminAnswer { font-size: 30px; font-weight: bold; color: #f2c94c; margin-top: 4px; }
  #adminLoginStatus { margin-top: 16px; font-size: 18px; color: #f87171; }
  a.link { display: inline-block; margin-top: 28px; color: #94a3b8; font-size: 16px; }
  .clock { font-size: 72px; font-weight: bold; color: #f2c94c; margin: 8px 0; }
  .finalCat { font-size: 22px; color: #cbd5e1; margin-bottom: 8px; }
  #finalWagerRange { font-size: 20px; margin-bottom: 12px; color: #f2c94c; }
  #finalWagerStatus, #finalAnswerStatus { margin-top: 16px; font-size: 18px; color: #f87171; }
  input { -webkit-user-select: text; user-select: text; }
  .hidden { display: none; }
</style>
</head>
<body>

<div id="joinScreen">
  <h1>Enter your name</h1>
  <input id="nameInput" maxlength="20" placeholder="Your name" autocomplete="off">
  <br>
  <button class="join" onclick="join()">Join Game</button>
</div>

<div id="waitScreen" class="hidden">
  <h1 id="waitName"></h1>
  <div id="status">Waiting for the host to open a question...</div>
  <a href="#" class="link" onclick="changeName(); return false;">Not you? Change name</a>
</div>

<div id="buzzScreen" class="hidden">
  <button id="buzzBtn" onclick="buzz()">BUZZ</button>
  <div id="buzzStatus"></div>
</div>

<div id="adminLoginScreen" class="hidden">
  <h1>Host login</h1>
  <input id="adminPassword" type="password" placeholder="Password" autocomplete="off">
  <br>
  <button class="join" onclick="submitAdminPassword()">Log In</button>
  <div id="adminLoginStatus"></div>
  <a href="#" class="link" onclick="changeName(); return false;">Cancel</a>
</div>

<div id="adminScreen" class="hidden">
  <div id="adminCategory"></div>
  <div id="adminStatus"></div>
  <div class="adminLabel">QUESTION</div>
  <div id="adminQuestion"></div>
  <div class="adminLabel">ANSWER</div>
  <div id="adminAnswer"></div>
</div>

<div id="finalWagerScreen" class="hidden">
  <h1>Final Jeopardy</h1>
  <div id="finalWagerCategory" class="finalCat"></div>
  <div id="finalWagerClock" class="clock"></div>
  <div id="finalWagerRange"></div>
  <input id="finalWagerInput" type="number" inputmode="numeric" placeholder="Your wager">
  <br>
  <button class="join" id="finalWagerBtn" onclick="submitFinalWager(false)">Lock In Wager</button>
  <div id="finalWagerStatus"></div>
</div>

<div id="finalAnswerScreen" class="hidden">
  <h1>Final Jeopardy</h1>
  <div id="finalAnswerCategory" class="finalCat"></div>
  <div id="finalAnswerClock" class="clock"></div>
  <input id="finalAnswerInput" type="text" maxlength="200" placeholder="Type your response" autocomplete="off">
  <br>
  <button class="join" id="finalAnswerBtn" onclick="submitFinalAnswer(false)">Submit</button>
  <div id="finalAnswerStatus"></div>
</div>

<div id="wagerScreen" class="hidden">
  <h1>Daily Double!</h1>
  <div id="wagerRange"></div>
  <input id="wagerInput" type="number" inputmode="numeric" placeholder="Your wager">
  <br>
  <button class="join" onclick="submitWager()">Lock In Wager</button>
  <div id="wagerStatus"></div>
</div>

<script>
let ws;
let clientId = localStorage.getItem("jeopardy_client_id");
if (!clientId) {
  clientId = Math.random().toString(36).slice(2) + Date.now().toString(36);
  localStorage.setItem("jeopardy_client_id", clientId);
}
let myName = localStorage.getItem("jeopardy_name") || "";
let armed = false;
let hasBuzzed = false;
let adminToken = localStorage.getItem("jeopardy_admin_token") || "";
let wagerMin = 0;
let wagerMax = 0;
let finalTimer = null;
let finalWagerMax = 0;
let wakeLock = null;
let wakeLockRequestPending = false;
let keepAwakeCanvas = null;
let keepAwakeVideo = null;

function startKeepAwakeFallback() {
  if (!keepAwakeVideo) {
    if (typeof HTMLCanvasElement.prototype.captureStream !== "function") {
      console.warn("This browser does not support the keep-awake fallback.");
      return;
    }

    try {
      keepAwakeCanvas = document.createElement("canvas");
      keepAwakeCanvas.width = 2;
      keepAwakeCanvas.height = 2;
      const context = keepAwakeCanvas.getContext("2d");
      if (!context) throw new Error("Could not create the fallback video canvas.");
      context.fillStyle = "#000";
      context.fillRect(0, 0, 2, 2);

      keepAwakeVideo = document.createElement("video");
      keepAwakeVideo.muted = true;
      keepAwakeVideo.playsInline = true;
      keepAwakeVideo.setAttribute("aria-hidden", "true");
      keepAwakeVideo.style.cssText =
        "position:fixed;width:1px;height:1px;left:0;bottom:0;opacity:0.01;pointer-events:none;";
      keepAwakeVideo.srcObject = keepAwakeCanvas.captureStream(1);
      document.body.appendChild(keepAwakeVideo);
    } catch (error) {
      console.warn("Could not create the keep-awake fallback:", error);
      return;
    }
  }

  try {
    const playback = keepAwakeVideo.play();
    if (playback) {
      playback.catch(error => console.warn("Could not start the keep-awake fallback:", error));
    }
  } catch (error) {
    console.warn("Could not start the keep-awake fallback:", error);
  }
}

function keepScreenAwake() {
  startKeepAwakeFallback();
  if (!("wakeLock" in navigator) || wakeLock || wakeLockRequestPending) return;

  wakeLockRequestPending = true;
  try {
    navigator.wakeLock.request("screen").then(lock => {
      wakeLock = lock;
      if (keepAwakeVideo) keepAwakeVideo.pause();
      lock.addEventListener("release", () => {
        if (wakeLock === lock) wakeLock = null;
        if (document.visibilityState === "visible" && myName) {
          startKeepAwakeFallback();
        }
      }, {once: true});
    }).catch(error => {
      console.warn("Could not acquire a screen wake lock:", error);
    }).finally(() => {
      wakeLockRequestPending = false;
    });
  } catch (error) {
    wakeLockRequestPending = false;
    console.warn("Could not acquire a screen wake lock:", error);
  }
}

function show(id) {
  ["joinScreen","waitScreen","buzzScreen","wagerScreen","adminLoginScreen","adminScreen","finalWagerScreen","finalAnswerScreen"].forEach(x => {
    document.getElementById(x).classList.toggle("hidden", x !== id);
  });
}

function sendJoin() {
  ws.send(JSON.stringify({
    type: "join", name: myName, client_id: clientId, admin_token: adminToken
  }));
}

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(proto + "://" + location.host + "/ws");

  ws.onopen = () => {
    if (myName) {
      sendJoin();
      keepScreenAwake();
    }
  };

  ws.onmessage = (evt) => {
    const msg = JSON.parse(evt.data);

    if (msg.type === "joined") {
      document.getElementById("waitName").innerText = "Hi, " + msg.name + "!";
      show("waitScreen");
      document.getElementById("status").innerText = "Waiting for the host to open a question...";

    } else if (msg.type === "armed") {
      armed = true;
      hasBuzzed = false;
      show("buzzScreen");
      const btn = document.getElementById("buzzBtn");
      btn.className = "armed";
      btn.innerText = "BUZZ";
      document.getElementById("buzzStatus").innerText = "";

    } else if (msg.type === "disarmed") {
      armed = false;
      show("waitScreen");
      document.getElementById("status").innerText = "Waiting for the host to open a question...";

    } else if (msg.type === "excluded") {
      const btn = document.getElementById("buzzBtn");
      btn.className = "pressed";
      document.getElementById("buzzStatus").innerText = "Not this time -- wait for the next question.";

    } else if (msg.type === "daily_double_wait") {
      show("waitScreen");
      document.getElementById("status").innerText = msg.chooser + " has the Daily Double...";

    } else if (msg.type === "wager_request") {
      wagerMin = msg.min;
      wagerMax = msg.max;
      document.getElementById("wagerRange").innerText =
        "Wager between $" + wagerMin + " and $" + wagerMax;
      document.getElementById("wagerInput").value = "";
      document.getElementById("wagerInput").min = wagerMin;
      document.getElementById("wagerInput").max = wagerMax;
      document.getElementById("wagerStatus").innerText = "";
      show("wagerScreen");

    } else if (msg.type === "wager_rejected") {
      document.getElementById("wagerStatus").innerText =
        "Wager must be between $" + msg.min + " and $" + msg.max + ". Try again.";

    } else if (msg.type === "wager_locked") {
      show("waitScreen");
      document.getElementById("status").innerText =
        "You wagered $" + msg.amount + " -- get ready!";

    } else if (msg.type === "admin_password_required") {
      document.getElementById("adminPassword").value = "";
      document.getElementById("adminLoginStatus").innerText = "";
      show("adminLoginScreen");

    } else if (msg.type === "admin_rejected") {
      document.getElementById("adminLoginStatus").innerText = "Wrong password.";

    } else if (msg.type === "admin_ok") {
      adminToken = msg.token;
      localStorage.setItem("jeopardy_admin_token", adminToken);
      renderAdmin({active: false});

    } else if (msg.type === "admin_state") {
      renderAdmin(msg);

    } else if (msg.type === "final_ineligible") {
      clearInterval(finalTimer);
      show("waitScreen");
      document.getElementById("status").innerText =
        "Final Jeopardy is only for players with a positive score. Enjoy the show!";

    } else if (msg.type === "final_wager_request") {
      finalWagerMax = msg.max;
      document.getElementById("finalWagerCategory").innerText = msg.category;
      document.getElementById("finalWagerRange").innerText =
        "Wager between $0 and $" + msg.max;
      document.getElementById("finalWagerInput").value = "";
      document.getElementById("finalWagerInput").disabled = false;
      document.getElementById("finalWagerBtn").disabled = false;
      document.getElementById("finalWagerStatus").style.color = "#f87171";
      document.getElementById("finalWagerStatus").innerText = "";
      show("finalWagerScreen");
      startClock("finalWagerClock", msg.seconds, function() {
        submitFinalWager(true);
        document.getElementById("finalWagerInput").disabled = true;
        document.getElementById("finalWagerBtn").disabled = true;
      });

    } else if (msg.type === "final_wager_ack") {
      document.getElementById("finalWagerStatus").style.color = "#4ade80";
      document.getElementById("finalWagerStatus").innerText =
        "Wager locked in: $" + msg.amount + " (you can change it until time runs out)";

    } else if (msg.type === "final_wager_rejected") {
      document.getElementById("finalWagerStatus").style.color = "#f87171";
      document.getElementById("finalWagerStatus").innerText =
        "Wager must be between $0 and $" + msg.max + ".";

    } else if (msg.type === "final_answer_request") {
      document.getElementById("finalAnswerCategory").innerText = msg.category;
      document.getElementById("finalAnswerInput").value = "";
      document.getElementById("finalAnswerInput").disabled = false;
      document.getElementById("finalAnswerBtn").disabled = false;
      document.getElementById("finalAnswerStatus").innerText = "";
      show("finalAnswerScreen");
      startClock("finalAnswerClock", msg.seconds, function() {
        submitFinalAnswer(true);
        document.getElementById("finalAnswerInput").disabled = true;
        document.getElementById("finalAnswerBtn").disabled = true;
      });

    } else if (msg.type === "final_answer_ack") {
      document.getElementById("finalAnswerStatus").style.color = "#4ade80";
      document.getElementById("finalAnswerStatus").innerText =
        "Response sent! You can edit and resend until time runs out.";

    } else if (msg.type === "final_closed") {
      clearInterval(finalTimer);
      show("waitScreen");
      document.getElementById("status").innerText = "Time's up! Eyes on the main screen.";
    }
  };

  ws.onclose = () => setTimeout(connect, 1000);
}

function join() {
  const val = document.getElementById("nameInput").value.trim();
  if (!val) return;
  myName = val;
  localStorage.setItem("jeopardy_name", myName);
  keepScreenAwake();
  if (ws && ws.readyState === WebSocket.OPEN) {
    sendJoin();
  }
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") {
    if (keepAwakeVideo) keepAwakeVideo.pause();
    return;
  }
  if (myName) keepScreenAwake();
});

function buzz() {
  if (!armed || hasBuzzed) return;
  hasBuzzed = true;
  const btn = document.getElementById("buzzBtn");
  btn.className = "pressed";
  btn.innerText = "BUZZED!";
  document.getElementById("buzzStatus").innerText = "Waiting to see if you're first...";
  ws.send(JSON.stringify({type: "buzz"}));
}

function submitWager() {
  const raw = document.getElementById("wagerInput").value;
  const val = parseInt(raw, 10);
  if (isNaN(val)) {
    document.getElementById("wagerStatus").innerText = "Enter a number.";
    return;
  }
  if (val < wagerMin || val > wagerMax) {
    document.getElementById("wagerStatus").innerText =
      "Wager must be between $" + wagerMin + " and $" + wagerMax + ".";
    return;
  }
  ws.send(JSON.stringify({type: "wager", amount: val}));
  document.getElementById("wagerStatus").style.color = "#4ade80";
  document.getElementById("wagerStatus").innerText = "Wager sent -- waiting on the host...";
}

function startClock(elId, seconds, onEnd) {
  clearInterval(finalTimer);
  const endAt = Date.now() + seconds * 1000;
  const el = document.getElementById(elId);
  function tick() {
    const left = Math.max(0, Math.ceil((endAt - Date.now()) / 1000));
    el.innerText = left;
    if (left <= 0) {
      clearInterval(finalTimer);
      onEnd();
    }
  }
  tick();
  finalTimer = setInterval(tick, 200);
}

function submitFinalWager(auto) {
  const status = document.getElementById("finalWagerStatus");
  const raw = document.getElementById("finalWagerInput").value;
  if (raw === "") {
    if (!auto) { status.style.color = "#f87171"; status.innerText = "Enter a number."; }
    return;
  }
  const val = parseInt(raw, 10);
  if (isNaN(val) || val < 0 || val > finalWagerMax) {
    if (!auto) {
      status.style.color = "#f87171";
      status.innerText = "Wager must be between $0 and $" + finalWagerMax + ".";
    }
    return;
  }
  ws.send(JSON.stringify({type: "final_wager", amount: val}));
}

function submitFinalAnswer(auto) {
  const status = document.getElementById("finalAnswerStatus");
  const txt = document.getElementById("finalAnswerInput").value;
  if (txt.trim() === "") {
    if (!auto) { status.style.color = "#f87171"; status.innerText = "Type your response first."; }
    return;
  }
  ws.send(JSON.stringify({type: "final_answer", text: txt}));
}

function submitAdminPassword() {
  const pw = document.getElementById("adminPassword").value;
  if (!pw) return;
  ws.send(JSON.stringify({type: "admin_auth", password: pw}));
}

function changeName() {
  localStorage.removeItem("jeopardy_name");
  localStorage.removeItem("jeopardy_admin_token");
  location.reload();
}

function renderAdmin(s) {
  show("adminScreen");
  if (!s.active) {
    document.getElementById("adminCategory").innerText = "Between clues";
    document.getElementById("adminStatus").innerText = "Waiting for the next clue...";
    document.getElementById("adminQuestion").innerText = "";
    document.getElementById("adminAnswer").innerText = "";
    return;
  }
  document.getElementById("adminCategory").innerText =
    (s.daily_double ? "DAILY DOUBLE - " : "") + s.category +
    (s.value !== null && s.value !== undefined ? " - $" + s.value : "");
  document.getElementById("adminStatus").innerText = s.status;
  document.getElementById("adminQuestion").innerText = s.question;
  document.getElementById("adminAnswer").innerText = s.answer;
}

connect();
</script>
</body>
</html>
"""


class BuzzerServer(QObject):

    # Signals -> always safe to connect to slots on the GUI thread; Qt
    # marshals these across threads automatically.
    player_joined = Signal(str, str)        # client_id, name
    player_left = Signal(str)               # client_id
    buzz_order_changed = Signal(list)       # [(client_id, name), ...] oldest buzz first
    wager_submitted = Signal(str, int)      # client_id, amount

    def __init__(self, admin_password=""):
        super().__init__()

        self.admin_password = admin_password   # empty string disables admin login

        self.players = {}          # client_id -> {"name": str, "ws": WebSocket or None}
        self.armed = False
        self.buzz_log = []         # [(timestamp, client_id), ...] since last arm()
        self.excluded = set()      # client_ids who already answered wrong this clue

        self.wager_client = None
        self.wager_min = 0
        self.wager_max = 0

        self.admins = {}           # client_id -> WebSocket (logged-in host phones)
        self.admin_tokens = set()  # tokens handed out after a successful login
        self.admin_state = {"type": "admin_state", "active": False}

        # Final Jeopardy
        self.final_phase = None        # None | "wager" | "answer" | "closed"
        self.final_category = ""
        self.final_ends_at = 0.0
        self.final_max = {}            # client_id -> max wager (eligible players)
        self.final_wagers = {}         # client_id -> amount
        self.final_answers = {}        # client_id -> text

        self._loop = None

        self.app = FastAPI()
        self._setup_routes()

    # ------------------------------------------------------------------
    # FastAPI routes
    # ------------------------------------------------------------------

    def _setup_routes(self):

        app = self.app

        @app.get("/")
        async def index():
            return HTMLResponse(JOIN_PAGE)

        @app.websocket("/ws")
        async def ws_endpoint(websocket: WebSocket):

            await websocket.accept()

            client_id = None           # set once joined as a player
            admin_id = None            # set once logged in as the host
            pending_admin_id = None    # joined as "admin", password not checked yet

            try:
                while True:

                    raw = await websocket.receive_text()
                    msg = json.loads(raw)
                    msg_type = msg.get("type")

                    if msg_type == "join":

                        cid = (msg.get("client_id") or str(uuid.uuid4()))[:40]
                        name = (msg.get("name") or "Player").strip()[:20] or "Player"

                        if name.lower() == "admin":

                            # The host phone is never a player. It needs a
                            # password (or a token from an earlier login).
                            token = msg.get("admin_token")

                            if token and token in self.admin_tokens:
                                admin_id = cid
                                await self._admin_granted(websocket, admin_id, token)
                            else:
                                pending_admin_id = cid
                                await websocket.send_text(json.dumps({
                                    "type": "admin_password_required",
                                }))

                        else:

                            client_id = cid

                            previous = self.players.get(client_id)
                            changed = previous is None or previous["name"] != name

                            self.players[client_id] = {
                                "name": name,
                                "ws": websocket,
                            }

                            if changed:
                                self.player_joined.emit(client_id, name)

                            await websocket.send_text(json.dumps({
                                "type": "joined",
                                "id": client_id,
                                "name": name,
                            }))

                            # A phone that reconnects mid-Final-Jeopardy
                            # (e.g. after its screen slept) picks back up.
                            for extra in self._final_state_messages(client_id):
                                await websocket.send_text(json.dumps(extra))

                    elif msg_type == "admin_auth" and pending_admin_id:

                        if self._password_ok(msg.get("password")):

                            admin_id = pending_admin_id
                            pending_admin_id = None

                            token = uuid.uuid4().hex
                            self.admin_tokens.add(token)

                            await self._admin_granted(websocket, admin_id, token)

                        else:

                            await websocket.send_text(json.dumps({
                                "type": "admin_rejected",
                            }))

                    elif msg_type == "buzz" and client_id:

                        self._handle_buzz(client_id)

                    elif msg_type == "wager" and client_id:

                        self._handle_wager(client_id, msg.get("amount"))

                    elif msg_type == "final_wager" and client_id:

                        self._handle_final_wager(client_id, msg.get("amount"))

                    elif msg_type == "final_answer" and client_id:

                        self._handle_final_answer(client_id, msg.get("text"))

            except WebSocketDisconnect:
                pass

            finally:
                if client_id and client_id in self.players:
                    self.players[client_id]["ws"] = None

                if admin_id and self.admins.get(admin_id) is websocket:
                    del self.admins[admin_id]

    def _password_ok(self, attempt):

        if not self.admin_password or not isinstance(attempt, str):
            return False

        return hmac.compare_digest(
            attempt.encode("utf-8"),
            self.admin_password.encode("utf-8"),
        )

    async def _admin_granted(self, websocket, admin_id, token):

        # If this phone had already registered as a player (say it joined
        # before switching its name to "admin"), it's the host, not a
        # contestant -- take it off the roster.
        if admin_id in self.players:
            del self.players[admin_id]
            self.player_left.emit(admin_id)

        self.admins[admin_id] = websocket

        await websocket.send_text(json.dumps({
            "type": "admin_ok",
            "token": token,
        }))

        await websocket.send_text(json.dumps(self.admin_state))

    def _handle_buzz(self, client_id):

        if not self.armed:
            return

        if client_id in self.excluded:
            return

        if any(cid == client_id for _, cid in self.buzz_log):
            return

        self.buzz_log.append((time.monotonic(), client_id))

        self._emit_queue()

    def _emit_queue(self):

        ordered = sorted(self.buzz_log, key=lambda entry: entry[0])

        queue = [
            (cid, self.players[cid]["name"])
            for _, cid in ordered
            if cid in self.players and cid not in self.excluded
        ]

        self.buzz_order_changed.emit(queue)

    def _handle_wager(self, client_id, raw_amount):

        if client_id != self.wager_client:
            return

        try:
            amount = int(raw_amount)
        except (TypeError, ValueError):
            self._send_to(client_id, {
                "type": "wager_rejected",
                "min": self.wager_min,
                "max": self.wager_max,
            })
            return

        if amount < self.wager_min or amount > self.wager_max:
            self._send_to(client_id, {
                "type": "wager_rejected",
                "min": self.wager_min,
                "max": self.wager_max,
            })
            return

        self.wager_client = None

        self.wager_submitted.emit(client_id, amount)

    # ------------------------------------------------------------------
    # Called from the GUI thread
    # ------------------------------------------------------------------

    def arm(self):

        self.armed = True
        self.buzz_log = []
        self.excluded = set()

        self._broadcast({"type": "armed"})

    def disarm(self):

        self.armed = False

        self._broadcast({"type": "disarmed"})

    def exclude(self, client_id):

        self.excluded.add(client_id)

        self._send_to(client_id, {"type": "excluded"})

        self._emit_queue()

    def request_wager(self, client_id, min_amount, max_amount, category):
        """Ask one player's phone to submit a Daily Double wager between
        min_amount and max_amount (inclusive). Everyone else is told who
        has the Daily Double instead of being armed to buzz."""

        self.wager_client = client_id
        self.wager_min = min_amount
        self.wager_max = max_amount

        self._send_to(client_id, {
            "type": "wager_request",
            "min": min_amount,
            "max": max_amount,
            "category": category,
        })

        name = self.player_name(client_id)

        for other_id in list(self.players.keys()):
            if other_id != client_id:
                self._send_to(other_id, {
                    "type": "daily_double_wait",
                    "chooser": name,
                })

    def notify_wager_locked(self, client_id, amount):

        self._send_to(client_id, {
            "type": "wager_locked",
            "amount": amount,
        })

    # ------------------------------------------------------------------
    # Final Jeopardy
    # ------------------------------------------------------------------

    FINAL_GRACE = 3.0   # seconds of slack after a deadline for slow phones

    def final_begin_wagers(self, max_by_player, category, seconds):
        """Ask every eligible phone for a wager (0..their max); everyone
        else is told they're sitting this one out."""

        self.final_phase = "wager"
        self.final_category = category
        self.final_max = dict(max_by_player)
        self.final_wagers = {}
        self.final_answers = {}
        self.final_ends_at = time.monotonic() + seconds

        for client_id in list(self.players.keys()):

            if client_id in self.final_max:
                self._send_to(client_id, {
                    "type": "final_wager_request",
                    "category": category,
                    "max": self.final_max[client_id],
                    "seconds": seconds,
                })
            else:
                self._send_to(client_id, {"type": "final_ineligible"})

    def final_begin_answers(self, category, seconds):

        self.final_phase = "answer"
        self.final_ends_at = time.monotonic() + seconds

        for client_id in self.final_max:
            self._send_to(client_id, {
                "type": "final_answer_request",
                "category": category,
                "seconds": seconds,
            })

    def final_close(self):

        self.final_phase = "closed"

        self._broadcast({"type": "final_closed"})

    def _final_open(self, client_id, phase):

        return (
            self.final_phase == phase
            and client_id in self.final_max
            and time.monotonic() <= self.final_ends_at + self.FINAL_GRACE
        )

    def _handle_final_wager(self, client_id, raw_amount):

        if not self._final_open(client_id, "wager"):
            return

        try:
            amount = int(raw_amount)
        except (TypeError, ValueError):
            amount = -1

        if amount < 0 or amount > self.final_max[client_id]:
            self._send_to(client_id, {
                "type": "final_wager_rejected",
                "max": self.final_max[client_id],
            })
            return

        # The latest valid wager wins until time runs out.
        self.final_wagers[client_id] = amount

        self._send_to(client_id, {"type": "final_wager_ack", "amount": amount})

    def _handle_final_answer(self, client_id, text):

        if not self._final_open(client_id, "answer"):
            return

        self.final_answers[client_id] = str(text or "").strip()[:200]

        self._send_to(client_id, {"type": "final_answer_ack"})

    def _final_state_messages(self, client_id):
        """What a (re)connecting phone needs to rejoin a Final Jeopardy
        phase that's already underway."""

        if self.final_phase not in ("wager", "answer"):
            return []

        if client_id not in self.final_max:
            return [{"type": "final_ineligible"}]

        remaining = self.final_ends_at - time.monotonic()

        if remaining <= 0:
            return []

        if self.final_phase == "wager":

            messages = [{
                "type": "final_wager_request",
                "category": self.final_category,
                "max": self.final_max[client_id],
                "seconds": remaining,
            }]

            if client_id in self.final_wagers:
                messages.append({
                    "type": "final_wager_ack",
                    "amount": self.final_wagers[client_id],
                })

            return messages

        return [{
            "type": "final_answer_request",
            "category": self.final_category,
            "seconds": remaining,
        }]

    def set_admin_state(self, state):
        """Remember the current clue for the host phone and push it to any
        logged-in admin devices. Called from the GUI thread."""

        self.admin_state = state

        if self._loop is None:
            return

        data = json.dumps(state)

        for ws in list(self.admins.values()):
            asyncio.run_coroutine_threadsafe(
                self._safe_send(ws, data),
                self._loop,
            )

    def player_name(self, client_id):

        info = self.players.get(client_id)

        return info["name"] if info else "Unknown"

    def _broadcast(self, message):

        for client_id in list(self.players.keys()):
            self._send_to(client_id, message)

    def _send_to(self, client_id, message):

        if self._loop is None:
            return

        info = self.players.get(client_id)

        if not info or info["ws"] is None:
            return

        data = json.dumps(message)

        asyncio.run_coroutine_threadsafe(
            self._safe_send(info["ws"], data),
            self._loop,
        )

    async def _safe_send(self, ws, data):

        try:
            await ws.send_text(data)
        except Exception:
            pass

    def start(self):

        thread = threading.Thread(target=self._run, daemon=True)
        thread.start()

    def _run(self):

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop

        config = uvicorn.Config(
            self.app,
            host="0.0.0.0",
            port=PORT,
            log_level="warning",
        )

        server = uvicorn.Server(config)

        loop.run_until_complete(server.serve())

    def join_url(self):

        return f"http://{get_local_ip()}:{PORT}/"

    def make_qr_pixmap(self, box_size=8):

        img = qrcode.make(self.join_url(), box_size=box_size)

        buf = io.BytesIO()
        img.save(buf, format="PNG")

        pixmap = QPixmap()
        pixmap.loadFromData(buf.getvalue(), "PNG")

        return pixmap
