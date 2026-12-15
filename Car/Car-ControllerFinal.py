import network
import json
import time
import gc
import math
import struct
import ubinascii
from machine import Pin, SoftI2C, time_pulse_us

try:
    import asyncio
except ImportError:
    import uasyncio as asyncio

try:
    import hashlib
except ImportError:
    import uhashlib as hashlib

# ==========================================
# CAU HINH HE THONG
# ==========================================
WIFI_SSID = "ESP32-CAR"
WIFI_PASSWORD = "12345678"
STATIC_IP = "192.168.4.1"
SUBNET_MASK = "255.255.255.0"
GATEWAY_IP = "192.168.4.10"

SERVER_HOST = "0.0.0.0"
SERVER_PORT = 80
MAX_PAYLOAD = 1024
CMD_TIMEOUT_MS = 1000
WS_IDLE_TIMEOUT_S = 20

# L298N (IN1=26, IN2=27, IN3=33, IN4=25)
MOTOR_IN1 = 26
MOTOR_IN2 = 27
MOTOR_IN3 = 33
MOTOR_IN4 = 25
MOTOR_ENA = None
MOTOR_ENB = None
DEBOUNCE_MS = 60
REVERSE_GAP_MS = 150

# HC-SR04 (truoc 18/19, sau 32/35) - Moc tu lui 35 cm
FRONT_TRIG = 18
FRONT_ECHO = 19
REAR_TRIG = 32
REAR_ECHO = 35

SAFE_CM = 45.0           # Lui ra >= 45 cm moi dung han
WARN_CM = 40.0           # < 40 cm: ngat ga som, cam di toi
DANGER_CM = 35.0         # < 35 cm: tu dong lui ngay
CENTER_TOL_CM = 4.0
ECHO_TIMEOUT_US = 12000  # ~200 cm (chan block CPU <= 12ms de giu vung 25Hz)
SENSOR_GAP_MS = 25       # Nghi giua 2 mat doc de tranh nhieu song am
AUTO_MAX_MS = 2500
AUTO_ONLY_WHEN_CONNECTED = True
SENSOR_LOG_MS = 1000     # In thoi gian doc sensor moi 1s (doi thanh 0 de in moi chu ky)

# MPU6050 (25 Hz, +/-4g, +/-500 dps, DLPF ~10Hz)
ENABLE_IMU = True
IMU_I2C_CANDIDATES = [(15, 4), (21, 22)]
VALID_WHO_AM_I = (0x68, 0x69, 0x70, 0x71, 0x72, 0x98)
IMU_TARGET_HZ = 25
IMU_PERIOD_US = 1000000 // IMU_TARGET_HZ  # 40000 us = 25.0 Hz
IMU_CALIB_SAMPLES = 50
IMU_BATCH_SIZE = 4                        # 4 mau/goi (~160ms) gui len UI.py
FIXED_ACCEL_OFFSET = None                 # Dien (ax, ay, az) neu muon khoa cung offset

connected_clients = 0
total_messages = 0
start_time = time.ticks_ms()
server = None

clients = set()
subscribers = set()
client_locks = {}

current_cmd = "dung"
target_cmd = "dung"
last_cmd_ms = time.ticks_ms()
last_motor_stop_ms = time.ticks_ms()

front_cm = None
rear_cm = None
auto_cmd = None
auto_started_ms = 0
auto_latched_stop = False
last_rejected = None

front_read_ms = 0.0
rear_read_ms = 0.0
hc04_cycle_ms = 0.0
imu_read_ms = 0.0
imu_actual_hz = 0.0

imu_info = "tat" if not ENABLE_IMU else "dang quet"
latest_imu = None

front_trig = Pin(FRONT_TRIG, Pin.OUT, value=0)
front_echo = Pin(FRONT_ECHO, Pin.IN)
rear_trig = Pin(REAR_TRIG, Pin.OUT, value=0)
rear_echo = Pin(REAR_ECHO, Pin.IN)

