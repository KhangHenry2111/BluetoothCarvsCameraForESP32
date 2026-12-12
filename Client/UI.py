import asyncio
import json
import os
import re
import subprocess
import time
import webbrowser

import aiohttp
from aiohttp import web, WSMsgType


# ==========================================
# CONFIGURATION
# ==========================================

ESP_URL = "ws://192.168.4.1:80/ws"
ESP_SENSOR_HTTP_URL = "http://192.168.4.1/sensor"

# Địa chỉ camera ESP32-S3-CAM (IP tĩnh .10)
CAMERA_URL = "ws://192.168.4.10/ws"
CAMERA_MJPEG_URL = "http://192.168.4.10:81/stream"

UI_HOST = "127.0.0.1"
UI_PORT = 8000

# Đặt None để tắt ping/pong phía PC
ESP_HEARTBEAT = 15
ESP_MAX_MSG_SIZE = 64 * 1024

# Gửi lại lệnh đang giữ mỗi KEEPALIVE_S giây (ESP32 tự dừng nếu 1s không nhận lệnh)
KEEPALIVE_S = 0.3

# Tần suất hỏi dữ liệu 2 cảm biến siêu âm từ ESP32-CAR (giây)
SENSOR_POLL_S = 0.3

# Tay cầm: hysteresis + giới hạn tần suất đổi lệnh
ON_THRESHOLD = 0.6      # đẩy cần quá mức này mới bắt đầu chạy
OFF_THRESHOLD = 0.4     # trả cần dưới mức này mới dừng (tăng nếu cần bị drift)
MIN_INTERVAL = 0.12     # giây, giữa hai lệnh đổi hướng (lệnh "dung" luôn gửi ngay)

VALID_COMMANDS = {"len", "xuong", "trai", "phai", "dung"}

esp = None
esp_send_lock = None
uis = set()
controller_status = "Chưa kết nối"
controller_last_command = None

active_cmd = "dung"     # lệnh cuối đã gửi tới ESP32 (từ giao diện hoặc tay cầm)
last_send = 0.0

