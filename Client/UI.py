
import asyncio
import json
import time
import webbrowser

import aiohttp
from aiohttp import web, WSMsgType


# ==========================================
# CONFIGURATION
# ==========================================

ESP_URL = "ws://192.168.4.1:80/ws"

UI_HOST = "127.0.0.1"
UI_PORT = 8000

esp = None
uis = set()


# ==========================================
# HTML INTERFACE
# ==========================================

HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">

    <title>ESP32 Car Controller</title>

    <style>
        body {
            font-family: Arial, sans-serif;
            max-width: 500px;
            margin: 30px auto;
            padding: 15px;
        }

        h2 {
            text-align: center;
        }

        .status {
            padding: 12px;
            background: #eee;
            border-radius: 6px;
            margin-bottom: 20px;
        }

        .controls {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 10px;
        }

        button {
            padding: 20px 5px;
            font-size: 16px;
            cursor: pointer;
        }

        .stop {
            background: #e74c3c;
            color: white;
            border: none;
        }

        #log {
            background: #111;
            color: #0f0;
            padding: 12px;
            height: 180px;
            overflow-y: auto;
            white-space: pre-wrap;
            margin-top: 20px;
        }
    </style>
</head>

<body>

    <h2>ESP32 CAR</h2>

    <div class="status">
        <div>Giao diện: <span id="uiStatus">Đang kết nối...</span></div>
        <div>ESP32: <span id="espStatus">Chưa kết nối</span></div>
    </div>

    <div class="controls">
        <div></div>
        <button onclick="sendCommand('len')">LÊN</button>
        <div></div>

        <button onclick="sendCommand('trai')">TRÁI</button>
        <button class="stop" onclick="sendCommand('dung')">DỪNG</button>
        <button onclick="sendCommand('phai')">PHẢI</button>

        <div></div>
        <button onclick="sendCommand('xuong')">XUỐNG</button>
        <div></div>
    </div>

    <pre id="log"></pre>

<script>
    const logElement = document.getElementById("log");
    const uiStatus = document.getElementById("uiStatus");
    const espStatus = document.getElementById("espStatus");

    let ws = null;

    function addLog(message) {
        const time = new Date().toLocaleTimeString();

        logElement.textContent +=
            "[" + time + "] " + message + "\\n";

        logElement.scrollTop = logElement.scrollHeight;
    }

    function connectUI() {
        ws = new WebSocket(
            "ws://" + location.host + "/ws/ui"
        );

        ws.onopen = () => {
            uiStatus.textContent = "Đã kết nối";
            addLog("Đã kết nối giao diện");
        };

        ws.onmessage = (event) => {
            try {
                const data = JSON.parse(event.data);

                if (data.status) {
                    addLog(data.status);

                    if (data.status.includes("ESP32 da ket noi")) {
                        espStatus.textContent = "Đã kết nối";
                    }

                    if (data.status.includes("ESP32 mat ket noi")) {
                        espStatus.textContent = "Mất kết nối";
                    }
                }

            } catch (error) {
                addLog("Lỗi dữ liệu: " + event.data);
            }
        };

        ws.onclose = () => {
            uiStatus.textContent = "Mất kết nối";
            addLog("Mất kết nối giao diện");

            setTimeout(connectUI, 2000);
        };

        ws.onerror = () => {
            addLog("Lỗi WebSocket giao diện");
        };
    }

    function sendCommand(command) {
        if (!ws || ws.readyState !== WebSocket.OPEN) {
            addLog("Giao diện chưa kết nối");
            return;
        }

        const data = {
            cmd: command
        };

        ws.send(JSON.stringify(data));

        addLog("Gửi lệnh: " + command);
    }

    connectUI();
</script>