motor_in1 = Pin(MOTOR_IN1, Pin.OUT, value=0)
motor_in2 = Pin(MOTOR_IN2, Pin.OUT, value=0)
motor_in3 = Pin(MOTOR_IN3, Pin.OUT, value=0)
motor_in4 = Pin(MOTOR_IN4, Pin.OUT, value=0)

if MOTOR_ENA is not None:
    ena = Pin(MOTOR_ENA, Pin.OUT, value=1)
if MOTOR_ENB is not None:
    enb = Pin(MOTOR_ENB, Pin.OUT, value=1)


def set_motor_inputs(in1, in2, in3, in4):
    motor_in1.value(in1)
    motor_in2.value(in2)
    motor_in3.value(in3)
    motor_in4.value(in4)


def stop_motors(clear_auto=False):
    global current_cmd, target_cmd, auto_cmd, last_motor_stop_ms
    if current_cmd != "dung":
        last_motor_stop_ms = time.ticks_ms()
    set_motor_inputs(0, 0, 0, 0)
    current_cmd = "dung"
    target_cmd = "dung"
    if clear_auto:
        auto_cmd = None


stop_motors(clear_auto=True)


def log(*args):
    elapsed = time.ticks_diff(time.ticks_ms(), start_time) / 1000
    print("[{:7.2f}s]".format(elapsed), *args)


def free_ram():
    gc.collect()
    return gc.mem_free()


# ==========================================
# DRIVER MPU6050 (25Hz, +/-4g, +/-500dps, DLPF 10Hz)
# ==========================================
class MPU6050:
    ACCEL_SCALE = 8192.0
    GYRO_SCALE = 65.5

    def __init__(self, i2c, addr=0x68):
        self.i2c = i2c
        self.addr = addr
        self.ax_off = self.ay_off = self.az_off = 0.0
        self.gx_off = self.gy_off = self.gz_off = 0.0
        self.pitch = 0.0
        self.roll = 0.0
        self.last_ms = None

        self.i2c.writeto_mem(self.addr, 0x6B, b"\x00")
        time.sleep_ms(50)
        self.i2c.writeto_mem(self.addr, 0x1A, b"\x05")  # DLPF ~10Hz (chong aliasing 25Hz)
        self.i2c.writeto_mem(self.addr, 0x19, b"\x13")  # 50Hz noi bo
        self.i2c.writeto_mem(self.addr, 0x1B, b"\x08")  # +/-500 dps
        self.i2c.writeto_mem(self.addr, 0x1C, b"\x08")  # +/-4g

    def read_raw_scaled(self):
        raw = self.i2c.readfrom_mem(self.addr, 0x3B, 14)
        if raw == b"\x00" * 14 or raw == b"\xff" * 14:
            raise OSError("IMU du lieu rong")
        ax, ay, az, temp, gx, gy, gz = struct.unpack(">hhhhhhh", raw)
        return (
            ax / self.ACCEL_SCALE, ay / self.ACCEL_SCALE, az / self.ACCEL_SCALE,
            gx / self.GYRO_SCALE, gy / self.GYRO_SCALE, gz / self.GYRO_SCALE,
            temp / 340.0 + 36.53,
        )

    def read_sample(self):
        ax_g, ay_g, az_g, gx_dps, gy_dps, gz_dps, temp_c = self.read_raw_scaled()
        ax_g -= self.ax_off; ay_g -= self.ay_off; az_g -= self.az_off
        gx_dps -= self.gx_off; gy_dps -= self.gy_off; gz_dps -= self.gz_off

        now = time.ticks_ms()
        acc_norm = math.sqrt(ax_g * ax_g + ay_g * ay_g + az_g * az_g)
        gyro_norm = math.sqrt(gx_dps * gx_dps + gy_dps * gy_dps + gz_dps * gz_dps)
        acc_pitch = math.degrees(math.atan2(-ax_g, math.sqrt(ay_g * ay_g + az_g * az_g) + 1e-6))
        acc_roll = math.degrees(math.atan2(ay_g, az_g if abs(az_g) > 1e-6 else 1e-6))

        if self.last_ms is None:
            self.pitch, self.roll = acc_pitch, acc_roll
        else:
            dt = time.ticks_diff(now, self.last_ms) / 1000.0
            if dt <= 0.0 or dt > 0.25:
                dt = 1.0 / IMU_TARGET_HZ
            alpha = 0.98 if abs(acc_norm - 1.0) > 0.25 else 0.92
            self.pitch = alpha * (self.pitch + gy_dps * dt) + (1.0 - alpha) * acc_pitch
            self.roll = alpha * (self.roll + gx_dps * dt) + (1.0 - alpha) * acc_roll

        self.last_ms = now
        return {
            "t": now,
            "ax": round(ax_g, 3), "ay": round(ay_g, 3), "az": round(az_g, 3),
            "gx": round(gx_dps, 2), "gy": round(gy_dps, 2), "gz": round(gz_dps, 2),
            "pitch": round(self.pitch, 1), "roll": round(self.roll, 1),
            "a_mag": round(acc_norm, 3), "g_mag": round(gyro_norm, 2),
            "temp": round(temp_c, 1),
        }