latest_sensor = None
latest_rssi = None
last_sensor_rx = 0.0
last_logged_level = None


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
        :root {
            --bg: #0a0a0c;
            --surface: #15171c;
            --surface-2: #1c1f26;
            --line: rgba(245, 183, 43, 0.22);
            --line-strong: rgba(245, 183, 43, 0.6);
            --text: #f3e9d2;
            --muted: #a8987a;
            --accent: #ffc83d;
            --accent-dark: #d9961a;
            --ok: #8fe06a;
            --bad: #ff5a4d;
            --warn: #ffc83d;
            --glow: 0 0 14px rgba(245, 183, 43, 0.35);
            --shadow: 0 10px 28px rgba(0, 0, 0, 0.6), 0 0 16px rgba(245, 183, 43, 0.12), inset 0 1px 0 rgba(255, 220, 140, 0.07);
            --head: Oswald, "Bebas Neue", "Arial Narrow", "Roboto Condensed", Impact, sans-serif;
            --mono: Consolas, "SF Mono", Menlo, "Courier New", monospace;
        }

        * {
            box-sizing: border-box;
        }

        body {
            margin: 0;
            padding: 16px 20px;
            min-height: 100vh;
            background:
                linear-gradient(112deg, transparent 12%, rgba(255, 190, 70, 0.10) 22%, transparent 34%),
                linear-gradient(118deg, transparent 30%, rgba(255, 190, 70, 0.07) 38%, transparent 48%),
                radial-gradient(900px 560px at 18% -8%, rgba(255, 180, 50, 0.30), transparent 62%),
                radial-gradient(800px 500px at 100% 100%, rgba(217, 150, 26, 0.14), transparent 60%),
                linear-gradient(180deg, #17181d 0%, #0e0f12 55%, #060607 100%);
            background-attachment: fixed;
            color: var(--text);
            font-family: "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif;
            font-size: 14px;
        }

        /* ===== TIÊU ĐỀ ===== */
        h2 {
            width: fit-content;
            margin: 0 auto 16px;
            padding: 6px 30px;
            text-align: center;
            font-family: var(--head);
            font-size: 18px;
            font-weight: 700;
            letter-spacing: 0.2em;
            text-transform: uppercase;
            color: var(--accent);
            text-shadow: 0 0 12px rgba(255, 200, 61, 0.65);
            background: rgba(10, 10, 12, 0.7);
            border: 1.5px solid var(--line-strong);
            border-radius: 8px;
            box-shadow: var(--glow), inset 0 0 14px rgba(245, 183, 43, 0.1);
        }

        /* ===== BỐ CỤC 3 CỘT ===== */
        .layout {
            display: grid;
            grid-template-columns: 300px 1fr 360px;
            gap: 18px;
            height: calc(100vh - 92px);
            min-height: 560px;
        }

        .col {
            display: flex;
            flex-direction: column;
            min-width: 0;
            min-height: 0;
        }

        .panel {
            background: linear-gradient(165deg, rgba(30, 32, 40, 0.95), rgba(14, 15, 19, 0.97));
            border: 1.5px solid var(--line-strong);
            border-radius: 12px;
            box-shadow: var(--shadow);
            overflow: hidden;
        }

        .panel-head {
            display: flex;
            align-items: center;
            justify-content: space-between;
            padding: 11px 16px;
            border-bottom: 1px solid var(--line);
            font-family: var(--head);
            font-size: 14px;
            font-weight: 600;
            letter-spacing: 0.14em;
            text-transform: uppercase;
            color: var(--accent);
            text-shadow: 0 0 10px rgba(255, 200, 61, 0.45);
        }

        .panel-head > span:first-child {
            flex: 1;
        }

        .panel-head > span:last-child:not(:first-child) {
            font-family: "Segoe UI", system-ui, sans-serif;
            font-size: 11px;
            font-weight: 400;
            letter-spacing: 0.04em;
            text-transform: none;
            color: var(--muted);
            text-shadow: none;
        }

        .row {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 12px;
            padding: 10px 16px;
            border-bottom: 1px solid var(--line);
        }

        .row:last-child {
            border-bottom: none;
        }

        .row > span:first-child {
            color: var(--muted);
        }

        .row > span:last-child {
            text-align: right;
            word-break: break-word;
            font-variant-numeric: tabular-nums;
        }

        .badge {
            display: inline-flex;
            align-items: center;
            gap: 8px;
            font-size: 13px;
            color: var(--muted);
        }

        .badge::before {
            content: "";
            flex: none;
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background: var(--warn);
            box-shadow: 0 0 8px var(--warn);
        }

        .badge[data-state="ok"] {
            color: var(--text);
        }

        .badge[data-state="ok"]::before {
            background: var(--ok);
            box-shadow: 0 0 8px var(--ok);
        }

        .badge[data-state="bad"] {
            color: var(--text);
        }

        .badge[data-state="bad"]::before {
            background: var(--bad);
            box-shadow: 0 0 8px var(--bad);
        }

        /* ===== CỘT TRÁI: dashboard ===== */
        .dashboard {
            flex: 1;
            min-height: 0;
            overflow-y: auto;
        }

        .cmd {
            margin: 14px;
            padding: 14px 0;
            text-align: center;
            font-family: var(--head);
            font-size: 32px;
            font-weight: 700;
            letter-spacing: 0.16em;
            text-transform: uppercase;
            color: var(--accent);
            text-shadow: 0 0 16px rgba(255, 200, 61, 0.7);
            background: linear-gradient(160deg, #0c0c0f, #17140c);
            border: 1.5px solid var(--line-strong);
            border-radius: 10px;
            box-shadow: var(--glow), inset 0 0 22px rgba(245, 183, 43, 0.1);
        }

        .cmd[data-state="stop"] {
            color: var(--bad);
            text-shadow: 0 0 16px rgba(255, 90, 77, 0.6);
            border-color: rgba(255, 90, 77, 0.55);
            box-shadow: 0 0 14px rgba(255, 90, 77, 0.25), inset 0 0 22px rgba(255, 90, 77, 0.08);
        }

        .section-title {
            padding: 14px 16px 6px;
            font-family: var(--head);
            font-size: 13px;
            font-weight: 600;
            letter-spacing: 0.14em;
            text-transform: uppercase;
            color: var(--accent);
            border-top: 1px solid var(--line);
            margin-top: 6px;
        }

        .muted {
            padding: 4px 16px 14px;
            color: var(--muted);
            font-size: 13px;
        }

        /* ===== CỘT GIỮA: camera + nút điều khiển ===== */
        .center {
            align-items: center;
        }

        .camera {
            position: relative;
            width: 100%;
            max-width: 720px;
            aspect-ratio: 4 / 3;
            background: #000;
            border: 1.5px solid var(--line-strong);
            border-radius: 12px;
            box-shadow: var(--shadow);
            overflow: hidden;
        }

        .camera img,
        .camera canvas {
            width: 100%;
            height: 100%;
            object-fit: contain;
            display: block;
        }

        .camera .tag {
            position: absolute;
            top: 12px;
            left: 12px;
            z-index: 3;
            padding: 3px 12px;
            border-radius: 6px;
            font-family: var(--head);
            font-size: 12px;
            font-weight: 600;
            letter-spacing: 0.14em;
            color: var(--muted);
            background: rgba(8, 8, 10, 0.85);
            border: 1px solid var(--line);
        }

        .camera .tag[data-state="live"] {
            color: var(--accent);
            border-color: var(--line-strong);
            text-shadow: 0 0 8px rgba(255, 200, 61, 0.6);
            box-shadow: var(--glow);
        }

        .cam-bar {
            position: absolute;
            top: 10px;
            right: 10px;
            z-index: 3;
            display: flex;
            gap: 6px;
            opacity: 0.82;
            transition: opacity 0.15s;
        }

        .camera:hover .cam-bar {
            opacity: 1;
        }

        .cam-bar button {
            padding: 4px 8px;
            border-radius: 6px;
            border: 1px solid var(--line);
            background: rgba(8, 8, 10, 0.86);
            color: var(--text);
            font-family: var(--mono);
            font-size: 11px;
            cursor: pointer;
        }

        .cam-bar button:hover {
            border-color: var(--accent);
            color: var(--accent);
        }

        .cam-bar button.active {
            border-color: var(--accent);
            color: var(--accent);
            box-shadow: var(--glow);
        }

        .camera .overlay {
            position: absolute;
            inset: 0;
            z-index: 2;
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 10px;
            text-align: center;
            color: var(--muted);
            background:
                radial-gradient(circle at 50% 35%, rgba(255, 180, 50, 0.16), transparent 62%),
                #060607;
        }

        .controls {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 12px;
            width: 100%;
            max-width: 400px;
            margin-top: 20px;
        }

        .controls button {
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            gap: 6px;
            padding: 14px 4px;
            font-family: var(--head);
            font-size: 14px;
            font-weight: 600;
            letter-spacing: 0.14em;
            color: var(--accent);
            background: linear-gradient(165deg, #1d1f27, #0f1013);
            border: 1.5px solid var(--line-strong);
            border-radius: 10px;
            box-shadow: 0 8px 18px rgba(0, 0, 0, 0.6), inset 0 1px 0 rgba(255, 220, 140, 0.08);
            cursor: pointer;
            touch-action: none;
            user-select: none;
            -webkit-user-select: none;
            transition: background 0.15s, border-color 0.15s, box-shadow 0.15s, color 0.15s, transform 0.1s;
        }

        .controls button svg {
            width: 18px;
            height: 18px;
            fill: currentColor;
            filter: drop-shadow(0 0 5px rgba(255, 200, 61, 0.6));
        }

        .controls button:hover {
            border-color: var(--accent);
            box-shadow: 0 8px 18px rgba(0, 0, 0, 0.6), 0 0 18px rgba(245, 183, 43, 0.4);
        }

        .controls button:active,
        .controls button.active {
            background: linear-gradient(165deg, #ffd45a, #d9961a);
            border-color: #ffe08a;
            color: #1a1204;
            box-shadow: 0 0 26px rgba(255, 190, 50, 0.65), inset 0 1px 0 rgba(255, 255, 255, 0.4);
            transform: translateY(1px);
        }

        .controls button:active svg,
        .controls button.active svg {
            filter: none;
        }

        .controls button.stop {
            background: linear-gradient(165deg, #2a1411, #140908);
            border-color: rgba(255, 90, 77, 0.55);
            color: #ff8a7d;
        }

        .controls button.stop svg {
            filter: drop-shadow(0 0 5px rgba(255, 90, 77, 0.6));
        }

        .controls button.stop:hover {
            border-color: var(--bad);
            box-shadow: 0 8px 18px rgba(0, 0, 0, 0.6), 0 0 18px rgba(255, 90, 77, 0.4);
        }

        .controls button.stop:active,
        .controls button.stop.active {
            background: linear-gradient(165deg, #ff7a6b, #d63a2c);
            border-color: #ffb0a6;
            color: #fff;
            box-shadow: 0 0 26px rgba(255, 90, 77, 0.65), inset 0 1px 0 rgba(255, 255, 255, 0.3);
        }

        /* ===== CỘT PHẢI: cảm biến + biểu đồ ===== */
        .chart-panel {
            flex: 1;
            min-height: 0;
            display: flex;
            flex-direction: column;
        }

        .charts {
            flex: 1;
            min-height: 0;
            overflow-y: auto;
            padding: 14px;
            display: flex;
            flex-direction: column;
            gap: 14px;
        }

        .sensor-live {
            flex: none;
            background: linear-gradient(165deg, #0d0e11, #08080a);
            border: 1px solid var(--line-strong);
            border-radius: 10px;
            padding: 10px 12px;
        }

        .sensor-grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 10px;
            margin-bottom: 8px;
        }

        .sensor-box {
            background: rgba(255, 200, 61, 0.04);
            border: 1px solid var(--line);
            border-radius: 8px;
            padding: 8px 10px;
        }

        .sensor-lbl {
            font-size: 11px;
            color: var(--muted);
            text-transform: uppercase;
            letter-spacing: 0.06em;
        }

        .sensor-val {
            font-family: var(--mono);
            font-size: 20px;
            font-weight: 700;
            color: var(--accent);
            margin-top: 2px;
        }

        .sensor-val.rear {
            color: #ff7a3d;
        }

        .sensor-foot {
            display: flex;
            align-items: center;
            gap: 8px;
            font-size: 12px;
            color: var(--muted);
        }

        .sensor-pill {
            flex: none;
            padding: 2px 8px;
            border-radius: 999px;
            font-family: var(--head);
            font-size: 11px;
            letter-spacing: 0.08em;
            background: rgba(255, 200, 61, 0.14);
            color: var(--warn);
            border: 1px solid var(--line-strong);
        }

        .sensor-pill[data-level="ok"] {
            background: rgba(143, 224, 106, 0.14);
            color: var(--ok);
            border-color: rgba(143, 224, 106, 0.5);
        }

        .sensor-pill[data-level="bad"] {
            background: rgba(255, 90, 77, 0.16);
            color: var(--bad);
            border-color: rgba(255, 90, 77, 0.6);
        }

        .chart-card {
            flex: none;
            background: linear-gradient(165deg, #0d0e11, #08080a);
            border: 1px solid var(--line);
            border-radius: 10px;
            box-shadow: inset 0 0 18px rgba(245, 183, 43, 0.04);
        }

        .chart-head {
            display: flex;
            justify-content: space-between;
            align-items: baseline;
            gap: 8px;
            padding: 9px 12px 0;
            font-size: 12px;
            color: var(--muted);
        }

        .chart-head > span:first-child {
            font-family: var(--head);
            font-size: 13px;
            letter-spacing: 0.06em;
            color: var(--text);
        }

        .chart-head .val {
            font-family: var(--mono);
            color: var(--text);
        }

        .chart-canvas {
            display: block;
            width: 100%;
            height: 130px;
        }

        .chart-canvas.tall {
            height: 170px;
        }

        .legend {
            display: flex;
            gap: 10px;
            font-family: var(--mono);
        }

        .legend b {
            font-weight: 400;
        }

        ::-webkit-scrollbar {
            width: 8px;
        }

        ::-webkit-scrollbar-track {
            background: transparent;
        }

        ::-webkit-scrollbar-thumb {
            background: rgba(245, 183, 43, 0.28);
            border-radius: 4px;
        }

        ::-webkit-scrollbar-thumb:hover {
            background: rgba(245, 183, 43, 0.55);
        }

        @media (max-width: 1000px) {
            .layout {
                grid-template-columns: 1fr;
                height: auto;
            }

            .dashboard,
            .chart-panel,
            .charts {
                flex: none;
            }
        }
    </style>
</head>

<body>

    <h2>ESP32 CAR</h2>

    <div class="layout">

        <!-- ===== TRÁI: dashboard ===== -->
        <div class="col left">
            <div class="panel dashboard">
                <div class="panel-head">Dashboard</div>

                <div class="cmd" id="dashCmd" data-state="stop">dung</div>

                <div class="row"><span>Nguồn lệnh</span><span id="dashSource">-</span></div>
                <div class="row"><span>Số lệnh đã gửi</span><span id="dashCount">0</span></div>
                <div class="row"><span>Lệnh gần nhất</span><span id="dashTime">-</span></div>
                <div class="row"><span>Giao diện</span><span class="badge" id="uiStatus" data-state="idle">Đang kết nối...</span></div>
                <div class="row"><span>ESP32</span><span class="badge" id="dashEsp" data-state="idle">Chưa kết nối</span></div>
                <div class="row"><span>Controller</span><span class="badge" id="dashController" data-state="idle">Chưa kết nối</span></div>

                <div class="section-title">Dữ liệu từ ESP32</div>
                <div id="telemetry" class="muted">Chưa nhận dữ liệu</div>
            </div>
        </div>

        <!-- ===== GIỮA ===== -->
        <div class="col center">
            <div class="camera">
                <div class="tag" id="camTag" data-state="off">OFFLINE</div>
                <div class="cam-bar">
                    <button type="button" id="btnCamMode" onclick="toggleCamMode()" title="Đổi giữa WebSocket và MJPEG">WS</button>
                    <button type="button" id="btnResQvga" class="active" onclick="sendCamCmd('qvga')">QVGA</button>
                    <button type="button" id="btnResVga" onclick="sendCamCmd('vga')">VGA</button>
                    <button type="button" onclick="sendCamCmd('vflip')" title="Lật dọc">Lật</button>
                    <button type="button" onclick="startCamera()" title="Kết nối lại camera">↻</button>
                </div>
                <canvas id="camCanvas" width="320" height="240" style="display:none;"></canvas>
                <img id="cam" alt="camera" style="display:none;">
                <div class="overlay" id="camOverlay">Chưa có hình camera</div>
            </div>

            <div class="controls">
                <div></div>
                <button type="button" data-command="len" data-key="len">
                    <svg viewBox="0 0 24 24"><path d="M12 6l8 12H4z"/></svg>LÊN
                </button>
                <div></div>

                <button type="button" data-command="trai" data-key="trai">
                    <svg viewBox="0 0 24 24"><path d="M6 12l12-8v16z"/></svg>TRÁI
                </button>
                <button type="button" class="stop" data-key="dung" onclick="sendCommand('dung')">
                    <svg viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="1"/></svg>DỪNG
                </button>
                <button type="button" data-command="phai" data-key="phai">
                    <svg viewBox="0 0 24 24"><path d="M18 12L6 20V4z"/></svg>PHẢI
                </button>

                <div></div>
                <button type="button" data-command="xuong" data-key="xuong">
                    <svg viewBox="0 0 24 24"><path d="M12 18L4 6h16z"/></svg>XUỐNG
                </button>
                <div></div>
            </div>
        </div>

        <!-- ===== PHẢI: cảm biến + biểu đồ ===== -->
        <div class="col right">
            <div class="panel chart-panel">
                <div class="panel-head">
                    <span>Cảm biến &amp; Biểu đồ</span>
                    <span id="chartWindow">60 giây gần nhất</span>
                </div>

                <div class="charts" id="charts">
                    <div class="sensor-live">
                        <div class="sensor-grid">
                            <div class="sensor-box">
                                <div class="sensor-lbl">Cảm biến Trước</div>
                                <div class="sensor-val" id="liveFront">-- cm</div>
                            </div>
                            <div class="sensor-box">
                                <div class="sensor-lbl">Cảm biến Sau</div>
                                <div class="sensor-val rear" id="liveBack">-- cm</div>
                            </div>
                        </div>
                        <div class="sensor-foot">
                            <span class="sensor-pill" id="liveLevel">CHỜ DỮ LIỆU</span>
                            <span id="liveSensorMsg">Đang chờ ESP32-CAR...</span>
                        </div>
                    </div>
                </div>
            </div>
        </div>

    </div>

<script>
    const CAMERA_URL = "__CAMERA_URL__";
    const CAMERA_MJPEG_URL = "__CAMERA_MJPEG_URL__";

    const uiStatus = document.getElementById("uiStatus");

    const dashCmd = document.getElementById("dashCmd");
    const dashSource = document.getElementById("dashSource");
    const dashCount = document.getElementById("dashCount");
    const dashTime = document.getElementById("dashTime");
    const dashEsp = document.getElementById("dashEsp");
    const dashController = document.getElementById("dashController");
    const telemetryElement = document.getElementById("telemetry");

    const liveFront = document.getElementById("liveFront");
    const liveBack = document.getElementById("liveBack");
    const liveLevel = document.getElementById("liveLevel");
    const liveSensorMsg = document.getElementById("liveSensorMsg");

    const cam = document.getElementById("cam");
    const camCanvas = document.getElementById("camCanvas");
    const camCtx = camCanvas.getContext("2d", { alpha: false });
    const camOverlay = document.getElementById("camOverlay");
    const camTag = document.getElementById("camTag");
    const btnCamMode = document.getElementById("btnCamMode");

    let ws = null;
    let activePointerId = null;
    let commandCount = 0;
    const telemetry = {};

    const RESERVED_KEYS = ["status", "controller", "active_cmd", "source", "sensor_level", "sensor_status"];

    function setBadge(element, text) {
        element.textContent = text;

        let state = "idle";

        if (text.startsWith("Đã kết nối")) {
            state = "ok";
        } else if (
            text.startsWith("Mất") ||
            text.startsWith("Lỗi") ||
            text.startsWith("Thiếu") ||
            text.startsWith("Đã ngắt")
        ) {
            state = "bad";
        }

        element.dataset.state = state;
    }

    function addLog(message) {
        console.log("[" + new Date().toLocaleTimeString("vi-VN", { hour12: false }) + "] " + message);
    }

    function highlightKey(command) {
        document.querySelectorAll(".controls button[data-key]").forEach((button) => {
            button.classList.toggle("active", button.dataset.key === command);
        });
    }

    // ==========================================
    // BIỂU ĐỒ (vẽ bằng canvas, không cần thư viện/Internet)
    // ==========================================
    const WINDOW_MS = 60 * 1000;
    const PALETTE = ["#ffc83d", "#ff7a3d", "#f3e9d2", "#8fe06a", "#ff5a4d", "#6cc4f0"];
    const PAD = { l: 48, r: 12, t: 10, b: 20 };
    const DISTANCE_CHART_MAX_CM = 60;
    const DISTANCE_ALERT_CM = 12;
    const DISTANCE_ALERT_COLOR = "#ff5a4d";

    const chartsElement = document.getElementById("charts");

    function prepareCanvas(canvas) {
        const dpr = window.devicePixelRatio || 1;
        const w = canvas.clientWidth;
        const h = canvas.clientHeight;

        if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
            canvas.width = Math.round(w * dpr);
            canvas.height = Math.round(h * dpr);
        }

        const ctx = canvas.getContext("2d");
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);
        ctx.font = "10px Consolas, monospace";

        return { ctx: ctx, w: w, h: h };
    }

    function drawTimeAxis(ctx, w, h, now) {
        const plotW = w - PAD.l - PAD.r;
        const marks = [
            { f: 0, label: "-60s" },
            { f: 0.5, label: "-30s" },
            { f: 1, label: "0s" }
        ];

        ctx.strokeStyle = "rgba(245, 183, 43, 0.12)";
        ctx.fillStyle = "#a8987a";
        ctx.lineWidth = 1;
        ctx.textBaseline = "alphabetic";

        marks.forEach((m) => {
            const x = Math.round(PAD.l + plotW * m.f) + 0.5;

            ctx.beginPath();
            ctx.moveTo(x, PAD.t);
            ctx.lineTo(x, h - PAD.b);
            ctx.stroke();

            ctx.textAlign = m.f === 0 ? "left" : (m.f === 1 ? "right" : "center");
            ctx.fillText(m.label, x, h - 6);
        });
    }

    function timeToX(t, now, w) {
        return PAD.l + (t - (now - WINDOW_MS)) / WINDOW_MS * (w - PAD.l - PAD.r);
    }

    function formatNumber(v) {
        if (Number.isInteger(v)) return String(v);
        return Math.abs(v) >= 100 ? v.toFixed(1) : v.toFixed(2);
    }

    const CHART_DEFS = [
        { id: "dist", title: "Khoảng cách Trước & Sau", unit: "cm", min: 0, max: DISTANCE_CHART_MAX_CM, tall: true,
          series: [{ key: "front", label: "Trước" }, { key: "back", label: "Sau" }] },
        { id: "rssi", title: "Cường độ WiFi", unit: "dBm", min: -100, max: -30,
          series: [{ key: "rssi", label: "RSSI" }] },
        { id: "accel", title: "MPU6050 - Gia tốc", unit: "g",
          series: [{ key: "ax", label: "X" }, { key: "ay", label: "Y" }, { key: "az", label: "Z" }] },
        { id: "gyro", title: "MPU6050 - Con quay", unit: "°/s",
          series: [{ key: "gx", label: "X" }, { key: "gy", label: "Y" }, { key: "gz", label: "Z" }] },
        { id: "angle", title: "MPU6050 - Góc nghiêng", unit: "°",
          series: [{ key: "pitch", label: "Pitch" }, { key: "roll", label: "Roll" }] },
        { id: "temp", title: "MPU6050 - Nhiệt độ", unit: "°C",
          series: [{ key: "temp", label: "Temp" }] }
    ];

    const keyIndex = {};
    const seriesCharts = {};

    function buildChart(def) {
        const card = document.createElement("div");
        card.className = "chart-card";

        const head = document.createElement("div");
        head.className = "chart-head";

        const title = document.createElement("span");
        title.textContent = def.unit ? def.title + " (" + def.unit + ")" : def.title;

        const legend = document.createElement("span");
        legend.className = "legend";

        const canvas = document.createElement("canvas");
        canvas.className = def.tall ? "chart-canvas tall" : "chart-canvas";

        head.appendChild(title);
        head.appendChild(legend);
        card.appendChild(head);
        card.appendChild(canvas);
        chartsElement.appendChild(card);

        const chart = { def: def, canvas: canvas, series: [] };

        def.series.forEach((s, i) => {
            const color = PALETTE[i % PALETTE.length];
            const label = document.createElement("b");
            label.style.color = color;
            label.textContent = s.label + " -";
            legend.appendChild(label);

            const item = { key: s.key, label: s.label, color: color, points: [], currentValue: null, labelEl: label };
            chart.series.push(item);
            keyIndex[s.key] = { chart: chart, series: item };
        });

        return chart;
    }

    CHART_DEFS.forEach((def) => { seriesCharts[def.id] = buildChart(def); });

    function ensureAutoChart(key) {
        if (keyIndex[key]) return keyIndex[key];

        const chart = buildChart({
            id: key,
            title: key,
            unit: "",
            series: [{ key: key, label: key }]
        });

        seriesCharts[key] = chart;
        return keyIndex[key];
    }

    function drawSeriesChart(chart) {
        const view = prepareCanvas(chart.canvas);
        const ctx = view.ctx;
        const w = view.w;
        const h = view.h;
        const now = Date.now();
        const t0 = now - WINDOW_MS;
        const plotH = h - PAD.t - PAD.b;
        const def = chart.def;

        if (def.id === "dist") {
            const plotW = w - PAD.l - PAD.r;
            const ticks = [0, DISTANCE_ALERT_CM, DISTANCE_CHART_MAX_CM / 2, DISTANCE_CHART_MAX_CM];
            const distanceToY = (distance) => PAD.t + plotH * distance / DISTANCE_CHART_MAX_CM;

            ctx.textAlign = "right";
            ctx.textBaseline = "middle";
            ticks.forEach((distance) => {
                const y = Math.round(distanceToY(distance)) + 0.5;
                ctx.strokeStyle = "rgba(245, 183, 43, 0.12)";
                ctx.beginPath();
                ctx.moveTo(PAD.l, y);
                ctx.lineTo(w - PAD.r, y);
                ctx.stroke();

                ctx.fillStyle = "#a8987a";
                ctx.fillText(distance + " cm", PAD.l - 8, y);
            });

            ctx.save();
            ctx.beginPath();
            ctx.rect(PAD.l, PAD.t, plotW, plotH);
            ctx.clip();

            chart.series.forEach((s, index) => {
                const distance = s.currentValue;
                if (typeof distance !== "number" || distance <= 0 || distance >= DISTANCE_CHART_MAX_CM) return;

                const slotWidth = plotW / chart.series.length;
                const barWidth = Math.min(56, slotWidth * 0.52);
                const centerX = PAD.l + slotWidth * (index + 0.5);
                const barHeight = plotH * (1 - distance / DISTANCE_CHART_MAX_CM);
                const y = PAD.t + plotH - barHeight;
                const color = distance < DISTANCE_ALERT_CM ? DISTANCE_ALERT_COLOR : s.color;

                ctx.fillStyle = color;
                ctx.shadowColor = color;
                ctx.shadowBlur = 8;
                ctx.fillRect(centerX - barWidth / 2, y, barWidth, barHeight);
                ctx.shadowBlur = 0;
            });

            ctx.restore();

            ctx.textAlign = "center";
            ctx.textBaseline = "alphabetic";
            ctx.fillStyle = "#a8987a";
            chart.series.forEach((s, index) => {
                const slotWidth = plotW / chart.series.length;
                const centerX = PAD.l + slotWidth * (index + 0.5);
                ctx.fillText(s.label, centerX, h - 6);
            });
            return;
        }

        let dMin = Infinity;
        let dMax = -Infinity;

        chart.series.forEach((s) => {
            while (s.points.length > 1 && s.points[1].t < t0) s.points.shift();

            s.points.forEach((p) => {
                if (p.v < dMin) dMin = p.v;
                if (p.v > dMax) dMax = p.v;
            });
        });

        drawTimeAxis(ctx, w, h, now);

        if (!isFinite(dMin)) return;

        let lo = dMin;
        let hi = dMax;

        if (lo === hi) {
            lo -= 1;
            hi += 1;
        } else {
            const pad = (hi - lo) * 0.1;
            lo -= pad;
            hi += pad;
        }

        if (def.min !== undefined) lo = Math.min(def.min, dMin);
        if (def.max !== undefined) hi = Math.max(def.max, dMax);

        const valueToY = (v) => PAD.t + plotH * (1 - (v - lo) / (hi - lo));

        ctx.textAlign = "right";
        ctx.textBaseline = "middle";

        [hi, (hi + lo) / 2, lo].forEach((v) => {
            const y = Math.round(valueToY(v)) + 0.5;

            ctx.strokeStyle = "rgba(245, 183, 43, 0.12)";
            ctx.beginPath();
            ctx.moveTo(PAD.l, y);
            ctx.lineTo(w - PAD.r, y);
            ctx.stroke();

            ctx.fillStyle = "#a8987a";
            ctx.fillText(formatNumber(Number(v.toFixed(2))), PAD.l - 8, y);
        });

        ctx.save();
        ctx.beginPath();
        ctx.rect(PAD.l, PAD.t, w - PAD.l - PAD.r, plotH);
        ctx.clip();

        chart.series.forEach((s) => {
            if (s.points.length === 0) return;

            ctx.strokeStyle = s.color;
            ctx.lineWidth = 1.8;
            ctx.lineJoin = "round";
            ctx.beginPath();

            s.points.forEach((p, i) => {
                const x = timeToX(p.t, now, w);
                const y = valueToY(p.v);

                if (i === 0) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
            });

            ctx.shadowColor = s.color;
            ctx.shadowBlur = 8;
            ctx.stroke();
            ctx.shadowBlur = 0;

            if (chart.series.length === 1) {
                const last = s.points[s.points.length - 1];
                ctx.lineTo(timeToX(last.t, now, w), PAD.t + plotH);
                ctx.lineTo(timeToX(s.points[0].t, now, w), PAD.t + plotH);
                ctx.closePath();
                const grad = ctx.createLinearGradient(0, PAD.t, 0, PAD.t + plotH);
                grad.addColorStop(0, s.color);
                grad.addColorStop(1, "rgba(0, 0, 0, 0)");
                ctx.globalAlpha = 0.3;
                ctx.fillStyle = grad;
                ctx.fill();
                ctx.globalAlpha = 1;
            }
        });

        ctx.restore();
    }

    function flattenObject(source, prefix, out) {
        Object.keys(source).forEach((key) => {
            const value = source[key];
            const name = prefix ? prefix + "." + key : key;

            if (value !== null && typeof value === "object" && !Array.isArray(value)) {
                flattenObject(value, name, out);
            } else {
                out[name] = value;
            }
        });
    }

    function updateSensorLiveCard(data) {
        if ("front" in data) {
            const f = data.front;
            liveFront.textContent = (typeof f === "number" && f > 0) ? f.toFixed(1) + " cm" : "LỖI / --";
        }
        if ("back" in data) {
            const b = data.back;
            liveBack.textContent = (typeof b === "number" && b > 0) ? b.toFixed(1) + " cm" : "LỖI / --";
        }
        if (data.sensor_level) {
            const lv = String(data.sensor_level);
            liveLevel.textContent = lv;
            if (lv === "AN TOAN") liveLevel.dataset.level = "ok";
            else if (lv === "NGUY HIEM" || lv === "LOI") liveLevel.dataset.level = "bad";
            else liveLevel.dataset.level = "warn";
        }
        if (data.sensor_status) {
            liveSensorMsg.textContent = String(data.sensor_status);
        }
    }

    function pushTelemetrySamples(data) {
        const fields = {};
        const flat = {};

        Object.keys(data).forEach((key) => {
            if (!RESERVED_KEYS.includes(key)) fields[key] = data[key];
        });

        flattenObject(fields, "", flat);

        const now = Date.now();

        Object.keys(flat).forEach((fullKey) => {
            const raw = flat[fullKey];
            const key = fullKey.split(".").pop();

            if (key === "front" || key === "back") {
                const entry = ensureAutoChart(key);
                if (raw === null || raw === undefined || !isFinite(Number(raw)) || Number(raw) <= 0) {
                    entry.series.currentValue = null;
                    entry.series.labelEl.style.color = entry.series.color;
                    entry.series.labelEl.textContent = entry.series.label + " --";
                    return;
                }
                const num = Number(raw);
                entry.series.currentValue = num;
                entry.series.labelEl.style.color = num < DISTANCE_ALERT_CM
                    ? DISTANCE_ALERT_COLOR
                    : entry.series.color;
                entry.series.labelEl.textContent = entry.series.label + " " + num.toFixed(1);
                return;
            }

            const number = typeof raw === "number"
                ? raw
                : (typeof raw === "string" && raw.trim() !== "" ? Number(raw) : NaN);

            if (!isFinite(number)) return;

            const entry = ensureAutoChart(key);
            entry.series.points.push({ t: now, v: number });
            entry.series.labelEl.textContent = entry.series.label + " " + formatNumber(number);
        });
    }

    function redrawCharts() {
        Object.keys(seriesCharts).forEach((id) => drawSeriesChart(seriesCharts[id]));
    }

    setInterval(redrawCharts, 300);
    window.addEventListener("resize", redrawCharts);

    // ===== CAMERA (HỖ TRỢ CẢ WEBSOCKET & MJPEG) =====
    let camMode = CAMERA_URL.startsWith("ws") ? "ws" : "mjpeg";
    let camWs = null;
    let camReconnectTimer = null;
    let camRendering = false;
    let camFrames = 0;
    let camFps = 0;
    let camLastFrameAt = 0;

    function setCameraTag(live, extra) {
        camTag.dataset.state = live ? "live" : "off";
        camTag.textContent = live ? (extra ? "LIVE · " + extra : "LIVE") : "OFFLINE";
    }

    function stopCamera() {
        if (camReconnectTimer) {
            clearTimeout(camReconnectTimer);
            camReconnectTimer = null;
        }
        if (camWs) {
            try { camWs.onclose = null; camWs.onerror = null; camWs.close(); } catch (_) {}
            camWs = null;
        }
        cam.onload = null;
        cam.onerror = null;
        cam.removeAttribute("src");
        camRendering = false;
        camFrames = 0;
        camFps = 0;
    }

    function reqNextCamFrame() {
        if (camWs && camWs.readyState === WebSocket.OPEN) {
            camWs.send("f");
        }
    }

    function sendCamCmd(cmd) {
        if (cmd === "qvga" || cmd === "vga") {
            document.getElementById("btnResQvga").classList.toggle("active", cmd === "qvga");
            document.getElementById("btnResVga").classList.toggle("active", cmd === "vga");
        }
        if (camMode === "ws" && camWs && camWs.readyState === WebSocket.OPEN) {
            camWs.send(cmd);
            addLog("Camera WS cmd: " + cmd);
        } else if (camMode === "mjpeg") {
            try {
                const u = new URL(CAMERA_MJPEG_URL);
                fetch("http://" + u.hostname + "/cmd?act=" + encodeURIComponent(cmd), { mode: "no-cors" }).catch(() => {});
                addLog("Camera HTTP cmd: " + cmd);
            } catch (_) {}
        }
    }

    function toggleCamMode() {
        camMode = (camMode === "ws") ? "mjpeg" : "ws";
        startCamera();
    }

    function startCamera() {
        stopCamera();
        btnCamMode.textContent = camMode === "ws" ? "WS" : "MJPEG";
        btnCamMode.classList.add("active");

        if (camMode === "ws") {
            if (!CAMERA_URL) {
                camOverlay.style.display = "flex";
                camOverlay.textContent = "Chưa cấu hình CAMERA_URL";
                setCameraTag(false);
                return;
            }

            cam.style.display = "none";
            camCanvas.style.display = "block";
            camOverlay.style.display = "flex";
            camOverlay.textContent = "Đang kết nối camera WebSocket...";
            setCameraTag(false);

            camWs = new WebSocket(CAMERA_URL);
            camWs.binaryType = "blob";

            camWs.onopen = () => {
                camLastFrameAt = Date.now();
                camOverlay.textContent = "Đã nối WS - đang chờ khung hình...";
                camWs.send("t");
                reqNextCamFrame();
            };

            camWs.onclose = () => {
                setCameraTag(false);
                camOverlay.style.display = "flex";
                camOverlay.textContent = "Mất kết nối camera WS - đang thử lại...";
                camReconnectTimer = setTimeout(startCamera, 2000);
            };

            camWs.onerror = () => {
                try { camWs.close(); } catch (_) {}
            };

            camWs.onmessage = (ev) => {
                if (typeof ev.data === "string") {
                    try {
                        const d = JSON.parse(ev.data);
                        if (d.err) {
                            camOverlay.style.display = "flex";
                            camOverlay.textContent = "Lỗi camera (" + d.err + ") - đang thử lại...";
                            setTimeout(reqNextCamFrame, 400);
                        }
                    } catch (_) {}
                    return;
                }

                camLastFrameAt = Date.now();
                if (camRendering) return;
                camRendering = true;

                const blob = ev.data;
                if (window.createImageBitmap) {
                    createImageBitmap(blob).then((bmp) => {
                        if (camCanvas.width !== bmp.width || camCanvas.height !== bmp.height) {
                            camCanvas.width = bmp.width;
                            camCanvas.height = bmp.height;
                        }
                        camCtx.drawImage(bmp, 0, 0);
                        bmp.close();
                        camOverlay.style.display = "none";
                        camFrames += 1;
                        camRendering = false;
                        reqNextCamFrame();
                    }).catch(() => {
                        camRendering = false;
                        setTimeout(reqNextCamFrame, 120);
                    });
                } else {
                    const url = URL.createObjectURL(blob);
                    const img = new Image();
                    img.onload = () => {
                        if (camCanvas.width !== img.width || camCanvas.height !== img.height) {
                            camCanvas.width = img.width;
                            camCanvas.height = img.height;
                        }
                        camCtx.drawImage(img, 0, 0);
                        URL.revokeObjectURL(url);
                        camOverlay.style.display = "none";
                        camFrames += 1;
                        camRendering = false;
                        reqNextCamFrame();
                    };
                    img.onerror = () => {
                        URL.revokeObjectURL(url);
                        camRendering = false;
                        setTimeout(reqNextCamFrame, 120);
                    };
                    img.src = url;
                }
            };
        } else {
            if (!CAMERA_MJPEG_URL) {
                camOverlay.style.display = "flex";
                camOverlay.textContent = "Chưa cấu hình CAMERA_MJPEG_URL";
                setCameraTag(false);
                return;
            }

            camCanvas.style.display = "none";
            cam.style.display = "block";
            camOverlay.style.display = "flex";
            camOverlay.textContent = "Đang kết nối camera MJPEG...";
            setCameraTag(false);

            cam.onload = () => {
                camOverlay.style.display = "none";
                setCameraTag(true, "MJPEG");
            };

            cam.onerror = () => {
                camOverlay.style.display = "flex";
                camOverlay.textContent = "Không có hình MJPEG - đang thử lại...";
                setCameraTag(false);
                camReconnectTimer = setTimeout(startCamera, 3000);
            };

            cam.src = CAMERA_MJPEG_URL + (CAMERA_MJPEG_URL.includes("?") ? "&" : "?") + "t=" + Date.now();
        }
    }

    setInterval(() => {
        if (camMode !== "ws") return;
        camFps = camFrames;
        camFrames = 0;

        if (camWs && camWs.readyState === WebSocket.OPEN) {
            const idle = Date.now() - camLastFrameAt;
            if (camFps > 0) {
                setCameraTag(true, camFps + " FPS");
            }
            if (idle > 6000) {
                try { camWs.close(); } catch (_) {}
            } else if (idle > 2000) {
                reqNextCamFrame();
            }
        }
    }, 1000);

    // ===== DASHBOARD =====
    function updateCommandDashboard(command, source) {
        commandCount += 1;
        dashCmd.textContent = command;
        dashCmd.dataset.state = command === "dung" ? "stop" : "run";
        dashSource.textContent = source || "-";
        dashCount.textContent = commandCount;
        dashTime.textContent = new Date().toLocaleTimeString("vi-VN", { hour12: false });
        highlightKey(command);
    }

    const FIELD_LABELS = {
        front: "Cảm biến trước",
        back: "Cảm biến sau",
        rssi: "Cường độ WiFi",
        sensor_level: "Mức cảnh báo",
        sensor_status: "Trạng thái"
    };

    function renderTelemetry() {
        const keys = Object.keys(telemetry);

        if (keys.length === 0) {
            telemetryElement.className = "muted";
            telemetryElement.textContent = "Chưa nhận dữ liệu";
            return;
        }

        telemetryElement.className = "";
        telemetryElement.innerHTML = "";

        keys.forEach((key) => {
            const row = document.createElement("div");
            row.className = "row";

            const name = document.createElement("span");
            name.textContent = FIELD_LABELS[key] || key;

            const value = document.createElement("span");
            const raw = telemetry[key];
            if (key === "front" || key === "back") {
                value.textContent = (typeof raw === "number" && raw > 0) ? raw.toFixed(1) + " cm" : "LỖI / --";
            } else if (key === "rssi") {
                value.textContent = (typeof raw === "number") ? raw + " dBm" : "--";
            } else if (raw === null || raw === undefined) {
                value.textContent = "--";
            } else {
                value.textContent = typeof raw === "object" ? JSON.stringify(raw) : String(raw);
            }

            row.appendChild(name);
            row.appendChild(value);
            telemetryElement.appendChild(row);
        });
    }

    function connectUI() {
        ws = new WebSocket(
            "ws://" + location.host + "/ws/ui"
        );

        ws.onopen = () => {
            setBadge(uiStatus, "Đã kết nối");
            addLog("Đã kết nối giao diện");
            sendCommand("dung");
        };

        ws.onmessage = (event) => {
            try {
                const data = JSON.parse(event.data);

                if (data.status) {
                    addLog(data.status);

                    if (data.status.includes("ESP32 da ket noi")) {
                        setBadge(dashEsp, "Đã kết nối");
                    }

                    if (data.status.includes("ESP32 mat ket noi")) {
                        setBadge(dashEsp, "Mất kết nối");
                    }
                }

                if (data.controller) {
                    setBadge(dashController, data.controller);
                    addLog("Controller: " + data.controller);
                }

                if (data.active_cmd) {
                    updateCommandDashboard(data.active_cmd, data.source);
                }

                updateSensorLiveCard(data);

                Object.keys(data).forEach((key) => {
                    if (!["status", "controller", "active_cmd", "source"].includes(key)) {
                        telemetry[key] = data[key];
                    }
                });
                renderTelemetry();
                pushTelemetrySamples(data);

            } catch (error) {
                addLog("Lỗi dữ liệu: " + event.data);
            }
        };

        ws.onclose = () => {
            setBadge(uiStatus, "Mất kết nối");
            addLog("Mất kết nối giao diện");
            activePointerId = null;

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

        ws.send(JSON.stringify({ cmd: command }));
        addLog("Gửi lệnh: " + command);
    }

    function stopActiveControl(pointerId) {
        if (activePointerId === null || activePointerId !== pointerId) {
            return;
        }

        activePointerId = null;
        sendCommand("dung");
    }

    document.querySelectorAll(".controls button[data-command]").forEach((button) => {
        button.addEventListener("pointerdown", (event) => {
            if (event.pointerType === "mouse" && event.button !== 0) {
                return;
            }

            event.preventDefault();

            if (activePointerId !== null) {
                return;
            }

            activePointerId = event.pointerId;
            button.setPointerCapture(event.pointerId);
            sendCommand(button.dataset.command);
        });

        button.addEventListener("pointerup", (event) => {
            stopActiveControl(event.pointerId);
        });

        button.addEventListener("pointercancel", (event) => {
            stopActiveControl(event.pointerId);
        });

        button.addEventListener("lostpointercapture", (event) => {
            stopActiveControl(event.pointerId);
        });
    });

    window.addEventListener("blur", () => {
        if (activePointerId !== null) {
            stopActiveControl(activePointerId);
        }
    });

    document.addEventListener("visibilitychange", () => {
        if (document.hidden && activePointerId !== null) {
            stopActiveControl(activePointerId);
        }
    });

    highlightKey("dung");
    redrawCharts();
    startCamera();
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


async def set_controller_status(status):
    global controller_status

    if controller_status == status:
        return

    controller_status = status
    log("CONTROLLER:", status)
    await broadcast({
        "controller": status
    })


async def handle_sensor_payload(data, source="WS"):
    global latest_sensor, last_sensor_rx, last_logged_level

    front = data.get("front")
    rear = data.get("rear") if "rear" in data else data.get("back")
    lv = data.get("level", "--")
    st = data.get("status", "")

    payload = {
        "front": front,
        "back": rear,
        "sensor_level": lv,
        "sensor_status": st
    }

    first_packet = (latest_sensor is None)
    latest_sensor = payload
    last_sensor_rx = time.monotonic()

    if first_packet or lv != last_logged_level:
        last_logged_level = lv
        log(f"SENSOR ({source}) -> Truoc: {front} | Sau: {rear} | Muc: {lv}")

    await broadcast(payload)


# ==========================================
# SEND TO ESP32 (AN TOÀN ĐA LUỒNG)
# ==========================================

async def send_to_esp(payload_str):
    if esp is None or esp.closed:
        return False

    try:
        if esp_send_lock is not None:
            async with esp_send_lock:
                if esp is None or esp.closed:
                    return False
                await esp.send_str(payload_str)
        else:
            await esp.send_str(payload_str)
        return True
    except Exception as e:
        log("SEND ESP32 ERROR:", repr(e))
        return False


async def send_motor_command(command, source="PC", quiet=False):
    global active_cmd, last_send

    ok = await send_to_esp(json.dumps({"cmd": command}))
    if not ok:
        return False

    active_cmd = command
    last_send = time.monotonic()

    if not quiet:
        log(source, "-> ESP32:", command)
        await broadcast({
            "active_cmd": command,
            "source": source
        })

    return True


async def keepalive_loop():
    while True:
        await asyncio.sleep(0.1)

        if (
            active_cmd != "dung"
            and time.monotonic() - last_send >= KEEPALIVE_S
        ):
            await send_motor_command(active_cmd, quiet=True)


async def sensor_poll_loop():
    # Hỏi chủ động {"cmd":"sensor"} qua WebSocket mỗi 0.3s
    while True:
        await asyncio.sleep(SENSOR_POLL_S)
        if esp is not None and not esp.closed:
            await send_to_esp('{"cmd":"sensor"}')


async def http_sensor_fallback_loop():
    # Tự động dự phòng kéo trực tiếp từ http://192.168.4.1/sensor nếu WS không trả sensor quá 2s
    timeout = aiohttp.ClientTimeout(total=1.5)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            await asyncio.sleep(0.6)
            if time.monotonic() - last_sensor_rx <= 2.0:
                continue
            try:
                async with session.get(ESP_SENSOR_HTTP_URL) as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        await handle_sensor_payload(data, source="HTTP")
            except Exception:
                pass


async def wifi_rssi_loop():
    # Đo cường độ sóng Wi-Fi ESP32-CAR trực tiếp từ card mạng Windows
    global latest_rssi
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    warned = False

    while True:
        await asyncio.sleep(1.0)
        if esp is None or esp.closed:
            latest_rssi = None
            continue

        try:
            proc = await asyncio.create_subprocess_exec(
                "netsh", "wlan", "show", "interfaces",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=creationflags
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
            text = stdout.decode("utf-8", errors="ignore")

            rssi = None
            # Windows 11 bản mới có sẵn dòng "Rssi : -48"
            m_rssi = re.search(r"Rssi\s*:\s*(-?\d+)", text, re.IGNORECASE)
            if m_rssi:
                val = int(m_rssi.group(1))
                if -100 <= val <= -10:
                    rssi = val

            # Fallback chuẩn Windows: đổi Signal (%) sang dBm
            if rssi is None:
                m_sig = re.search(r"(?:Signal|Tín hiệu)\s*:\s*(\d+)\s*%", text, re.IGNORECASE)
                if m_sig:
                    pct = int(m_sig.group(1))
                    rssi = round((pct / 2.0) - 100.0, 1)

            if rssi is not None:
                warned = False
                latest_rssi = rssi
                await broadcast({"rssi": rssi})
            elif not warned:
                warned = True
                log("WIFI RSSI: Khong doc duoc tu netsh (kiem tra quyen Location tren Windows 11)")
        except Exception as e:
            if not warned:
                warned = True
                log("WIFI RSSI ERROR:", repr(e))


# ==========================================
# CONTROLLER
# ==========================================

def get_controller_command(joystick, current):
    x_axis = joystick.get_axis(0) if joystick.get_numaxes() > 0 else 0
    y_axis = joystick.get_axis(1) if joystick.get_numaxes() > 1 else 0

    if joystick.get_numhats():
        hat_x, hat_y = joystick.get_hat(0)

        if hat_y > 0:
            return "len"
        if hat_y < 0:
            return "xuong"
        if hat_x < 0:
            return "trai"
        if hat_x > 0:
            return "phai"

    threshold = OFF_THRESHOLD if current != "dung" else ON_THRESHOLD

    if max(abs(x_axis), abs(y_axis)) < threshold:
        return "dung"

    if abs(y_axis) >= abs(x_axis):
        return "len" if y_axis < 0 else "xuong"

    return "trai" if x_axis < 0 else "phai"


async def controller_loop():
    global controller_last_command

    os.environ.setdefault(
        "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS",
        "1"
    )

    try:
        import pygame
    except ImportError as e:
        await set_controller_status("Thiếu pygame-ce")
        log("CONTROLLER DISABLED: install pygame-ce:", repr(e))
        return

    try:
        pygame.init()
        pygame.joystick.init()
    except pygame.error as e:
        await set_controller_status("Lỗi khởi tạo")
        log("CONTROLLER INIT ERROR:", repr(e))
        pygame.quit()
        return

    joystick = None
    ctl_last_sent = 0.0

    try:
        while True:
            command = "dung"

            try:
                pygame.event.pump()

                if pygame.joystick.get_count() == 0:
                    if joystick is not None:
                        joystick = None
                        await set_controller_status("Đã ngắt kết nối")
                else:
                    if joystick is None:
                        joystick = pygame.joystick.Joystick(0)
                        await set_controller_status(
                            "Đã kết nối: " + joystick.get_name()
                        )
                        log(
                            "AXES:", joystick.get_numaxes(),
                            "| BUTTONS:", joystick.get_numbuttons(),
                            "| HATS:", joystick.get_numhats()
                        )

                    command = get_controller_command(
                        joystick,
                        controller_last_command or "dung"
                    )

            except pygame.error as e:
                joystick = None
                await set_controller_status("Lỗi đọc controller")
                log("CONTROLLER READ ERROR:", repr(e))

            now = time.monotonic()

            if command != controller_last_command and (
                command == "dung"
                or now - ctl_last_sent >= MIN_INTERVAL
            ):
                if await send_motor_command(command, "CONTROLLER"):
                    controller_last_command = command
                    ctl_last_sent = now

            await asyncio.sleep(1 / 30)

    finally:
        pygame.quit()


# ==========================================
# HTTP PAGE
# ==========================================

async def index(request):
    html = (
        HTML.replace("__CAMERA_URL__", CAMERA_URL)
            .replace("__CAMERA_MJPEG_URL__", CAMERA_MJPEG_URL)
    )
    return web.Response(
        text=html,
        content_type="text/html",
        headers={"Cache-Control": "no-store"}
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

    await ws.send_json({
        "controller": controller_status
    })

    if latest_sensor is not None:
        await ws.send_json(latest_sensor)

    if latest_rssi is not None:
        await ws.send_json({"rssi": latest_rssi})

    try:
        async for msg in ws:

            if msg.type == WSMsgType.TEXT:
                try:
                    command = json.loads(msg.data).get("cmd")
                except Exception:
                    command = None

                if command not in VALID_COMMANDS:
                    log("UI INVALID MESSAGE:", msg.data)
                    continue

                if esp is None or esp.closed:
                    await ws.send_json({
                        "status": "ESP32 chưa kết nối"
                    })
                    continue

                if not await send_motor_command(command, "UI"):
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
    global esp, controller_last_command, active_cmd, latest_rssi

    timeout = aiohttp.ClientTimeout(
        total=None,
        sock_connect=5
    )

    async with aiohttp.ClientSession(
        timeout=timeout
    ) as session:

        while True:
            connected = False
            reason = "không rõ"
            started = 0.0
            last_rx = 0.0

            try:
                log("CONNECTING TO ESP32:", ESP_URL)

                async with session.ws_connect(
                    ESP_URL,
                    heartbeat=ESP_HEARTBEAT,
                    receive_timeout=None,
                    max_msg_size=ESP_MAX_MSG_SIZE
                ) as ws:

                    esp = ws
                    connected = True
                    started = last_rx = time.monotonic()

                    log("ESP32 CONNECTED")

                    await broadcast({
                        "status": "ESP32 da ket noi"
                    })

                    # Hỏi ngay 1 nhịp cảm biến ngay khi vừa kết nối
                    await send_to_esp('{"cmd":"sensor"}')

                    async for msg in ws:
                        last_rx = time.monotonic()

                        if msg.type == WSMsgType.TEXT:
                            try:
                                data = json.loads(msg.data)
                                msg_type = data.get("type")

                                if msg_type == "sensor":
                                    await handle_sensor_payload(data, source="WS")
                                    continue

                                if msg_type == "ack":
                                    continue

                                if msg_type == "failsafe":
                                    log("ESP32 FAILSAFE:", data.get("msg"))
                                    await broadcast({
                                        "active_cmd": "dung",
                                        "source": "FAILSAFE",
                                        "sensor_status": data.get("msg", "Failsafe dừng xe")
                                    })
                                    continue

                                if msg_type == "error":
                                    log("ESP32 ERROR:", data.get("msg"))
                                    continue

                                log("ESP32 ->", msg.data)
                                await broadcast(data)

                            except Exception as e:
                                log("INVALID ESP32 JSON:", repr(e))

                        elif msg.type == WSMsgType.ERROR:
                            reason = "ERROR: " + repr(ws.exception())
                            break

                        elif msg.type in (
                            WSMsgType.CLOSED,
                            WSMsgType.CLOSE
                        ):
                            reason = "ESP32 gửi CLOSE"
                            break

                    now = time.monotonic()
                    log(
                        "ESP32 CLOSED | code:", ws.close_code,
                        "| exc:", repr(ws.exception()),
                        "| uptime: %.1fs" % (now - started),
                        "| im lặng: %.1fs" % (now - last_rx),
                        "| heartbeat:", ESP_HEARTBEAT,
                        "| reason:", reason
                    )

            except Exception as e:
                log("ESP32 CONNECTION ERROR:", repr(e))

            finally:
                esp = None
                controller_last_command = None
                active_cmd = "dung"
                latest_rssi = None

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
    global esp_send_lock
    esp_send_lock = asyncio.Lock()

    async def status_loop():
        while True:
            connected = (
                esp is not None
                and not esp.closed
            )
            f_val = latest_sensor.get("front") if latest_sensor else "--"
            r_val = latest_sensor.get("back") if latest_sensor else "--"
            rssi_val = f"{latest_rssi} dBm" if latest_rssi is not None else "--"

            log(
                "STATUS | ESP32:", connected,
                "| FRONT:", f_val,
                "| REAR:", r_val,
                "| RSSI:", rssi_val,
                "| UI CLIENTS:", len(uis)
            )

            await asyncio.sleep(5)

    tasks = [
        asyncio.create_task(esp_loop()),
        asyncio.create_task(status_loop()),
        asyncio.create_task(controller_loop()),
        asyncio.create_task(keepalive_loop()),
        asyncio.create_task(sensor_poll_loop()),
        asyncio.create_task(http_sensor_fallback_loop()),
        asyncio.create_task(wifi_rssi_loop())
    ]

    asyncio.get_running_loop().call_later(
        1,
        webbrowser.open,
        "http://127.0.0.1:8000"
    )

    yield

    await send_motor_command("dung")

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
    log("STARTING ESP32 CAR UI v3 (CAM + 2 SENSORS + WIFI RSSI)")

    web.run_app(
        app,
        host=UI_HOST,
        port=UI_PORT
    )