</body>
</html>
"""


# ==========================================
# LOGGING
# ==========================================

def log(*args):
    print(
        time.strftime("[%H:%M:%S]"),
        *args,
        flush=True
    )


# ==========================================
# BROADCAST TO BROWSER CLIENTS
# ==========================================

async def broadcast(data):
    disconnected = []

    for ws in list(uis):
        try:
            await ws.send_json(data)

        except Exception:
            disconnected.append(ws)

    for ws in disconnected:
        uis.discard(ws)


# ==========================================
# HTTP PAGE
# ==========================================

async def index(request):
    return web.Response(
        text=HTML,
        content_type="text/html"
    )


# ==========================================
# BROWSER WEBSOCKET
# ==========================================

async def ws_ui(request):
    ws = web.WebSocketResponse(
        heartbeat=20
    )

    await ws.prepare(request)

    uis.add(ws)

    log("UI CONNECTED | TOTAL:", len(uis))

    await ws.send_json({
        "status": "Đã kết nối máy tính"
    })

    if esp is not None and not esp.closed:
        await ws.send_json({
            "status": "ESP32 da ket noi"
        })
    else:
        await ws.send_json({
            "status": "ESP32 chua ket noi"
        })

    try:
        async for msg in ws:

            if msg.type == WSMsgType.TEXT:
                log("UI ->", msg.data)

                if esp is None or esp.closed:
                    await ws.send_json({
                        "status": "ESP32 chưa kết nối"
                    })
                    continue

                try:
                    await esp.send_str(msg.data)

                except Exception as e:
                    log("SEND ESP32 ERROR:", repr(e))

                    await ws.send_json({
                        "status": "Không gửi được lệnh tới ESP32"
                    })

            elif msg.type == WSMsgType.ERROR:
                log("UI WEBSOCKET ERROR:", ws.exception())
                break

    finally:
        uis.discard(ws)

        log("UI DISCONNECTED | TOTAL:", len(uis))

    return ws


# ==========================================
# CONNECT TO ESP32
# ==========================================

async def esp_loop():
    global esp

    timeout = aiohttp.ClientTimeout(
        total=None,
        sock_connect=5
    )

    async with aiohttp.ClientSession(
        timeout=timeout
    ) as session:

        while True:
            connected = False

            try:
                log("CONNECTING TO ESP32:", ESP_URL)

                async with session.ws_connect(
                    ESP_URL,
                    heartbeat=15,
                    receive_timeout=None,
                    max_msg_size=1024
                ) as ws:

                    esp = ws
                    connected = True

                    log("ESP32 CONNECTED")

                    await broadcast({
                        "status": "ESP32 da ket noi"
                    })

                    async for msg in ws:

                        if msg.type == WSMsgType.TEXT:
                            log("ESP32 ->", msg.data)

                            try:
                                data = json.loads(msg.data)
                                await broadcast(data)

                            except Exception as e:
                                log("INVALID ESP32 JSON:", repr(e))

                        elif msg.type == WSMsgType.ERROR:
                            log("ESP32 WEBSOCKET ERROR:", ws.exception())
                            break

                        elif msg.type in (
                            WSMsgType.CLOSED,
                            WSMsgType.CLOSE
                        ):
                            break

            except Exception as e:
                log("ESP32 CONNECTION ERROR:", repr(e))

            finally:
                esp = None

            if connected:
                log("ESP32 DISCONNECTED")

                await broadcast({
                    "status": "ESP32 mat ket noi"
                })

            await asyncio.sleep(2)


# ==========================================
# BACKGROUND TASKS
# ==========================================

async def background(app):

    async def status_loop():
        while True:
            connected = (
                esp is not None
                and not esp.closed
            )

            log(
                "STATUS | ESP32:",
                connected,
                "| UI CLIENTS:",
                len(uis)
            )

            await asyncio.sleep(5)

    tasks = [
        asyncio.create_task(esp_loop()),
        asyncio.create_task(status_loop())
    ]

    asyncio.get_running_loop().call_later(
        1,
        webbrowser.open,
        "http://127.0.0.1:8000"
    )

    yield

    for task in tasks:
        task.cancel()

    await asyncio.gather(
        *tasks,
        return_exceptions=True
    )


# ==========================================
# APPLICATION
# ==========================================

app = web.Application()

app.add_routes([
    web.get("/", index),
    web.get("/ws/ui", ws_ui)
])

app.cleanup_ctx.append(background)


if __name__ == "__main__":
    log("STARTING ESP32 CAR UI")

    web.run_app(
        app,
        host=UI_HOST,
        port=UI_PORT
    )