async def calibrate_imu(mpu, samples=IMU_CALIB_SAMPLES):
    sax = say = saz = sgx = sgy = sgz = 0.0
    valid = 0
    for _ in range(samples):
        try:
            ax, ay, az, gx, gy, gz, _ = mpu.read_raw_scaled()
            sax += ax; say += ay; saz += az
            sgx += gx; sgy += gy; sgz += gz
            valid += 1
        except Exception:
            pass
        await asyncio.sleep_ms(12)

    if valid < 10:
        return False

    mx, my, mz = sax / valid, say / valid, saz / valid
    mpu.gx_off, mpu.gy_off, mpu.gz_off = sgx / valid, sgy / valid, sgz / valid

    if FIXED_ACCEL_OFFSET is not None:
        mpu.ax_off, mpu.ay_off, mpu.az_off = FIXED_ACCEL_OFFSET
        log("IMU CALIB (Fixed) | A_off=({:.3f},{:.3f},{:.3f}) | G_off=({:.2f},{:.2f},{:.2f})".format(
            mpu.ax_off, mpu.ay_off, mpu.az_off, mpu.gx_off, mpu.gy_off, mpu.gz_off))
    elif abs(mx) < 0.35 and abs(my) < 0.35 and abs(abs(mz) - 1.0) < 0.35:
        target_z = 1.0 if mz >= 0.0 else -1.0
        mpu.ax_off, mpu.ay_off, mpu.az_off = mx, my, mz - target_z
        log("IMU CALIB OK | A_off=({:.3f},{:.3f},{:.3f}) | G_off=({:.2f},{:.2f},{:.2f})".format(
            mpu.ax_off, mpu.ay_off, mpu.az_off, mpu.gx_off, mpu.gy_off, mpu.gz_off))
    else:
        log("IMU CALIB (chi Gyro) | G_off=({:.2f},{:.2f},{:.2f})".format(
            mpu.gx_off, mpu.gy_off, mpu.gz_off))

    mpu.last_ms = None
    return True


def detect_and_init_imu():
    stuck_notes = []
    for sda_pin, scl_pin in IMU_I2C_CANDIDATES:
        try:
            p_sda = Pin(sda_pin, Pin.IN, Pin.PULL_UP)
            p_scl = Pin(scl_pin, Pin.IN, Pin.PULL_UP)
            time.sleep_ms(5)
            v_sda, v_scl = p_sda.value(), p_scl.value()
            if v_sda == 0 or v_scl == 0:
                stuck_notes.append("SDA={}({}) SCL={}({}) ket 0V".format(sda_pin, v_sda, scl_pin, v_scl))
                continue
            i2c = SoftI2C(scl=Pin(scl_pin), sda=Pin(sda_pin), freq=100000)
            devices = i2c.scan()
            if len(devices) > 8:
                stuck_notes.append("SDA={} SCL={} bus loi".format(sda_pin, scl_pin))
                continue
            for addr in (0x68, 0x69):
                if addr in devices:
                    who = i2c.readfrom_mem(addr, 0x75, 1)[0]
                    if who in VALID_WHO_AM_I:
                        return MPU6050(i2c, addr), "SDA={} SCL={} {} (WHO={}, +-4g, 25Hz)".format(
                            sda_pin, scl_pin, hex(addr), hex(who))
        except Exception:
            pass
    return None, (stuck_notes[0] if stuck_notes else "khong co MPU6050")


