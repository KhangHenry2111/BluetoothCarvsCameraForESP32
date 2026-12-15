import network
import json
import time
import gc
import math
import struct
import ubinascii
from machine import Pin, I2C, time_pulse_us

try:
    import asyncio
except ImportError:
    import uasyncio as asyncio

try:
    import hashlib
except ImportError:
    import uhashlib as hashlib


# ==========================================
# GIAO THUC (giu nguyen tuong thich UI.py + ControllerBridge.py)
# ------------------------------------------
# PC  -> ESP : {"cmd": "len|xuong|trai|phai|dung|sensor|mpu"}
# ESP -> PC  : {"type":"ack","cmd":...,"ok":true}
#              {"type":"sensor","front":...,"rear":...,"level":...,"status":...,"mpu":{...}}
#              {"type":"mpu", ...}
#              {"type":"error","msg":"..."}
#              {"type":"failsafe","cmd":"dung","msg":...}
# HTTP GET /        -> trang web xem 2 sieu am + MPU6050
# HTTP GET /sensor  -> JSON 2 sieu am + MPU6050
# HTTP GET /mpu     -> JSON rieng cua MPU6050
# ==========================================

WIFI_SSID = "ESP32-CAR"
WIFI_PASSWORD = "12345678"

STATIC_IP = "192.168.4.1"
SUBNET_MASK = "255.255.255.0"
GATEWAY_IP = "192.168.4.10"

SERVER_HOST = "0.0.0.0"
SERVER_PORT = 80
MAX_PAYLOAD = 1024

# Neu qua CMD_TIMEOUT_MS khong nhan duoc lenh/keepalive tu client dang lai -> tu dung
CMD_TIMEOUT_MS = 1000

# Cam bien TRUOC: Trig = G23, Echo = G22 (giu nguyen day cua ban)
FRONT_TRIG = 23
FRONT_ECHO = 22

# Cam bien SAU: Trig = G32, Echo = G35 (giu nguyen day cua ban)
REAR_TRIG = 32
REAR_ECHO = 35

# MPU6050 I2C: dung G15 va G4 de KHONG trung G22 cua FRONT_ECHO
MPU_SDA = 15
MPU_SCL = 4

# Nguong vat can (cm)
ENABLE_OBSTACLE_LOCK = True
STOP_DISTANCE_CM = 12.0
EMERG_DISTANCE_CM = 5.0    # tranh vung mu 2-3cm cua HC-SR04
WARN_DISTANCE_CM = 25.0

# L298N inputs (giu nguyen day cua ban: IN1=26, IN2=27, IN3=33, IN4=25)
MOTOR_IN1 = 26
MOTOR_IN2 = 27
MOTOR_IN3 = 33
MOTOR_IN4 = 25
MOTOR_ENA = None
MOTOR_ENB = None

ONBOARD_LED_PIN = 2

# Chong sut ap nguon L298N khi dong cat / dao chieu motor
DEBOUNCE_MS = 60
REVERSE_GAP_MS = 100

# Kiem tra trung chan truoc khi chay
_used_pins = [
    FRONT_TRIG, FRONT_ECHO, REAR_TRIG, REAR_ECHO,
    MPU_SDA, MPU_SCL,
    MOTOR_IN1, MOTOR_IN2, MOTOR_IN3, MOTOR_IN4
]
if len(_used_pins) != len(set(_used_pins)):
    raise ValueError("TRUNG CHAN GPIO giua cam bien, MPU6050 va motor!")

connected_clients = 0
total_messages = 0
start_time = time.ticks_ms()
server = None

clients = set()
client_locks = {}      # lock ghi rieng cho tung socket, tranh 1 client treo keo theo client khac
client_last_cmd = {}   # luu lenh gan nhat cua tung client de loc spam "dung" tu tay cam
active_owner = None    # client dang giu quyen lai hien tai

current_cmd = "dung"
target_cmd = "dung"
last_cmd_ms = time.ticks_ms()

sensor_state = {
    "front": None,
    "rear": None,
    "level": "KHOI TAO",
    "status": "Dang khoi dong cam bien truoc va sau",
    "ticks": 0
}

mpu_state = {
    "ok": False,
    "addr": None,
    "ax": 0.0, "ay": 0.0, "az": 0.0,
    "gx": 0.0, "gy": 0.0, "gz": 0.0,
    "pitch": 0.0, "roll": 0.0, "temp": 0.0
}

