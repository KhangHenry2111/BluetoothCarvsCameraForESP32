import network
import asyncio
import json
import time
import gc
import ubinascii
from machine import Pin

try:
    import hashlib
except ImportError:
    import uhashlib as hashlib


# ==========================================
# GIAO THUC (dong bo voi UI.py)
# ------------------------------------------
# PC  -> ESP : {"cmd": "len|xuong|trai|phai|dung"}
# ESP -> PC  : {"type":"ack","cmd":...,"ok":true}      (chi gui khi lenh DOI)
#              {"type":"error","msg":"..."}            (lenh sai / JSON sai)
#              {"type":"failsafe","cmd":"dung","msg":..} (mat tin hieu -> tu dung)
# Lenh lap lai cung gia tri = keepalive, ESP khong tra loi.
# ==========================================

WIFI_SSID = "ESP32-CAR"
WIFI_PASSWORD = "12345678"

SERVER_HOST = "0.0.0.0"
SERVER_PORT = 80
MAX_PAYLOAD = 1024

# Neu qua CMD_TIMEOUT_MS khong nhan duoc lenh nao (ke ca keepalive) -> tu dung xe.
# PC/UI phai gui lai lenh hien tai moi ~300ms khi dang giu huong.
CMD_TIMEOUT_MS = 1000

# L298N inputs (day thuc te: IN1=26, IN2=27, IN3=33, IN4=25)
MOTOR_IN1 = 26
MOTOR_IN2 = 27
MOTOR_IN3 = 33
MOTOR_IN4 = 25

# ENA/ENB: de None neu da cam jumper hoac noi thang len 5V.
MOTOR_ENA = None
MOTOR_ENB = None

# Giam dong khoi dong / xung dien khi dong cat motor (nguyen nhan sut ap -> rot WiFi):
DEBOUNCE_MS = 60        # lenh di phai on dinh toi thieu bay nhieu ms moi chay (loc nhay cang)
REVERSE_GAP_MS = 100    # doi chieu truc tiep: dung motor truoc, nghi bay nhieu ms roi moi dao

connected_clients = 0
total_messages = 0
start_time = time.ticks_ms()
server = None
clients = set()

current_cmd = "dung"     # lenh dang thuc su chay tren motor
target_cmd = "dung"      # lenh PC muon; motor_loop se ap dung (co debounce/dead-time)
last_cmd_ms = time.ticks_ms()

# Khoa ghi: tranh nhieu coroutine cung write/drain mot socket (Stream.out_buf dung chung)
write_lock = asyncio.Lock()

motor_in1 = Pin(MOTOR_IN1, Pin.OUT)
motor_in2 = Pin(MOTOR_IN2, Pin.OUT)
motor_in3 = Pin(MOTOR_IN3, Pin.OUT)
motor_in4 = Pin(MOTOR_IN4, Pin.OUT)

if MOTOR_ENA is not None:
    ena = Pin(MOTOR_ENA, Pin.OUT, value=1)
if MOTOR_ENB is not None:
    enb = Pin(MOTOR_ENB, Pin.OUT, value=1)


def set_motor_inputs(in1, in2, in3, in4):
    motor_in1.value(in1)
    motor_in2.value(in2)
    motor_in3.value(in3)
    motor_in4.value(in4)


def stop_motors():
    global current_cmd, target_cmd
    set_motor_inputs(0, 0, 0, 0)
    current_cmd = "dung"
    target_cmd = "dung"


stop_motors()

# ==========================================
# LOGGING
# ==========================================

def log(*args):
    elapsed = time.ticks_diff(time.ticks_ms(), start_time) / 1000
    print("[{:7.2f}s]".format(elapsed), *args)


def free_ram():
    gc.collect()
    return gc.mem_free()


# ==========================================
# WIFI ACCESS POINT
# ==========================================

def start_wifi():
    log("STARTING WIFI")

    ap = network.WLAN(network.AP_IF)

    if ap.active():
        ap.active(False)
        time.sleep(1)

    ap.config(
        essid=WIFI_SSID,
        password=WIFI_PASSWORD,
        channel=6,
        authmode=network.AUTH_WPA2_PSK,
        hidden=False,
        max_clients=4
    )

    ap.active(True)

    for _ in range(20):
        if ap.active():
            break
        time.sleep_ms(250)

    ap.ifconfig((
        "192.168.4.1",
        "255.255.255.0",
        "192.168.4.1",
        "192.168.4.1"
    ))

    if not ap.active():
        raise RuntimeError("WiFi AP failed to start")

    log("WIFI STARTED")
    log("SSID:", WIFI_SSID)
    log("IP:", ap.ifconfig())
    log("FREE RAM:", free_ram())

    return ap


# ==========================================
# STREAM HELPERS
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

    async with write_lock:
        writer.write(header)
        writer.write(payload)
        await writer.drain()


async def send_json(writer, data):
    await send_frame(writer, json.dumps(data))


async def broadcast(data):
    for w in list(clients):
        try:
            await send_json(w, data)
        except Exception as e:
            log("BROADCAST ERROR:", repr(e))
            clients.discard(w)


# ==========================================
# WEBSOCKET HANDSHAKE
# ==========================================