# ==========================================
# WI-FI STA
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
                stop_motors(clear_auto=True)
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
                log("WIFI STA OK | IP:", sta.ifconfig(), "| FREE RAM:", free_ram())
            else:
                log("Chua thay AP", WIFI_SSID)
        else:
            was_connected = True
        await asyncio.sleep(2)


def wifi_rssi():
    try:
        if sta.isconnected():
            return sta.status("rssi")
    except Exception:
        pass
    return None


def build_sensor_packet():
    s = latest_imu or {}
    mpu_ok = latest_imu is not None
    if auto_cmd == "xuong":
        level, msg = "NGUY HIEM", "Tu dong lui ve vung an toan ({:.0f} cm)".format(SAFE_CM)
    elif auto_cmd == "len":
        level, msg = "NGUY HIEM", "Tu dong tien ve vung an toan ({:.0f} cm)".format(SAFE_CM)
    elif below(front_cm, DANGER_CM) or below(rear_cm, DANGER_CM):
        level, msg = "NGUY HIEM", "Vat can qua sat (< {:.0f} cm)".format(DANGER_CM)
    elif below(front_cm, WARN_CM) or below(rear_cm, WARN_CM):
        level, msg = "CANH BAO", "Vao vung canh bao (< {:.0f} cm)".format(WARN_CM)
    else:
        level, msg = "AN TOAN", "Duong thoang - san sang"

    return {
        "type": "sensor", "ok": True, "t": s.get("t"),
        "level": level, "alert": level, "status": msg, "msg": msg,
        "front": front_cm, "back": rear_cm, "rear": rear_cm,
        "cmd": current_cmd, "auto": auto_cmd, "rssi": wifi_rssi(),
        "mpu_ok": mpu_ok,
        "ax": s.get("ax"), "ay": s.get("ay"), "az": s.get("az"),
        "gx": s.get("gx"), "gy": s.get("gy"), "gz": s.get("gz"),
        "pitch": s.get("pitch"), "roll": s.get("roll"),
        "a_mag": s.get("a_mag"), "g_mag": s.get("g_mag"),
        "temp": s.get("temp"),
    }


# ==========================================
# HC-SR04 (MOC 35CM) + DO THOI GIAN DOC
# ==========================================
def read_cm_timed(trig, echo):
    t0 = time.ticks_us()
    trig.value(0); time.sleep_us(2)
    trig.value(1); time.sleep_us(10)
    trig.value(0)
    duration = time_pulse_us(echo, 1, ECHO_TIMEOUT_US)
    elapsed_ms = time.ticks_diff(time.ticks_us(), t0) / 1000.0
    if duration < 0:
        return None, elapsed_ms
    cm = duration / 58.0
    return (cm if 2.0 <= cm <= 200.0 else None), elapsed_ms