led_onboard = Pin(ONBOARD_LED_PIN, Pin.OUT, value=0)


def make_echo_pin(pin_num):
    if pin_num in (34, 35, 36, 39):
        return Pin(pin_num, Pin.IN)
    return Pin(pin_num, Pin.IN, Pin.PULL_DOWN)


trig_f = Pin(FRONT_TRIG, Pin.OUT, value=0)
echo_f = make_echo_pin(FRONT_ECHO)
trig_r = Pin(REAR_TRIG, Pin.OUT, value=0)
echo_r = make_echo_pin(REAR_ECHO)

motor_in1 = Pin(MOTOR_IN1, Pin.OUT, value=0)
motor_in2 = Pin(MOTOR_IN2, Pin.OUT, value=0)
motor_in3 = Pin(MOTOR_IN3, Pin.OUT, value=0)
motor_in4 = Pin(MOTOR_IN4, Pin.OUT, value=0)

if MOTOR_ENA is not None:
    ena = Pin(MOTOR_ENA, Pin.OUT, value=1)
if MOTOR_ENB is not None:
    enb = Pin(MOTOR_ENB, Pin.OUT, value=1)

i2c = I2C(0, scl=Pin(MPU_SCL), sda=Pin(MPU_SDA), freq=100000)
mpu_addr = None