async def websocket_handshake(reader, writer):
    request_line = await reader.readline()

    if not request_line:
        return False

    log("HTTP:", request_line.decode().strip())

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

    if not websocket_key or not websocket_upgrade:
        writer.write(
            b"HTTP/1.1 400 Bad Request\r\n"
            b"Content-Length: 0\r\n"
            b"Connection: close\r\n\r\n"
        )
        await writer.drain()
        return False

    magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    digest = hashlib.sha1((websocket_key + magic).encode()).digest()
    accept_key = ubinascii.b2a_base64(digest).strip()

    writer.write(
        b"HTTP/1.1 101 Switching Protocols\r\n"
        b"Upgrade: websocket\r\n"
        b"Connection: Upgrade\r\n"
        b"Sec-WebSocket-Accept: " + accept_key + b"\r\n"
        b"\r\n"
    )
    await writer.drain()

    log("WEBSOCKET HANDSHAKE OK")
    return True


# ==========================================
# RECEIVE WEBSOCKET FRAME
# ==========================================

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
# COMMAND HANDLER
# ==========================================

# (IN1, IN2, IN3, IN4)
# Thuc te: IN1 = banh trai tien, IN2 = banh trai lui
#          IN3 = banh phai tien, IN4 = banh phai lui
MOTOR_COMMANDS = {
    "len":   (1, 0, 1, 0),   # tien: IN1 + IN3
    "xuong": (0, 1, 0, 1),   # lui:  IN2 + IN4
    "trai":  (0, 1, 1, 0),   # xoay trai: IN2 lui, IN3 tien
    "phai":  (1, 0, 0, 1),   # xoay phai: IN1 tien, IN4 lui
    "dung":  (0, 0, 0, 0)
}


async def handle_command(writer, raw_message):
    global total_messages, target_cmd, last_cmd_ms

    try:
        data = json.loads(raw_message.decode())

        if not isinstance(data, dict):
            raise ValueError("JSON must be an object")

        command = data.get("cmd")

        if command not in MOTOR_COMMANDS:
            await send_json(writer, {
                "type": "error",
                "msg": "lenh khong hop le",
                "cmd": command
            })
            return

        total_messages += 1
        last_cmd_ms = time.ticks_ms()   # keepalive: luon lam moi bo dem

        if command == target_cmd:
            return                       # khong doi -> khong tra loi

        if command == "dung":
            stop_motors()                # dung thi dung NGAY, khong debounce
        else:
            target_cmd = command         # motor_loop se ap dung (debounce + dead-time)
        log("CMD:", command)

        await send_json(writer, {
            "type": "ack",
            "cmd": command,
            "ok": True
        })

    except Exception as e:
        log("COMMAND ERROR:", repr(e))
        await send_json(writer, {
            "type": "error",
            "msg": "du lieu khong hop le"
        })


# ==========================================
# MOTOR LOOP: debounce + dead-time khi doi chieu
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
            # Doi chieu truc tiep (vd len -> xuong): dung truoc, nghi, roi moi dao
            set_motor_inputs(0, 0, 0, 0)
            current_cmd = "dung"
            await asyncio.sleep_ms(REVERSE_GAP_MS)
            continue

        if time.ticks_diff(time.ticks_ms(), wanted_since) >= DEBOUNCE_MS:
            set_motor_inputs(*MOTOR_COMMANDS[target_cmd])
            current_cmd = target_cmd
            log("MOTOR:", current_cmd, MOTOR_COMMANDS[current_cmd])


# ==========================================
# FAILSAFE: mat lenh/keepalive -> dung xe
# ==========================================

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
        log("TCP CLIENT CONNECTED")

        if not await websocket_handshake(reader, writer):
            return

        connected_clients += 1
        client_connected = True
        clients.add(writer)

        log("WEBSOCKET CLIENT CONNECTED | CLIENTS:", connected_clients)

        while True:
            opcode, payload = await receive_frame(reader)

            if opcode == 0x8:
                log("CLIENT REQUESTED CLOSE")
                await send_frame(writer, b"", opcode=0x8)
                break
            elif opcode == 0x9:
                await send_frame(writer, payload, opcode=0xA)
            elif opcode == 0xA:
                continue
            elif opcode == 0x1:
                await handle_command(writer, payload)
            else:
                log("UNSUPPORTED FRAME:", opcode)

    except Exception as e:
        log("CLIENT ERROR:", repr(e))

    finally:
        clients.discard(writer)

        if client_connected:
            connected_clients -= 1
            if connected_clients == 0:
                stop_motors()

        try:
            writer.close()
        except Exception:
            pass

        log("CLIENT DISCONNECTED | CLIENTS:", connected_clients)
        gc.collect()


# ==========================================
# HEARTBEAT
# ==========================================

async def heartbeat():
    while True:
        await asyncio.sleep(10)
        gc.collect()
        ap = network.WLAN(network.AP_IF)
        log(
            "HEARTBEAT",
            "| WIFI:", ap.active(),
            "| CLIENTS:", connected_clients,
            "| CMD:", current_cmd,
            "| MESSAGES:", total_messages,
            "| RAM:", gc.mem_free()
        )


# ==========================================
# MAIN
# ==========================================

async def main():
    global server

    start_wifi()

    log("STARTING ASYNCIO WEBSOCKET SERVER")

    server = await asyncio.start_server(
        client_handler,
        SERVER_HOST,
        SERVER_PORT,
        backlog=2
    )

    log("ESP32 CAR READY | ws://192.168.4.1:80/ws")

    asyncio.create_task(heartbeat())
    asyncio.create_task(failsafe_loop())
    asyncio.create_task(motor_loop())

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
    if server:
        server.close()
    asyncio.new_event_loop()
    print("PROGRAM EXIT")
    print("FREE RAM:", free_ram())