def median(values):
    m = sorted(999.0 if v is None else v for v in values)[len(values) // 2]
    return None if m == 999.0 else round(m, 1)


def below(distance, limit):
    return distance is not None and distance < limit


def block_reason(cmd):
    if cmd == "dung":
        return None
    if auto_cmd is not None:
        return "xe dang tu lui ve vung an toan (truoc {} cm, sau {} cm)".format(front_cm, rear_cm)
    if cmd == "len" and below(front_cm, WARN_CM):
        return "vung canh bao phia truoc ({} cm < {:.0f} cm)".format(front_cm, WARN_CM)
    if cmd == "xuong" and below(rear_cm, WARN_CM):
        return "vung canh bao phia sau ({} cm < {:.0f} cm)".format(rear_cm, WARN_CM)
    if cmd in ("trai", "phai"):
        if below(front_cm, DANGER_CM):
            return "khong the xoay, phia truoc chi con {} cm".format(front_cm)
        if below(rear_cm, DANGER_CM):
            return "khong the xoay, phia sau chi con {} cm".format(rear_cm)
    return None


def fail_message(cmd, reason):
    return {
        "type": "fail", "cmd": cmd, "ok": False,
        "msg": "thuc thi that bai: " + reason,
        "front": front_cm, "back": rear_cm, "rear": rear_cm,
    }


def next_auto_cmd():
    if AUTO_ONLY_WHEN_CONNECTED and connected_clients == 0:
        return None
    if auto_latched_stop:
        return None
    now = time.ticks_ms()
    if auto_cmd is not None and time.ticks_diff(now, auto_started_ms) > AUTO_MAX_MS:
        return None

    front_warn = below(front_cm, WARN_CM)
    rear_warn = below(rear_cm, WARN_CM)
    front_not_safe = below(front_cm, SAFE_CM)
    rear_not_safe = below(rear_cm, SAFE_CM)

    if front_warn and rear_warn:
        diff = front_cm - rear_cm
        if abs(diff) <= CENTER_TOL_CM:
            return None
        return "len" if diff > 0 else "xuong"
    if (below(front_cm, DANGER_CM) or (auto_cmd == "xuong" and front_not_safe)) and not rear_warn:
        return "xuong"
    if (below(rear_cm, DANGER_CM) or (auto_cmd == "len" and rear_not_safe)) and not front_warn:
        return "len"
    return None


async def sensor_loop():
    global front_cm, rear_cm, auto_cmd, auto_started_ms, auto_latched_stop
    global target_cmd, last_rejected, front_read_ms, rear_read_ms, hc04_cycle_ms

    front_hist = [None, None, None]
    rear_hist = [None, None, None]
    last_sensor_log_ms = time.ticks_ms()

    while True:
        cycle_t0 = time.ticks_us()

        f_val, front_read_ms = read_cm_timed(front_trig, front_echo)
        front_hist.pop(0); front_hist.append(f_val)
        front_cm = median(front_hist)
        await asyncio.sleep_ms(SENSOR_GAP_MS)

        r_val, rear_read_ms = read_cm_timed(rear_trig, rear_echo)
        rear_hist.pop(0); rear_hist.append(r_val)
        rear_cm = median(rear_hist)
        await asyncio.sleep_ms(SENSOR_GAP_MS)

        hc04_cycle_ms = time.ticks_diff(time.ticks_us(), cycle_t0) / 1000.0

        now = time.ticks_ms()
        if SENSOR_LOG_MS == 0 or time.ticks_diff(now, last_sensor_log_ms) >= SENSOR_LOG_MS:
            last_sensor_log_ms = now
            log("SENSOR TIME | F: {}cm ({:.2f}ms) | R: {}cm ({:.2f}ms) | HC04_cycle: {:.1f}ms | IMU_read: {:.2f}ms ({:.1f}Hz)".format(
                front_cm, front_read_ms, rear_cm, rear_read_ms, hc04_cycle_ms, imu_read_ms, imu_actual_hz))

        if auto_latched_stop and not below(front_cm, WARN_CM) and not below(rear_cm, WARN_CM):
            auto_latched_stop = False
            log("AUTO UNLOCK: vat can da thoang")

        if auto_cmd is not None and time.ticks_diff(now, auto_started_ms) > AUTO_MAX_MS:
            auto_latched_stop = True
            log("AUTO TIMEOUT -> khoa tam")

        new_auto = next_auto_cmd()
        if new_auto != auto_cmd:
            prev_auto = auto_cmd
            auto_cmd = new_auto
            stopped_cmd = target_cmd
            target_cmd = "dung"
            if auto_cmd is not None and prev_auto is None:
                auto_started_ms = now
            log("AUTO:", auto_cmd, "| F:", front_cm, "R:", rear_cm)
            if auto_cmd is not None and stopped_cmd != "dung":
                last_rejected = stopped_cmd
                await broadcast(fail_message(stopped_cmd, "xe tu dong lui ve vung an toan"))
            await broadcast({
                "type": "auto", "cmd": auto_cmd or "dung",
                "front": front_cm, "back": rear_cm, "rear": rear_cm,
            })

        reason = block_reason(target_cmd)
        if reason and auto_cmd is None:
            cmd = target_cmd
            stop_motors()
            last_rejected = cmd
            log("BLOCKED:", cmd, reason)
            await broadcast(fail_message(cmd, reason))


# ==========================================
# WEBSOCKET & HTTP SERVER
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
    header = bytearray([0x80 | opcode])
    if length < 126:
        header.append(length)
    elif length <= 65535:
        header.extend([126, (length >> 8) & 0xFF, length & 0xFF])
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
        except Exception as e:
            log("BROADCAST ERROR:", repr(e))
            clients.discard(w)
            subscribers.discard(w)


async def websocket_handshake(reader, writer):
    request_line = await reader.readline()
    if not request_line:
        return False
    req_text = request_line.decode().strip()
    parts = req_text.split(" ")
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
            name, value = line.decode().strip().split(":", 1)
            name, value = name.strip().lower(), value.strip()
            if name == "sec-websocket-key":
                websocket_key = value
            elif name == "upgrade":
                websocket_upgrade = value.lower() == "websocket"
        except Exception:
            pass

    if not websocket_upgrade and path.startswith(("/sensor", "/status")):
        body = json.dumps(build_sensor_packet()).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Access-Control-Allow-Origin: *\r\nCache-Control: no-store\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
        )
        await writer.drain()
        return False

    if not websocket_key or not websocket_upgrade:
        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        return False

    log("HTTP:", req_text)
    magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    accept_key = ubinascii.b2a_base64(hashlib.sha1((websocket_key + magic).encode()).digest()).strip()
    writer.write(
        b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
        b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept_key + b"\r\n\r\n"
    )
    await writer.drain()
    log("WEBSOCKET HANDSHAKE OK")
    return True