SENSOR_HTML = b"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ESP32-CAR Sensors + MPU6050</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:16px;background:#0b1120;color:#e2e8f0;font-family:system-ui,sans-serif;display:flex;justify-content:center}
.box{width:100%;max-width:500px}
h2{margin:0 0 12px;color:#38bdf8;font-size:20px}
.row{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px}
.card{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:14px;margin-bottom:10px}
.lbl{font-size:12px;color:#94a3b8;text-transform:uppercase}
.sub{font-size:11px;color:#64748b;margin-top:2px}
.val{font-size:26px;font-weight:700;margin-top:6px;color:#f8fafc}
.badge{display:inline-block;padding:4px 10px;border-radius:999px;font-weight:700;font-size:13px;background:#1e293b;color:#38bdf8}
.ok{background:#064e3b;color:#34d399}
.warn{background:#78350f;color:#fbbf24}
.bad{background:#7f1d1d;color:#f87171}
.meta{font-size:13px;color:#94a3b8;margin-top:8px;line-height:1.5}
</style>
</head>
<body>
<div class="box">
  <h2>ESP32-CAR (STA 192.168.4.1)</h2>
  <div class="row">
    <div class="card" style="margin:0">
      <div class="lbl">Cam Bien Truoc</div>
      <div class="sub">Trig G23 | Echo G22</div>
      <div class="val" id="f">--</div>
    </div>
    <div class="card" style="margin:0">
      <div class="lbl">Cam Bien Sau</div>
      <div class="sub">Trig G32 | Echo G35</div>
      <div class="val" id="r">--</div>
    </div>
  </div>
  <div class="card">
    <div class="lbl">MPU6050 (SDA G15 | SCL G4)</div>
    <div class="meta" id="mpu">Dang cho du lieu MPU6050...</div>
  </div>
  <div class="card">
    <span class="badge" id="lv">DANG KET NOI...</span>
    <div class="meta" id="st">Cho du lieu tu ESP32-CAR...</div>
    <div class="meta" id="info">Uptime: -- | Nhip do: 0 | Lenh: --</div>
  </div>
</div>
<script>
async function load(){
  try{
    const res = await fetch('/sensor');
    const d = await res.json();
    document.getElementById('f').textContent = (d.front !== null) ? d.front.toFixed(1) + ' cm' : 'LOI';
    document.getElementById('r').textContent = (d.rear !== null) ? d.rear.toFixed(1) + ' cm' : 'LOI';
    const lv = document.getElementById('lv');
    lv.textContent = d.level;
    lv.className = 'badge ' + (d.level==='AN TOAN'?'ok':(d.level==='CANH BAO'?'warn':'bad'));
    document.getElementById('st').textContent = d.status;
    document.getElementById('info').textContent =
      'Uptime: ' + d.uptime + 's | Nhip: #' + d.ticks + ' | Lenh: ' + d.cmd + ' | WS: ' + d.clients;
    const m = d.mpu || {};
    document.getElementById('mpu').textContent = m.ok
      ? `Pitch: ${m.pitch} | Roll: ${m.roll} | Temp: ${m.temp}C | A(${m.ax}, ${m.ay}, ${m.az}) | G(${m.gx}, ${m.gy}, ${m.gz})`
      : 'Chua tim thay MPU6050 (kiem tra day SDA=G15, SCL=G4)';
  }catch(e){
    const lv = document.getElementById('lv');
    lv.textContent = 'MAT KET NOI';
    lv.className = 'badge bad';
  }
}
load();
setInterval(load, 400);
</script>
</body>
</html>"""


def set_motor_inputs(in1, in2, in3, in4):
    motor_in1.value(in1)
    motor_in2.value(in2)
    motor_in3.value(in3)
    motor_in4.value(in4)


def stop_motors():
    global current_cmd, target_cmd, active_owner
    set_motor_inputs(0, 0, 0, 0)
    current_cmd = "dung"
    target_cmd = "dung"
    active_owner = None


stop_motors()


def log(*args):
    elapsed = time.ticks_diff(time.ticks_ms(), start_time) / 1000
    print("[{:7.2f}s]".format(elapsed), *args)


def free_ram():
    gc.collect()
    return gc.mem_free()


# ==========================================
# WI-FI STA (KET NOI VAO AP ESP32-CAR CUA S3-CAM)
# ==========================================

sta = network.WLAN(network.STA_IF)


def init_wifi_sta():
    ap = network.WLAN(network.AP_IF)
    if ap.active():
        ap.active(False)

    sta.active(True)
    try:
        sta.config(pm=0)
    except Exception:
        pass
    try:
        sta.ifconfig((STATIC_IP, SUBNET_MASK, GATEWAY_IP, GATEWAY_IP))
    except Exception:
        pass


async def wifi_monitor_task():
    init_wifi_sta()
    was_connected = False

    while True:
        if not sta.isconnected():
            if was_connected:
                was_connected = False
                stop_motors()
                log("WIFI MAT KET NOI -> DA DUNG XE")

            log("WIFI STA: Dang ket noi vao", WIFI_SSID, "...")
            try:
                sta.ifconfig((STATIC_IP, SUBNET_MASK, GATEWAY_IP, GATEWAY_IP))
            except Exception:
                pass
            try:
                sta.connect(WIFI_SSID, WIFI_PASSWORD)
            except Exception:
                pass

            for _ in range(16):
                if sta.isconnected():
                    break
                await asyncio.sleep_ms(500)

            if sta.isconnected():
                if sta.ifconfig()[0] != STATIC_IP:
                    try:
                        sta.ifconfig((STATIC_IP, SUBNET_MASK, GATEWAY_IP, GATEWAY_IP))
                    except Exception:
                        pass
                was_connected = True
                log("WIFI STA DA KET NOI! IP:", sta.ifconfig())
            else:
                log("Chua thay AP", WIFI_SSID, "(kiem tra ESP32-S3-CAM da bat chua)")
        else:
            was_connected = True

        await asyncio.sleep(2)


# ==========================================
# MPU6050 (I2C KHONG CAN THU VIEN NGOAI)
# ==========================================

def init_mpu6050():
    global mpu_addr
    try:
        found = i2c.scan()
        if 0x68 in found:
            mpu_addr = 0x68
        elif 0x69 in found:
            mpu_addr = 0x69
        else:
            mpu_addr = None
            mpu_state["ok"] = False
            mpu_state["addr"] = None
            return False

        i2c.writeto_mem(mpu_addr, 0x6B, b"\x01")
        mpu_state["ok"] = True
        mpu_state["addr"] = hex(mpu_addr)
        log("MPU6050 OK tai dia chi", hex(mpu_addr))
        return True
    except Exception as e:
        mpu_addr = None
        mpu_state["ok"] = False
        log("MPU6050 INIT ERROR:", repr(e))
        return False


def read_mpu6050():
    global mpu_addr
    if mpu_addr is None:
        return
    try:
        raw = i2c.readfrom_mem(mpu_addr, 0x3B, 14)
        ax, ay, az, temp_r, gx, gy, gz = struct.unpack(">hhhhhhh", raw)
        ax /= 16384.0
        ay /= 16384.0
        az /= 16384.0
        gx /= 131.0
        gy /= 131.0
        gz /= 131.0
        temp = (temp_r / 340.0) + 36.53
        roll = math.atan2(ay, az) * 57.29578
        pitch = math.atan2(-ax, math.sqrt(ay * ay + az * az)) * 57.29578

        mpu_state["ok"] = True
        mpu_state["ax"] = round(ax, 3)
        mpu_state["ay"] = round(ay, 3)
        mpu_state["az"] = round(az, 3)
        mpu_state["gx"] = round(gx, 2)
        mpu_state["gy"] = round(gy, 2)
        mpu_state["gz"] = round(gz, 2)
        mpu_state["pitch"] = round(pitch, 2)
        mpu_state["roll"] = round(roll, 2)
        mpu_state["temp"] = round(temp, 2)
    except Exception:
        mpu_state["ok"] = False
        mpu_addr = None


# ==========================================
# SIEU AM HC-SR04 (TIMEOUT 15MS, DOC LUAN PHIEN)
# ==========================================

def doc_mot_lan(trig, echo):
    trig.value(0)
    time.sleep_us(2)
    trig.value(1)
    time.sleep_us(10)
    trig.value(0)
    # 15000 us ~ 257 cm, khong gay lag/treo vong lap dieu khien
    t = time_pulse_us(echo, 1, 15000)
    if t < 0:
        return None
    kc = (t * 0.0343) / 2
    return kc if 2.0 <= kc <= 250.0 else None


async def doc_nhanh_loc_nhieu(trig, echo):
    mau = []
    for _ in range(2):
        kq = doc_mot_lan(trig, echo)
        if kq is not None:
            mau.append(kq)
        await asyncio.sleep_ms(12)
    if not mau:
        return None
    return sum(mau) / len(mau)


def danh_gia_hai_dau(df, dr):
    if df is None and dr is None:
        return "LOI", "Ca 2 cam bien truoc/sau mat xung hoac bi che sat"
    if df is None:
        return "LOI", "Cam bien truoc mat xung hoac bi che sat"
    if dr is None:
        return "LOI", "Cam bien sau mat xung hoac bi che sat"

    if df < STOP_DISTANCE_CM or dr < STOP_DISTANCE_CM:
        if df < STOP_DISTANCE_CM and dr < STOP_DISTANCE_CM:
            huong = "CA 2 DAU"
        else:
            huong = "TRUOC" if df < STOP_DISTANCE_CM else "SAU"
        return "NGUY HIEM", f"Vat can qua sat phia {huong} (duoi {STOP_DISTANCE_CM:.0f} cm)"

    if df < WARN_DISTANCE_CM or dr < WARN_DISTANCE_CM:
        if df < WARN_DISTANCE_CM and dr < WARN_DISTANCE_CM:
            huong = "CA 2 DAU"
        else:
            huong = "TRUOC" if df < WARN_DISTANCE_CM else "SAU"
        return "CANH BAO", f"Vat can trong vung canh bao phia {huong} ({STOP_DISTANCE_CM:.0f}-{WARN_DISTANCE_CM:.0f} cm)"

    return "AN TOAN", "Ca 2 dau truoc/sau thong thoang"


def check_obstacle_block(command):
    if not ENABLE_OBSTACLE_LOCK or command == "dung":
        return None
    df = sensor_state["front"]
    dr = sensor_state["rear"]

    if command == "len" and df is not None and df < STOP_DISTANCE_CM:
        return f"Thuc thi that bai: khoang cach truoc {df:.1f} cm (duoi {STOP_DISTANCE_CM:.0f} cm)"
    if command == "xuong" and dr is not None and dr < STOP_DISTANCE_CM:
        return f"Thuc thi that bai: khoang cach sau {dr:.1f} cm (duoi {STOP_DISTANCE_CM:.0f} cm)"
    if command in ("trai", "phai"):
        if (df is not None and df < EMERG_DISTANCE_CM) or (dr is not None and dr < EMERG_DISTANCE_CM):
            return f"Khoa xoay: qua sat vat can (duoi {EMERG_DISTANCE_CM:.0f} cm)"
    return None


async def sensor_task():
    log(f"SENSOR TASK STARTED (Front: G{FRONT_TRIG}/G{FRONT_ECHO} | Rear: G{REAR_TRIG}/G{REAR_ECHO} | MPU: G{MPU_SDA}/G{MPU_SCL})")
    init_mpu6050()
    led_state = 0
    read_front = True
    mpu_retry = 0

    while True:
        try:
            # Doc luan phien truoc va sau de tang toc do phan hoi lenh lai
            if read_front:
                df = await doc_nhanh_loc_nhieu(trig_f, echo_f)
                sensor_state["front"] = round(df, 1) if df is not None else None
            else:
                dr = await doc_nhanh_loc_nhieu(trig_r, echo_r)
                sensor_state["rear"] = round(dr, 1) if dr is not None else None
            read_front = not read_front

            # Doc MPU6050 (tu dong do lai moi ~3s neu chua cam day)
            if mpu_addr is not None:
                read_mpu6050()
            else:
                mpu_retry += 1
                if mpu_retry >= 30:
                    mpu_retry = 0
                    init_mpu6050()

            muc, msg = danh_gia_hai_dau(sensor_state["front"], sensor_state["rear"])
            sensor_state["level"] = muc
            sensor_state["status"] = msg
            sensor_state["ticks"] += 1

            # Dang chay ma bat ngo gap vat can duoi 12cm -> dung ngay lap tuc
            block_msg = check_obstacle_block(current_cmd)
            if block_msg:
                stop_motors()
                log("OBSTACLE STOP:", block_msg)
                await broadcast({
                    "type": "error",
                    "cmd": "dung",
                    "msg": block_msg
                })

            if sensor_state["ticks"] % 5 == 0:
                led_state = 1 - led_state
                led_onboard.value(led_state)

        except Exception as e:
            log("SENSOR ERROR:", repr(e))

        await asyncio.sleep_ms(90)


# ==========================================
# STREAM HELPERS (LOCK RIENG TUNG CLIENT)
# ==========================================

async def read_exactly(reader, size):
    result = bytearray()
    while len(result) < size:
        chunk = await reader.read(size - len(result))
        if not chunk:
            raise OSError("Client disconnected")
        result.extend(chunk)
    return bytes(result)


async def send_frame(writer, payload, opcode=0x1):
    if isinstance(payload, str):
        payload = payload.encode()

    length = len(payload)
    header = bytearray()
    header.append(0x80 | opcode)

    if length < 126:
        header.append(length)
    elif length <= 65535:
        header.append(126)
        header.append((length >> 8) & 0xFF)
        header.append(length & 0xFF)
    else:
        header.append(127)
        for shift in range(56, -1, -8):
            header.append((length >> shift) & 0xFF)

    lock = client_locks.get(writer)
    if lock is None:
        lock = asyncio.Lock()
        client_locks[writer] = lock

    async with lock:
        writer.write(header)
        writer.write(payload)
        await asyncio.wait_for(writer.drain(), 1.5)


async def send_json(writer, data):
    await send_frame(writer, json.dumps(data))


async def broadcast(data):
    for w in list(clients):
        try:
            await send_json(w, data)
        except Exception:
            clients.discard(w)


# ==========================================
# HTTP MONITOR + WEBSOCKET HANDSHAKE
# ==========================================

async def websocket_handshake(reader, writer):
    request_line = await reader.readline()
    if not request_line:
        return False

    req_str = request_line.decode().strip()
    parts = req_str.split(" ")
    path = parts[1] if len(parts) >= 2 else "/"

    websocket_key = None
    websocket_upgrade = False

    for _ in range(30):
        line = await reader.readline()
        if not line:
            return False
        if line in (b"\r\n", b"\n"):
            break
        try:
            text = line.decode().strip()
            name, value = text.split(":", 1)
            name = name.strip().lower()
            value = value.strip()
            if name == "sec-websocket-key":
                websocket_key = value
            elif name == "upgrade":
                websocket_upgrade = value.lower() == "websocket"
        except Exception:
            pass

    if not websocket_upgrade:
        if path.startswith("/mpu"):
            body = json.dumps(mpu_state).encode()
            ctype = "application/json"
        elif path.startswith("/sensor"):
            body = json.dumps({
                "front": sensor_state["front"],
                "rear": sensor_state["rear"],
                "level": sensor_state["level"],
                "status": sensor_state["status"],
                "ticks": sensor_state["ticks"],
                "uptime": time.ticks_diff(time.ticks_ms(), start_time) // 1000,
                "cmd": current_cmd,
                "clients": connected_clients,
                "mpu": mpu_state
            }).encode()
            ctype = "application/json"
        else:
            body = SENSOR_HTML
            ctype = "text/html; charset=utf-8"

        hdr = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: {}\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Cache-Control: no-store\r\n"
            "Content-Length: {}\r\n"
            "Connection: close\r\n\r\n"
        ).format(ctype, len(body)).encode()
        writer.write(hdr)
        writer.write(body)
        await writer.drain()
        await asyncio.sleep_ms(10)
        return False

    if not websocket_key:
        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        return False

    magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    digest = hashlib.sha1((websocket_key + magic).encode()).digest()
    accept_key = ubinascii.b2a_base64(digest).strip()

    writer.write(
        b"HTTP/1.1 101 Switching Protocols\r\n"
        b"Upgrade: websocket\r\n"
        b"Connection: Upgrade\r\n"
        b"Sec-WebSocket-Accept: " + accept_key + b"\r\n\r\n"
    )
    await writer.drain()
    return True


async def receive_frame(reader):
    first = await read_exactly(reader, 2)
    opcode = first[0] & 0x0F
    masked = (first[1] & 0x80) != 0
    length = first[1] & 0x7F

    if length == 126:
        extended = await read_exactly(reader, 2)
        length = (extended[0] << 8) | extended[1]
    elif length == 127:
        extended = await read_exactly(reader, 8)
        length = 0
        for byte in extended:
            length = (length << 8) | byte

    if length > MAX_PAYLOAD:
        raise ValueError("WebSocket payload too large")
    if not masked:
        raise ValueError("Client frame must be masked")

    mask = await read_exactly(reader, 4)
    payload = bytearray(await read_exactly(reader, length))
    for i in range(length):
        payload[i] ^= mask[i % 4]

    return opcode, bytes(payload)


# ==========================================
# COMMAND HANDLER (HO TRO SONG SONG UI + TAY CAM)
# ==========================================

MOTOR_COMMANDS = {
    "len":   (1, 0, 1, 0),
    "xuong": (0, 1, 0, 1),
    "trai":  (0, 1, 1, 0),
    "phai":  (1, 0, 0, 1),
    "dung":  (0, 0, 0, 0)
}


async def handle_command(writer, raw_message):
    global total_messages, target_cmd, last_cmd_ms, active_owner

    try:
        data = json.loads(raw_message.decode())
        if not isinstance(data, dict):
            raise ValueError("JSON must be an object")

        command = data.get("cmd")

        if command == "sensor":
            await send_json(writer, {
                "type": "sensor",
                "front": sensor_state["front"],
                "rear": sensor_state["rear"],
                "level": sensor_state["level"],
                "status": sensor_state["status"],
                "mpu": mpu_state
            })
            return

        if command == "mpu":
            pkt = {"type": "mpu"}
            pkt.update(mpu_state)
            await send_json(writer, pkt)
            return

        if command not in MOTOR_COMMANDS:
            await send_json(writer, {
                "type": "error",
                "msg": "lenh khong hop le",
                "cmd": command
            })
            return

        prev_from_writer = client_last_cmd.get(writer, "dung")
        btn = data.get("btn", [])
        emerg_btn = isinstance(btn, list) and ("A" in btn or "B" in btn)

        # Loc bo goi keepalive "dung" khi tay cam/UI dang nam yen -> KHONG de len ben kia
        if command == "dung" and prev_from_writer == "dung" and not emerg_btn:
            return

        client_last_cmd[writer] = command
        total_messages += 1

        if command == "dung":
            # Nut dung khan A/B dung moi luc; con lai chi dung neu chinh client dang lai nha phim
            if emerg_btn or active_owner is None or active_owner is writer:
                was_moving = (current_cmd != "dung" or target_cmd != "dung")
                stop_motors()
                if was_moving or emerg_btn:
                    log("CMD: dung")
                    await send_json(writer, {"type": "ack", "cmd": "dung", "ok": True})
            return

        # Kiem tra khoa vat can truoc khi cho chay
        block_msg = check_obstacle_block(command)
        if block_msg:
            stop_motors()
            await send_json(writer, {"type": "error", "msg": block_msg, "cmd": command})
            return

        active_owner = writer
        last_cmd_ms = time.ticks_ms()

        if command == target_cmd:
            return

        target_cmd = command
        log("CMD:", command)
        await send_json(writer, {"type": "ack", "cmd": command, "ok": True})

    except Exception as e:
        log("COMMAND ERROR:", repr(e))
        await send_json(writer, {"type": "error", "msg": "du lieu khong hop le"})


# ==========================================
# MOTOR LOOP & FAILSAFE
# ==========================================

async def motor_loop():
    global current_cmd

    last_target = target_cmd
    wanted_since = time.ticks_ms()

    while True:
        await asyncio.sleep_ms(10)

        if target_cmd != last_target:
            last_target = target_cmd
            wanted_since = time.ticks_ms()

        if current_cmd == target_cmd:
            continue

        if target_cmd == "dung":
            stop_motors()
            continue

        if current_cmd != "dung":
            set_motor_inputs(0, 0, 0, 0)
            current_cmd = "dung"
            await asyncio.sleep_ms(REVERSE_GAP_MS)
            continue

        if time.ticks_diff(time.ticks_ms(), wanted_since) >= DEBOUNCE_MS:
            set_motor_inputs(*MOTOR_COMMANDS[target_cmd])
            current_cmd = target_cmd
            log("MOTOR:", current_cmd, MOTOR_COMMANDS[current_cmd])


async def failsafe_loop():
    while True:
        await asyncio.sleep_ms(100)

        if (current_cmd != "dung" or target_cmd != "dung") and \
                time.ticks_diff(time.ticks_ms(), last_cmd_ms) > CMD_TIMEOUT_MS:
            stop_motors()
            log("FAILSAFE: timeout -> dung")
            await broadcast({
                "type": "failsafe",
                "cmd": "dung",
                "msg": "mat tin hieu dieu khien, xe da dung"
            })


# ==========================================
# TCP / WEBSOCKET CLIENT
# ==========================================

async def client_handler(reader, writer):
    global connected_clients

    client_connected = False

    try:
        if not await websocket_handshake(reader, writer):
            return

        connected_clients += 1
        client_connected = True
        clients.add(writer)
        client_locks[writer] = asyncio.Lock()
        client_last_cmd[writer] = "dung"

        log("WS CLIENT CONNECTED | TOTAL:", connected_clients)

        while True:
            opcode, payload = await receive_frame(reader)

            if opcode == 0x8:
                await send_frame(writer, b"", opcode=0x8)
                break
            elif opcode == 0x9:
                await send_frame(writer, payload, opcode=0xA)
            elif opcode == 0xA:
                continue
            elif opcode == 0x1:
                await handle_command(writer, payload)

    except Exception as e:
        log("CLIENT ERROR:", repr(e))

    finally:
        clients.discard(writer)
        client_locks.pop(writer, None)
        client_last_cmd.pop(writer, None)

        if client_connected:
            connected_clients -= 1
            if connected_clients == 0 or active_owner is writer:
                stop_motors()

        try:
            writer.close()
        except Exception:
            pass

        if client_connected:
            log("WS CLIENT DISCONNECTED | TOTAL:", connected_clients)
        gc.collect()


async def heartbeat():
    while True:
        await asyncio.sleep(10)
        gc.collect()
        log(
            "HEARTBEAT | STA:", sta.isconnected(),
            "| IP:", sta.ifconfig()[0] if sta.isconnected() else "--",
            "| WS:", connected_clients,
            "| CMD:", current_cmd,
            "| F/R:", sensor_state["front"], "/", sensor_state["rear"],
            "| MPU:", mpu_state["ok"],
            "| RAM:", gc.mem_free()
        )


async def main():
    global server

    log("STARTING ESP32 CAR (STA MODE)...")
    asyncio.create_task(wifi_monitor_task())

    server = await asyncio.start_server(
        client_handler,
        SERVER_HOST,
        SERVER_PORT,
        backlog=4
    )

    log("SERVER READY | Web: http://192.168.4.1 | WS: ws://192.168.4.1:80/ws")

    asyncio.create_task(heartbeat())
    asyncio.create_task(failsafe_loop())
    asyncio.create_task(motor_loop())
    asyncio.create_task(sensor_task())

    while True:
        await asyncio.sleep(1)


try:
    asyncio.run(main())

except KeyboardInterrupt:
    print("PROGRAM STOPPED")

except Exception as e:
    print("FATAL ERROR:", repr(e))
    try:
        import sys
        sys.print_exception(e)
    except Exception:
        pass

finally:
    stop_motors()
    led_onboard.value(0)
    if server:
        server.close()
    asyncio.new_event_loop()
    print("PROGRAM EXIT | FREE RAM:", free_ram())