async def receive_frame(reader):
    first = await read_exactly(reader, 2)
    opcode = first[0] & 0x0F
    masked = (first[1] & 0x80) != 0
    length = first[1] & 0x7F
    if length == 126:
        ext = await read_exactly(reader, 2)
        length = (ext[0] << 8) | ext[1]
    elif length == 127:
        ext = await read_exactly(reader, 8)
        length = 0
        for b in ext:
            length = (length << 8) | b
    if length > MAX_PAYLOAD:
        raise ValueError("WebSocket payload too large")
    if not masked:
        raise ValueError("Client frame must be masked")
    mask = await read_exactly(reader, 4)
    payload = bytearray(await read_exactly(reader, length))
    for i in range(length):
        payload[i] ^= mask[i % 4]
    return opcode, bytes(payload)


MOTOR_COMMANDS = {
    "len": (1, 0, 1, 0),
    "xuong": (0, 1, 0, 1),
    "trai": (0, 1, 1, 0),
    "phai": (1, 0, 0, 1),
    "dung": (0, 0, 0, 0),
}


async def handle_command(writer, raw_message):
    global total_messages, target_cmd, last_cmd_ms, last_rejected, auto_latched_stop
    try:
        data = json.loads(raw_message.decode())
        if not isinstance(data, dict):
            raise ValueError("JSON must be an object")
        command = data.get("cmd")

        if command in ("sensor", "sensors", "status"):
            await send_json(writer, build_sensor_packet())
            return
        if command == "sub":
            subscribers.add(writer)
            log("IMU SUBSCRIBED (25Hz)")
            return
        if command not in MOTOR_COMMANDS:
            await send_json(writer, {"type": "error", "msg": "lenh khong hop le", "cmd": command})
            return

        total_messages += 1
        last_cmd_ms = time.ticks_ms()
        if command != "dung" and command != target_cmd:
            auto_latched_stop = False

        reason = block_reason(command)
        if reason:
            target_cmd = "dung"
            if command != last_rejected:
                last_rejected = command
                log("REJECT:", command, reason)
                await send_json(writer, fail_message(command, reason))
            return

        last_rejected = None
        if command == target_cmd:
            return
        if command == "dung":
            stop_motors()
        else:
            target_cmd = command
        log("CMD:", command)
        await send_json(writer, {"type": "ack", "cmd": command, "ok": True})
    except Exception as e:
        log("COMMAND ERROR:", repr(e))
        await send_json(writer, {"type": "error", "msg": "du lieu khong hop le"})


async def motor_loop():
    global current_cmd, last_motor_stop_ms
    last_wanted = "dung"
    wanted_since = time.ticks_ms()
    while True:
        await asyncio.sleep_ms(10)
        wanted = auto_cmd or target_cmd
        if wanted != last_wanted:
            last_wanted = wanted
            wanted_since = time.ticks_ms()
        if current_cmd == wanted:
            continue
        if current_cmd != "dung":
            set_motor_inputs(0, 0, 0, 0)
            current_cmd = "dung"
            last_motor_stop_ms = time.ticks_ms()
            continue
        now = time.ticks_ms()
        if time.ticks_diff(now, last_motor_stop_ms) < REVERSE_GAP_MS:
            continue
        if auto_cmd is not None or time.ticks_diff(now, wanted_since) >= DEBOUNCE_MS:
            set_motor_inputs(*MOTOR_COMMANDS[wanted])
            current_cmd = wanted
            log("MOTOR:", current_cmd, MOTOR_COMMANDS[current_cmd])


async def failsafe_loop():
    while True:
        await asyncio.sleep_ms(100)
        if auto_cmd is None and (current_cmd != "dung" or target_cmd != "dung") and \
                time.ticks_diff(time.ticks_ms(), last_cmd_ms) > CMD_TIMEOUT_MS:
            stop_motors()
            log("FAILSAFE: timeout -> dung")
            await broadcast({"type": "failsafe", "cmd": "dung", "msg": "mat tin hieu dieu khien, xe da dung"})


async def imu_loop():
    global imu_info, latest_imu, imu_read_ms, imu_actual_hz
    if not ENABLE_IMU:
        imu_info = "tat"
        latest_imu = None
        return

    mpu = None
    batch = []
    overflow = False
    fail_streak = 0
    last_logged_info = None
    next_us = time.ticks_us()
    hz_count = 0
    hz_t0 = time.ticks_ms()

    while True:
        if mpu is None:
            mpu, info = detect_and_init_imu()
            imu_info = info
            if info != last_logged_info:
                log("IMU:", info)
                last_logged_info = info
            if mpu is None:
                latest_imu = None
                imu_actual_hz = 0.0
                batch = []
                await asyncio.sleep(10)
                continue
            await calibrate_imu(mpu)
            next_us = time.ticks_us()
            hz_count = 0
            hz_t0 = time.ticks_ms()

        next_us = time.ticks_add(next_us, IMU_PERIOD_US)
        rem_ms = time.ticks_diff(next_us, time.ticks_us()) // 1000
        if rem_ms > 0:
            await asyncio.sleep_ms(rem_ms)
        else:
            if rem_ms < -120:
                next_us = time.ticks_us()
            await asyncio.sleep_ms(0)

        try:
            t_i0 = time.ticks_us()
            sample = mpu.read_sample()
            imu_read_ms = time.ticks_diff(time.ticks_us(), t_i0) / 1000.0
            fail_streak = 0
            latest_imu = sample

            hz_count += 1
            now_ms = time.ticks_ms()
            dt_hz = time.ticks_diff(now_ms, hz_t0)
            if dt_hz >= 1000:
                imu_actual_hz = hz_count * 1000.0 / dt_hz
                hz_count = 0
                hz_t0 = now_ms
        except Exception as e:
            fail_streak += 1
            if fail_streak >= 15:
                mpu = None
                latest_imu = None
                imu_actual_hz = 0.0
                batch = []
                imu_info = "mat ket noi I2C"
                if imu_info != last_logged_info:
                    log("IMU:", imu_info, repr(e))
                    last_logged_info = imu_info
                fail_streak = 0
            continue

        if not subscribers:
            if batch:
                batch = []
            continue

        batch.append(sample)
        if len(batch) > 12:
            batch = batch[-12:]
            overflow = True
        if len(batch) < IMU_BATCH_SIZE:
            continue

        packet = {
            "type": "imu", "cmd": current_cmd, "auto": auto_cmd is not None,
            "front": front_cm, "rear": rear_cm, "rssi": wifi_rssi(),
            "overflow": overflow, "data": batch,
        }
        batch = []
        overflow = False
        for w in list(subscribers):
            try:
                await send_json(w, packet)
            except Exception as e:
                log("IMU SEND ERROR:", repr(e))
                subscribers.discard(w)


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
        log("WEBSOCKET CLIENT CONNECTED | CLIENTS:", connected_clients)

        while True:
            opcode, payload = await asyncio.wait_for(receive_frame(reader), WS_IDLE_TIMEOUT_S)
            if opcode == 0x8:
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
        subscribers.discard(writer)
        client_locks.pop(writer, None)
        if client_connected:
            connected_clients -= 1
            if connected_clients == 0:
                stop_motors(clear_auto=True)
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        if client_connected:
            log("CLIENT DISCONNECTED | CLIENTS:", connected_clients)
        gc.collect()


async def heartbeat():
    while True:
        await asyncio.sleep(5)
        gc.collect()
        s = latest_imu
        imu_str = "ax={} ay={} az={} p={} r={} T={}C".format(
            s["ax"], s["ay"], s["az"], s["pitch"], s["roll"], s["temp"]
        ) if s else imu_info
        log(
            "HEARTBEAT | STA:", sta.isconnected(),
            "| IP:", sta.ifconfig()[0] if sta.isconnected() else "--",
            "| RSSI:", wifi_rssi(), "| CLIENTS:", connected_clients,
            "| CMD:", current_cmd, "| AUTO:", auto_cmd,
            "| F:", front_cm, "| R:", rear_cm,
            "| IMU:", imu_str, "| Hz:", round(imu_actual_hz, 1),
            "| RAM:", gc.mem_free()
        )


async def main():
    global server
    log("STARTING ESP32 CAR (STA MODE - 25Hz IMU - AUTO 35CM)")
    f0, f_ms = read_cm_timed(front_trig, front_echo)
    time.sleep_ms(SENSOR_GAP_MS)
    r0, r_ms = read_cm_timed(rear_trig, rear_echo)
    log("SELF-TEST HC-SR04 | F: {} cm ({:.2f}ms) | R: {} cm ({:.2f}ms)".format(
        round(f0, 1) if f0 else None, f_ms,
        round(r0, 1) if r0 else None, r_ms
    ))

    asyncio.create_task(wifi_monitor_task())
    server = await asyncio.start_server(client_handler, SERVER_HOST, SERVER_PORT, backlog=4)
    log("ESP32 CAR READY | ws://192.168.4.1:80/ws")

    asyncio.create_task(heartbeat())
    asyncio.create_task(failsafe_loop())
    asyncio.create_task(motor_loop())
    asyncio.create_task(sensor_loop())
    asyncio.create_task(imu_loop())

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
    stop_motors(clear_auto=True)
    if server:
        server.close()
    asyncio.new_event_loop()
    print("PROGRAM EXIT | FREE RAM:", free_ram())
