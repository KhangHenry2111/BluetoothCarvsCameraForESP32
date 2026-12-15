import asyncio
import csv
import json
import math
import os
import re
import subprocess
import time
import webbrowser

import aiohttp
from aiohttp import web, WSMsgType


IMU_KEYS = ["ax", "ay", "az", "gx", "gy", "gz", "pitch", "roll", "a_mag", "g_mag", "temp"]
FIELDS = ["sample", "ts_ms", "t_esp_ms", "cmd", "auto", "rssi", "front_cm", "rear_cm"] + IMU_KEYS
record_rows = None
record_name = "data"


def record_imu(p):
    if record_rows is None:
        return
    ts = int(time.time() * 1000)
    for s in p.get("data", []):
        record_rows.append({
            "sample": len(record_rows) + 1, "ts_ms": ts, "t_esp_ms": s.get("t"),
            "cmd": p.get("cmd"), "auto": int(bool(p.get("auto"))),
            "rssi": p.get("rssi"), "front_cm": p.get("front"), "rear_cm": p.get("rear"),
            **{k: s.get(k) for k in IMU_KEYS},
        })


def reset_ml_stream():
    global ml_segment_cmd, ml_segment_start_ms, ml_last_sample_ms
    global ml_window_start_ms, ml_window_samples
    ml_segment_cmd = None
    ml_segment_start_ms = None
    ml_last_sample_ms = None
    ml_window_start_ms = None
    ml_window_samples = []


def ml_sample_std(values):
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(
        sum((value - mean) ** 2 for value in values) / (len(values) - 1)
    )


def extract_ml_features(window):
    accel = [
        [sample[key] for key in ("ax", "ay", "az")]
        for sample in window
    ]
    gyro = [
        [sample[key] for key in ("gx", "gy", "gz")]
        for sample in window
    ]
    accel_magnitudes = [
        math.sqrt(sum(value**2 for value in row))
        for row in accel
    ]
    gyro_magnitudes = [
        math.sqrt(sum(value**2 for value in row))
        for row in gyro
    ]
    means = [
        sum(row[axis] for row in accel) / len(accel)
        for axis in range(3)
    ]
    dynamic_accel = [
        sum((row[axis] - means[axis]) ** 2 for axis in range(3))
        for row in accel
    ]
    delta_seconds = [
        (window[index + 1]["t"] - window[index]["t"]) / 1000.0
        for index in range(len(window) - 1)
    ]
    if not delta_seconds or any(delta <= 0 for delta in delta_seconds):
        raise ValueError("Cửa sổ IMU có timestamp không tăng")
    jerk_squared = []
    for index, delta in enumerate(delta_seconds):
        jerk_squared.append(
            sum(
                ((accel[index + 1][axis] - accel[index][axis]) / delta) ** 2
                for axis in range(3)
            )
        )

    return {
        "a_mag_std": ml_sample_std(accel_magnitudes),
        "a_mag_max": max(accel_magnitudes),
        "g_mag_mean": sum(gyro_magnitudes) / len(gyro_magnitudes),
        "g_mag_std": ml_sample_std(gyro_magnitudes),
        "g_mag_max": max(gyro_magnitudes),
        "gx_maxabs": max(abs(row[0]) for row in gyro),
        "gy_maxabs": max(abs(row[1]) for row in gyro),
        "gz_maxabs": max(abs(row[2]) for row in gyro),
        "acc_dyn_rms": math.sqrt(sum(dynamic_accel) / len(dynamic_accel)),
        "jerk_rms": math.sqrt(sum(jerk_squared) / len(jerk_squared)),
    }


def load_ml_model():
    global ml_model, ml_gyro_bias, ml_dataframe, ml_status
    global ML_FEATURES, ML_WINDOW_MS, ML_WINDOW_STEP_MS, ML_MIN_SAMPLES
    global ML_SETTLE_MS, ml_threshold
    try:
        import joblib
        import pandas
    except ImportError as e:
        ml_status = {
            "text": "ML: THIẾU THƯ VIỆN",
            "level": "bad",
            "detail": f"Cài joblib, pandas, numpy, scikit-learn: {e}",
            "score": None,
        }
        log("ML MODEL DISABLED:", repr(e))
        return

    if not os.path.isfile(ML_MODEL_PATH):
        ml_status = {
            "text": "ML: CHƯA CÓ MÔ HÌNH",
            "level": "bad",
            "detail": f"Không tìm thấy {ML_MODEL_PATH}",
            "score": None,
        }
        log("ML MODEL NOT FOUND:", ML_MODEL_PATH)
        return

    bundle = joblib.load(ML_MODEL_PATH)
    expected_features = [
        "a_mag_std",
        "a_mag_max",
        "g_mag_mean",
        "g_mag_std",
        "g_mag_max",
        "gx_maxabs",
        "gy_maxabs",
        "gz_maxabs",
        "acc_dyn_rms",
        "jerk_rms",
    ]
    if bundle.get("features") != expected_features:
        raise ValueError(
            f"Model feature schema mismatch: expected {expected_features}, "
            f"received {bundle.get('features')}"
        )
    try:
        ML_FEATURES = list(bundle["features"])
        ML_WINDOW_MS = int(bundle["window_ms"])
        ML_WINDOW_STEP_MS = int(bundle["window_step_ms"])
        ML_MIN_SAMPLES = int(bundle["minimum_samples"])
        ML_SETTLE_MS = int(bundle.get("settle_ms", 0))
        ml_threshold = float(bundle["threshold"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"V2 model bundle has invalid metadata: {e}") from e
    if ML_WINDOW_MS != 400 or ML_WINDOW_STEP_MS != 100 or ML_MIN_SAMPLES != 8:
        raise ValueError("Isolation Forest V2 must use 400 ms windows, 100 ms stride, 8 samples")
    ml_model = bundle["model"]
    ml_dataframe = pandas.DataFrame
    ml_status = {
        "text": "ML: SẴN SÀNG",
        "level": "ok",
        "detail": "Chờ xe chạy tiến/lùi để phân tích",
        "score": None,
    }
    log(
        "ML MODEL LOADED:",
        ML_MODEL_PATH,
        "| WINDOW:",
        ML_WINDOW_MS,
        "| FEATURES:",
        len(ML_FEATURES),
        "| THRESHOLD:",
        ml_threshold,
    )


async def publish_ml_status(text, level, detail, score=None):
    global ml_status
    status = {"text": text, "level": level, "detail": detail, "score": score}
    if status == ml_status:
        return
    ml_status = status
    await broadcast({"ml": status})


async def process_ml_packet(packet):
    global ml_segment_cmd, ml_segment_start_ms, ml_last_sample_ms
    global ml_window_start_ms, ml_window_samples

    if ml_model is None:
        return

    command = packet.get("cmd")
    for sample in packet.get("data", []):
        try:
            sample_ms = int(sample["t"])
            axes = {
                key: float(sample[key])
                for key in ("ax", "ay", "az", "gx", "gy", "gz")
            }
            if not all(math.isfinite(value) for value in axes.values()):
                raise ValueError("IMU sample contains a non-finite value")
        except (KeyError, TypeError, ValueError) as e:
            reset_ml_stream()
            await publish_ml_status(
                "ML: DỮ LIỆU LỖI", "bad", f"Mẫu IMU không hợp lệ: {e}"
            )
            continue

        gap = sample_ms - ml_last_sample_ms if ml_last_sample_ms is not None else None
        new_segment = (
            ml_segment_cmd is None or command != ml_segment_cmd or
            (gap is not None and (gap <= 0 or gap > ML_MAX_GAP_MS))
        )
        if new_segment:
            reset_ml_stream()
            ml_segment_cmd = command
            ml_segment_start_ms = sample_ms
            ml_last_sample_ms = sample_ms
            if command not in ("len", "xuong"):
                await publish_ml_status(
                    "ML: CHỜ XE CHẠY", "warn",
                    "Mô hình phân tích khi xe tiến hoặc lùi",
                )
                continue
            if ML_SETTLE_MS > 0:
                await publish_ml_status(
                    "ML: ĐANG ỔN ĐỊNH", "warn",
                    f"Bỏ qua {ML_SETTLE_MS} ms đầu sau khi đổi lệnh",
                )
                continue
        else:
            ml_last_sample_ms = sample_ms
        if command not in ("len", "xuong"):
            await publish_ml_status(
                "ML: CHỜ XE CHẠY", "warn",
                "Mô hình phân tích khi xe tiến hoặc lùi",
            )
            continue

        if sample_ms - ml_segment_start_ms < ML_SETTLE_MS:
            continue

        if ml_window_start_ms is None:
            ml_window_start_ms = sample_ms
            ml_window_samples = []
            await publish_ml_status(
                "ML: ĐANG THU MẪU", "warn",
                "Đang thu thập cửa sổ chuyển động MPU6050",
            )

        axes["t"] = sample_ms
        axes["a_mag"] = math.sqrt(
            axes["ax"] ** 2 + axes["ay"] ** 2 + axes["az"] ** 2
        )
        ml_window_samples.append(axes)

        while (
            ml_window_start_ms is not None
            and sample_ms >= ml_window_start_ms + ML_WINDOW_MS
        ):
            window_end = ml_window_start_ms + ML_WINDOW_MS
            window = [
                row for row in ml_window_samples
                if ml_window_start_ms <= row["t"] < window_end
            ]
            if len(window) >= ML_MIN_SAMPLES:
                features = extract_ml_features(window)
                frame = ml_dataframe([features], columns=ML_FEATURES)
                anomaly_score = float(-ml_model.score_samples(frame)[0])
                threshold = ml_threshold
                is_anomaly = anomaly_score > threshold
                if is_anomaly:
                    await publish_ml_status(
                        "ML: BẤT THƯỜNG", "bad",
                        f"Điểm {anomaly_score:.4f} > ngưỡng {threshold:.4f} | {command}",
                        anomaly_score,
                    )
                else:
                    await publish_ml_status(
                        "ML: BÌNH THƯỜNG", "ok",
                        f"Điểm {anomaly_score:.4f} | ngưỡng {threshold:.4f} | {command}",
                        anomaly_score,
                    )
            ml_window_start_ms += ML_WINDOW_STEP_MS
            ml_window_samples = [
                row for row in ml_window_samples
                if row["t"] >= ml_window_start_ms
            ]


def evaluate_recording_csv(csv_path):
    if ml_model is None or ml_dataframe is None:
        raise RuntimeError("Mô hình ML chưa sẵn sàng")

    segments = []
    current_segment = []
    previous_ms = None
    previous_cmd = None

    with open(csv_path, newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        required = {"t_esp_ms", "cmd", "ax", "ay", "az", "gx", "gy", "gz"}
        missing = required.difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f"CSV thiếu cột: {', '.join(sorted(missing))}")

        for line_number, row in enumerate(reader, start=2):
            try:
                sample = {
                    "t": int(row["t_esp_ms"]),
                    "cmd": row["cmd"].strip().lower(),
                    **{
                        key: float(row[key])
                        for key in ("ax", "ay", "az", "gx", "gy", "gz")
                    },
                }
                if not all(math.isfinite(sample[key]) for key in ("ax", "ay", "az", "gx", "gy", "gz")):
                    raise ValueError("giá trị IMU không hữu hạn")
            except (TypeError, ValueError, KeyError) as e:
                raise ValueError(f"Dòng CSV {line_number} không hợp lệ: {e}") from e

            gap = sample["t"] - previous_ms if previous_ms is not None else None
            starts_segment = (
                previous_ms is None or sample["cmd"] != previous_cmd or
                gap <= 0 or gap > ML_MAX_GAP_MS
            )
            if starts_segment and current_segment:
                segments.append(current_segment)
                current_segment = []
            current_segment.append(sample)
            previous_ms = sample["t"]
            previous_cmd = sample["cmd"]

    if current_segment:
        segments.append(current_segment)

    prediction_rows = []
    for segment_id, segment in enumerate(segments, start=1):
        command = segment[0]["cmd"]
        if command not in ("len", "xuong"):
            continue

        segment_start_ms = segment[0]["t"]
        settled = [
            sample for sample in segment
            if sample["t"] - segment_start_ms >= ML_SETTLE_MS
        ]
        if not settled:
            continue

        first_sample_ms = settled[0]["t"]
        relative_end_ms = settled[-1]["t"] - first_sample_ms
        for offset_ms in range(
            0,
            int(relative_end_ms) - ML_WINDOW_MS + 1,
            ML_WINDOW_STEP_MS,
        ):
            window_start_ms = first_sample_ms + offset_ms
            window_end_ms = window_start_ms + ML_WINDOW_MS
            window = [
                sample for sample in settled
                if window_start_ms <= sample["t"] < window_end_ms
            ]
            if len(window) < ML_MIN_SAMPLES:
                continue

            row = {
                "segment": segment_id,
                "cmd": command,
                "t_start_ms": window[0]["t"],
                "t_end_ms": window[-1]["t"],
                "samples": len(window),
            }
            row.update(extract_ml_features(window))
            prediction_rows.append(row)

    if not prediction_rows:
        raise ValueError("CSV chưa có đủ mẫu tiến/lùi để tạo cửa sổ đánh giá")

    frame = ml_dataframe(
        [{key: row[key] for key in ML_FEATURES} for row in prediction_rows],
        columns=ML_FEATURES,
    )
    threshold = ml_threshold
    scores = -ml_model.score_samples(frame)
    for row, score in zip(prediction_rows, scores):
        row["anomaly_score"] = float(score)
        row["threshold"] = threshold
        row["prediction"] = "bat_thuong" if score > threshold else "binh_thuong"

    output_path = os.path.splitext(csv_path)[0] + "_predictions.csv"
    with open(output_path, "w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(destination, fieldnames=list(prediction_rows[0]))
        writer.writeheader()
        writer.writerows(prediction_rows)

    anomaly_rows = [row for row in prediction_rows if row["prediction"] == "bat_thuong"]
    return {
        "windows": len(prediction_rows),
        "anomalies": len(anomaly_rows),
        "normal": len(prediction_rows) - len(anomaly_rows),
        "threshold": threshold,
        "max_score": max(row["anomaly_score"] for row in prediction_rows),
        "top_anomaly": max(anomaly_rows, key=lambda row: row["anomaly_score"]) if anomaly_rows else None,
        "predictions_path": output_path,
    }


# ==========================================
# CONFIGURATION
# ==========================================

ESP_URL = "ws://192.168.4.12:80/ws"
ESP_SENSOR_HTTP_URL = "http://192.168.4.12/sensor"

# Địa chỉ camera ESP32-S3-CAM (IP tĩnh .10 - Wi-Fi AP ESP32-CAR)
CAMERA_URL = "ws://192.168.4.10/ws"
CAMERA_HTTP_BASE = "http://192.168.4.10"
CAMERA_MJPEG_URL = "http://192.168.4.10:81/stream"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OFFLINE_SAVE_DIR = os.path.join(BASE_DIR, "offline_captures")

UI_HOST = "127.0.0.1"
UI_PORT = 8000
ML_MODEL_PATH = os.path.abspath(os.path.join(
    BASE_DIR, "..", "MachineLearning", "Models", "isolation_forest_v2.joblib"
))
ML_FEATURES = [
    "a_mag_std",
    "a_mag_max",
    "g_mag_mean",
    "g_mag_std",
    "g_mag_max",
    "gx_maxabs",
    "gy_maxabs",
    "gz_maxabs",
    "acc_dyn_rms",
    "jerk_rms",
]
ML_WINDOW_MS = 400
ML_WINDOW_STEP_MS = 100
ML_MIN_SAMPLES = 8
ML_SETTLE_MS = 0
ML_MAX_GAP_MS = 200
RECORD_LOG_DIR = os.path.join(BASE_DIR, "logs")
ml_threshold = None

ESP_HEARTBEAT = 15
ESP_MAX_MSG_SIZE = 64 * 1024

KEEPALIVE_S = 0.3
SENSOR_POLL_S = 0.3

ON_THRESHOLD = 0.35
OFF_THRESHOLD = 0.22
MIN_INTERVAL = 0.10

VALID_COMMANDS = {"len", "xuong", "trai", "phai", "dung"}

esp = None
esp_send_lock = None
uis = set()
controller_status = "Chưa kết nối"
controller_last_command = None

active_cmd = "dung"
last_send = 0.0

latest_sensor = None
latest_rssi = None
last_sensor_rx = 0.0
last_logged_level = None
ml_model = None
ml_gyro_bias = 0.0
ml_dataframe = None
ml_status = {
    "text": "ML: CHƯA KHỞI TẠO",
    "level": "warn",
    "detail": "Đang nạp mô hình...",
    "score": None,
}
ml_segment_cmd = None
ml_segment_start_ms = None
ml_last_sample_ms = None
ml_window_start_ms = None
ml_window_samples = []

cam_offline_state = {
    "online": False,
    "syncing": False,
    "buffered": 0,
    "free_psram_kb": 0,
    "recovered_session": 0,
    "last_msg": "Đang chờ kết nối ESP32-S3-CAM..."
}


# ==========================================
# HTML INTERFACE
# ==========================================

HTML = r"""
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
            padding: 12px 16px;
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
            font-size: 13px;
        }

        h2 {
            width: fit-content;
            margin: 0 auto 12px;
            padding: 5px 26px;
            text-align: center;
            font-family: var(--head);
            font-size: 17px;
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

        .layout {
            display: grid;
            grid-template-columns: 280px 1fr 370px;
            gap: 14px;
            height: calc(100vh - 68px);
            min-height: 540px;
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
            gap: 8px;
            padding: 9px 14px;
            border-bottom: 1px solid var(--line);
            font-family: var(--head);
            font-size: 13px;
            font-weight: 600;
            letter-spacing: 0.14em;
            text-transform: uppercase;
            color: var(--accent);
            text-shadow: 0 0 10px rgba(255, 200, 61, 0.45);
        }

        .panel-head > span:first-child {
            flex: 1;
        }

        .panel-head-tools {
            display: flex;
            align-items: center;
            gap: 8px;
            font-family: "Segoe UI", system-ui, sans-serif;
            font-size: 11px;
            font-weight: 400;
            letter-spacing: 0.04em;
            text-transform: none;
            color: var(--muted);
            text-shadow: none;
        }

        .mini-btn {
            padding: 3px 8px;
            border-radius: 6px;
            border: 1px solid var(--line-strong);
            background: rgba(255, 200, 61, 0.1);
            color: var(--accent);
            font-family: var(--mono);
            font-size: 11px;
            cursor: pointer;
        }

        .mini-btn:hover {
            background: rgba(255, 200, 61, 0.22);
        }

        .mini-btn.danger {
            border-color: rgba(255, 90, 77, 0.55);
            background: rgba(255, 90, 77, 0.1);
            color: #ff8a7d;
        }

        .mini-btn.danger:hover {
            background: rgba(255, 90, 77, 0.25);
        }

        .row {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 10px;
            padding: 7px 14px;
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
            gap: 7px;
            font-size: 12px;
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

        .dashboard {
            flex: 1;
            min-height: 0;
            overflow-y: auto;
        }

        .cmd {
            margin: 10px 12px;
            padding: 10px 0;
            text-align: center;
            font-family: var(--head);
            font-size: 28px;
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
            padding: 10px 14px 5px;
            font-family: var(--head);
            font-size: 12px;
            font-weight: 600;
            letter-spacing: 0.14em;
            text-transform: uppercase;
            color: var(--accent);
            border-top: 1px solid var(--line);
            margin-top: 4px;
        }

        .muted {
            padding: 4px 14px 12px;
            color: var(--muted);
            font-size: 12px;
        }

        .center {
            align-items: center;
            gap: 12px;
            overflow-y: auto;
        }

        .camera {
            position: relative;
            width: 100%;
            max-width: 680px;
            aspect-ratio: 4 / 3;
            max-height: 48vh;
            background: #000;
            border: 1.5px solid var(--line-strong);
            border-radius: 12px;
            box-shadow: var(--shadow);
            overflow: hidden;
            flex: none;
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
            top: 10px;
            left: 10px;
            z-index: 3;
            padding: 3px 10px;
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
            opacity: 0.85;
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

        .cam-bar button:hover,
        .cam-bar button.active {
            border-color: var(--accent);
            color: var(--accent);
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
            gap: 10px;
            width: 100%;
            max-width: 360px;
            flex: none;
        }

        .controls button {
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            gap: 4px;
            padding: 10px 4px;
            font-family: var(--head);
            font-size: 13px;
            font-weight: 600;
            letter-spacing: 0.14em;
            color: var(--accent);
            background: linear-gradient(165deg, #1d1f27, #0f1013);
            border: 1.5px solid var(--line-strong);
            border-radius: 10px;
            box-shadow: 0 6px 14px rgba(0, 0, 0, 0.55), inset 0 1px 0 rgba(255, 220, 140, 0.08);
            cursor: pointer;
            touch-action: none;
            user-select: none;
            -webkit-user-select: none;
            transition: background 0.15s, border-color 0.15s, box-shadow 0.15s, color 0.15s, transform 0.1s;
        }

        .controls button svg {
            width: 16px;
            height: 16px;
            fill: currentColor;
            filter: drop-shadow(0 0 5px rgba(255, 200, 61, 0.6));
        }

        .controls button:hover {
            border-color: var(--accent);
            box-shadow: 0 6px 16px rgba(0, 0, 0, 0.6), 0 0 16px rgba(245, 183, 43, 0.4);
        }

        .controls button:active,
        .controls button.active {
            background: linear-gradient(165deg, #ffd45a, #d9961a);
            border-color: #ffe08a;
            color: #1a1204;
            box-shadow: 0 0 22px rgba(255, 190, 50, 0.65);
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

        .controls button.stop:hover {
            border-color: var(--bad);
        }

        .controls button.stop:active,
        .controls button.stop.active {
            background: linear-gradient(165deg, #ff7a6b, #d63a2c);
            border-color: #ffb0a6;
            color: #fff;
        }

        /* Khung Camera ANR / PSRAM Store-and-Forward */
        .offline-panel {
            width: 100%;
            max-width: 680px;
            flex: none;
        }

        .offline-body {
            padding: 8px 12px 10px;
            display: flex;
            flex-direction: column;
            gap: 8px;
        }

        .offline-meta {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            font-size: 12px;
            color: var(--muted);
            font-family: var(--mono);
            flex-wrap: wrap;
        }

        .offline-thumbs {
            display: flex;
            gap: 6px;
            overflow-x: auto;
            padding-bottom: 2px;
        }

        .offline-thumbs img {
            width: 68px;
            height: 51px;
            object-fit: cover;
            border-radius: 6px;
            border: 1px solid var(--line-strong);
            cursor: pointer;
            flex: none;
            background: #000;
        }

        .offline-thumbs img:hover {
            border-color: var(--accent);
            box-shadow: var(--glow);
        }

        .offline-empty {
            font-size: 12px;
            color: var(--muted);
        }

        /* Modal xem kho ảnh mất sóng */
        .modal-bg {
            position: fixed;
            inset: 0;
            z-index: 50;
            background: rgba(0, 0, 0, 0.82);
            display: none;
            align-items: center;
            justify-content: center;
            padding: 20px;
        }

        .modal-bg.open {
            display: flex;
        }

        .modal-card {
            width: 100%;
            max-width: 920px;
            max-height: 86vh;
            display: flex;
            flex-direction: column;
        }

        .gallery-grid {
            padding: 14px;
            overflow-y: auto;
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
            gap: 10px;
        }

        .gallery-item {
            background: #0b0c0f;
            border: 1px solid var(--line);
            border-radius: 8px;
            overflow: hidden;
            text-decoration: none;
            color: var(--text);
        }

        .gallery-item:hover {
            border-color: var(--accent);
        }

        .gallery-item img {
            width: 100%;
            aspect-ratio: 4 / 3;
            object-fit: cover;
            display: block;
        }

        .gallery-cap {
            padding: 5px 7px;
            font-family: var(--mono);
            font-size: 10px;
            color: var(--muted);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }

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
            padding: 10px;
            display: flex;
            flex-direction: column;
            gap: 10px;
        }

        .sensor-live {
            flex: none;
            background: linear-gradient(165deg, #0d0e11, #08080a);
            border: 1px solid var(--line-strong);
            border-radius: 10px;
            padding: 8px 10px;
        }

        .sensor-grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 8px;
            margin-bottom: 6px;
        }

        .sensor-box {
            background: rgba(255, 200, 61, 0.04);
            border: 1px solid var(--line);
            border-radius: 8px;
            padding: 6px 8px;
        }

        .sensor-lbl {
            font-size: 10px;
            color: var(--muted);
            text-transform: uppercase;
            letter-spacing: 0.06em;
        }

        .sensor-val {
            font-family: var(--mono);
            font-size: 18px;
            font-weight: 700;
            color: var(--accent);
            margin-top: 2px;
        }

        .sensor-val.rear {
            color: #ff7a3d;
        }

        .mpu-strip {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 8px;
            padding: 5px 8px;
            margin-bottom: 6px;
            border-radius: 6px;
            background: rgba(108, 196, 240, 0.06);
            border: 1px solid var(--line);
            font-family: var(--mono);
            font-size: 11px;
            color: var(--text);
        }

        .sensor-foot {
            display: flex;
            align-items: center;
            gap: 8px;
            font-size: 11px;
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

        .record-eval {
            margin-top: 8px;
            padding: 8px 10px;
            border: 1px solid var(--line);
            border-radius: 8px;
            background: rgba(108, 196, 240, 0.05);
            font-size: 11px;
            line-height: 1.5;
        }

        .record-eval a {
            color: var(--accent);
            display: block;
            margin-top: 4px;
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
            padding: 7px 10px 0;
            font-size: 11px;
            color: var(--muted);
        }

        .chart-head > span:first-child {
            font-family: var(--head);
            font-size: 12px;
            letter-spacing: 0.06em;
            color: var(--text);
        }

        .chart-canvas {
            display: block;
            width: 100%;
            height: 98px;
        }

        .chart-canvas.tall {
            height: 124px;
        }

        .legend {
            display: flex;
            gap: 8px;
            font-family: var(--mono);
            font-size: 11px;
        }

        .legend b {
            font-weight: 400;
        }

        ::-webkit-scrollbar {
            width: 7px;
            height: 7px;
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

        @media (max-width: 1050px) {
            .layout {
                grid-template-columns: 1fr;
                height: auto;
            }
            .dashboard, .chart-panel, .charts {
                flex: none;
            }
        }
    </style>
</head>

<body>

    <h2>ESP32 CAR</h2>

    <div class="layout">

        <!-- ===== TRÁI: DASHBOARD ===== -->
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

        <!-- ===== GIỮA: CAMERA + ĐIỀU KHIỂN + PSRAM OFFLINE ===== -->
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

            <div class="panel offline-panel">
                <div class="panel-head">
                    <span>Camera mất sóng (PSRAM ANR)</span>
                    <div class="panel-head-tools">
                        <span class="sensor-pill" id="camOfflinePill">CHỜ CAM</span>
                        <button type="button" class="mini-btn" onclick="openOfflineGallery()">Kho ảnh</button>
                        <button type="button" class="mini-btn danger" onclick="clearCamPsram()" title="Xóa sạch bộ đệm PSRAM trên S3-CAM">Xóa RAM</button>
                    </div>
                </div>
                <div class="offline-body">
                    <div class="offline-meta">
                        <span id="camOfflineMeta">Đang chờ ESP32-S3-CAM (192.168.4.10)...</span>
                        <span id="camOfflineCount">Đã lưu: 0 ảnh</span>
                    </div>
                    <div class="offline-thumbs" id="camOfflineThumbs">
                        <span class="offline-empty">Chưa có ảnh mất sóng nào được đồng bộ về máy.</span>
                    </div>
                </div>
            </div>
        </div>

        <!-- ===== PHẢI: CẢM BIẾN & BIỂU ĐỒ ===== -->
        <div class="col right">
            <div class="panel chart-panel">
                <div class="panel-head">
                    <span>Cảm biến &amp; Biểu đồ</span>
                    <div class="panel-head-tools">
                        <span id="chartWindow">60s</span>
                        <button type="button" class="mini-btn" onclick="toggleRecord(this)">Ghi CSV</button>
                    </div>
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
                        <div class="mpu-strip" id="liveMpu">MPU6050: Đang chờ dữ liệu...</div>
                        <div class="sensor-foot">
                            <span class="sensor-pill" id="liveMlPill" data-level="warn">ML: ĐANG NẠP</span>
                            <span id="liveMlDetail">Đang khởi tạo mô hình MPU6050...</span>
                        </div>
                        <div class="sensor-foot">
                            <span class="sensor-pill" id="liveLevel">CHỜ DỮ LIỆU</span>
                            <span id="liveSensorMsg">Đang chờ ESP32-CAR...</span>
                        </div>
                        <div class="record-eval" id="recordEvalResult" hidden></div>
                    </div>
                </div>
            </div>
        </div>

    </div>

    <!-- Modal Kho ảnh mất sóng -->
    <div class="modal-bg" id="offlineModal" onclick="if(event.target===this) closeOfflineGallery()">
        <div class="panel modal-card">
            <div class="panel-head">
                <span>Ảnh đã khôi phục từ PSRAM (offline_captures)</span>
                <div class="panel-head-tools">
                    <button type="button" class="mini-btn" onclick="loadOfflineGallery()">Tải lại</button>
                    <button type="button" class="mini-btn danger" onclick="closeOfflineGallery()">Đóng</button>
                </div>
            </div>
            <div class="gallery-grid" id="offlineGallery"></div>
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
    const liveMpu = document.getElementById("liveMpu");
    const liveLevel = document.getElementById("liveLevel");
    const liveSensorMsg = document.getElementById("liveSensorMsg");
    const liveMlPill = document.getElementById("liveMlPill");
    const liveMlDetail = document.getElementById("liveMlDetail");
    const recordEvalResult = document.getElementById("recordEvalResult");

    const camOfflinePill = document.getElementById("camOfflinePill");
    const camOfflineMeta = document.getElementById("camOfflineMeta");
    const camOfflineCount = document.getElementById("camOfflineCount");
    const camOfflineThumbs = document.getElementById("camOfflineThumbs");
    const offlineModal = document.getElementById("offlineModal");
    const offlineGallery = document.getElementById("offlineGallery");

    const cam = document.getElementById("cam");
    const camCanvas = document.getElementById("camCanvas");
    const camCtx = camCanvas.getContext("2d", { alpha: false });
    const camOverlay = document.getElementById("camOverlay");
    const camTag = document.getElementById("camTag");
    const btnCamMode = document.getElementById("btnCamMode");

    let ws = null;
    let activePointerId = null;
    let commandCount = 0;
    let pyControllerConnected = false;
    const telemetry = {};
    const sampleBuffer = [];
    const MAX_SAMPLE_BUFFER = 600;

    const RESERVED_KEYS = [
        "status", "controller", "active_cmd", "source",
        "sensor_level", "sensor_status", "mpu_ok", "cam_offline", "ml"
    ];

    function setBadge(element, text) {
        element.textContent = text;
        let state = "idle";
        if (text.startsWith("Đã kết nối")) state = "ok";
        else if (
            text.startsWith("Mất") ||
            text.startsWith("Lỗi") ||
            text.startsWith("Thiếu") ||
            text.startsWith("Đã ngắt")
        ) state = "bad";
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

    let recording = false;
    async function toggleRecord(btn) {
        let url = "/api/record";
        if (!recording) {
            const name = prompt("Tên file (vd: fault_stuck)", "fault_stuck");
            if (!name) return;
            url += "?name=" + encodeURIComponent(name);
            recordEvalResult.hidden = true;
        } else {
            btn.disabled = true;
            btn.textContent = "Đang đánh giá...";
        }
        try {
            const response = await fetch(url, { method: "POST" });
            const d = await response.json();
            if (!response.ok) throw new Error(d.error || "Không thể hoàn tất ghi CSV");
            recording = d.recording;
            btn.textContent = recording ? "Dừng ghi" : "Ghi CSV";
            if (!recording) renderRecordEvaluation(d);
        } catch (error) {
            recordEvalResult.hidden = false;
            recordEvalResult.textContent = "Lỗi: " + error.message;
            btn.textContent = recording ? "Dừng ghi" : "Ghi CSV";
        } finally {
            btn.disabled = false;
        }
    }

    function renderRecordEvaluation(result) {
        recordEvalResult.hidden = false;
        recordEvalResult.replaceChildren();

        const heading = document.createElement("strong");
        heading.textContent = result.evaluation_error
            ? "Đã lưu CSV nhưng đánh giá thất bại"
            : "Kết quả đánh giá model";
        recordEvalResult.appendChild(heading);

        const summary = document.createElement("div");
        if (result.evaluation_error) {
            summary.textContent = result.evaluation_error;
        } else {
            const report = result.evaluation;
            const top = report.top_anomaly;
            summary.textContent =
                "CSV: " + result.rows + " mẫu | Cửa sổ đã chấm: " + report.windows +
                " | Bất thường: " + report.anomalies +
                " | Bình thường: " + report.normal +
                " | Ngưỡng: " + Number(report.threshold).toFixed(4) +
                (top ? " | Cao nhất: " + Number(top.anomaly_score).toFixed(4) +
                    " (" + top.cmd + ", t=" + top.t_start_ms + " ms)" : "");
        }
        recordEvalResult.appendChild(summary);

        if (result.evaluation_url) {
            const link = document.createElement("a");
            link.href = result.evaluation_url;
            link.textContent = "Tải CSV dự đoán theo từng cửa sổ";
            link.download = "";
            recordEvalResult.appendChild(link);
        }
    }

    // ==========================================
    // CAMERA OFFLINE (PSRAM STORE-AND-FORWARD)
    // ==========================================
    function renderOfflineState(st) {
        if (!st) return;
        if (st.syncing) {
            camOfflinePill.textContent = "ĐANG TẢI VỀ";
            camOfflinePill.dataset.level = "warn";
        } else if (st.online) {
            camOfflinePill.textContent = "SẴN SÀNG";
            camOfflinePill.dataset.level = "ok";
        } else {
            camOfflinePill.textContent = "MẤT SÓNG CAM";
            camOfflinePill.dataset.level = "bad";
        }

        const psramStr = st.free_psram_kb ? (" | Free PSRAM: " + st.free_psram_kb + " KB") : "";
        camOfflineMeta.textContent = (st.last_msg || "") + psramStr;
        camOfflineCount.textContent = "Đệm: " + (st.buffered || 0) + " | Đã lưu: " + (st.total_saved || 0);

        if (Array.isArray(st.recent)) {
            renderOfflineThumbs(st.recent);
        }
    }

    function renderOfflineThumbs(list) {
        if (!list || list.length === 0) {
            camOfflineThumbs.innerHTML = '<span class="offline-empty">Chưa có ảnh mất sóng nào được đồng bộ về máy.</span>';
            return;
        }
        camOfflineThumbs.innerHTML = "";
        list.slice(0, 10).forEach((item) => {
            const img = document.createElement("img");
            img.src = item.url;
            img.title = item.name;
            img.onclick = () => window.open(item.url, "_blank");
            camOfflineThumbs.appendChild(img);
        });
    }

    async function loadOfflineGallery() {
        try {
            const res = await fetch("/api/offline/recent");
            const data = await res.json();
            const items = data.items || [];
            renderOfflineThumbs(items);
            camOfflineCount.textContent = "Đệm: " + (data.buffered || 0) + " | Đã lưu: " + (data.total_saved || items.length);

            if (items.length === 0) {
                offlineGallery.innerHTML = '<div class="muted">Thư mục offline_captures chưa có ảnh nào.</div>';
                return;
            }
            offlineGallery.innerHTML = "";
            items.forEach((item) => {
                const a = document.createElement("a");
                a.className = "gallery-item";
                a.href = item.url;
                a.target = "_blank";
                a.innerHTML = '<img src="' + item.url + '" loading="lazy"><div class="gallery-cap">' + item.day + " / " + item.name + "</div>";
                offlineGallery.appendChild(a);
            });
        } catch (e) {
            offlineGallery.innerHTML = '<div class="muted">Không tải được danh sách ảnh.</div>';
        }
    }

    function openOfflineGallery() {
        offlineModal.classList.add("open");
        loadOfflineGallery();
    }

    function closeOfflineGallery() {
        offlineModal.classList.remove("open");
    }

    async function clearCamPsram() {
        if (!confirm("Xóa sạch toàn bộ ảnh đang lưu tạm trong PSRAM của ESP32-S3-CAM?")) return;
        try {
            await fetch("/api/offline/clear", { method: "POST" });
        } catch (_) {}
    }

    // ==========================================
    // BIỂU ĐỒ CANVAS
    // ==========================================
    const WINDOW_MS = 60 * 1000;
    const PALETTE = ["#ffc83d", "#ff7a3d", "#f3e9d2", "#8fe06a", "#ff5a4d", "#6cc4f0"];
    const PAD = { l: 46, r: 10, t: 8, b: 18 };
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
        return { ctx, w, h };
    }

    function drawTimeAxis(ctx, w, h) {
        const plotW = w - PAD.l - PAD.r;
        const marks = [{ f: 0, label: "-60s" }, { f: 0.5, label: "-30s" }, { f: 1, label: "0s" }];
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
            ctx.fillText(m.label, x, h - 5);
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

        const chart = { def, canvas, series: [] };
        def.series.forEach((s, i) => {
            const color = PALETTE[i % PALETTE.length];
            const label = document.createElement("b");
            label.style.color = color;
            label.textContent = s.label + " -";
            legend.appendChild(label);

            const item = { key: s.key, label: s.label, color, points: [], currentValue: null, labelEl: label };
            chart.series.push(item);
            keyIndex[s.key] = { chart, series: item };
        });
        return chart;
    }

    CHART_DEFS.forEach((def) => { seriesCharts[def.id] = buildChart(def); });

    function drawSeriesChart(chart) {
        const { ctx, w, h } = prepareCanvas(chart.canvas);
        const now = Date.now();
        const t0 = now - WINDOW_MS;
        const plotH = h - PAD.t - PAD.b;
        const def = chart.def;

        if (def.id === "dist") {
            const plotW = w - PAD.l - PAD.r;
            const ticks = [0, DISTANCE_ALERT_CM, DISTANCE_CHART_MAX_CM / 2, DISTANCE_CHART_MAX_CM];
            const distanceToY = (d) => PAD.t + plotH * d / DISTANCE_CHART_MAX_CM;

            ctx.textAlign = "right";
            ctx.textBaseline = "middle";
            ticks.forEach((d) => {
                const y = Math.round(distanceToY(d)) + 0.5;
                ctx.strokeStyle = d === DISTANCE_ALERT_CM ? "rgba(255, 90, 77, 0.35)" : "rgba(245, 183, 43, 0.12)";
                ctx.beginPath();
                ctx.moveTo(PAD.l, y);
                ctx.lineTo(w - PAD.r, y);
                ctx.stroke();
                ctx.fillStyle = d === DISTANCE_ALERT_CM ? "#ff8a7d" : "#a8987a";
                ctx.fillText(d + " cm", PAD.l - 6, y);
            });

            ctx.save();
            ctx.beginPath();
            ctx.rect(PAD.l, PAD.t, plotW, plotH);
            ctx.clip();

            chart.series.forEach((s, index) => {
                const distance = s.currentValue;
                if (typeof distance !== "number" || distance <= 0 || distance >= DISTANCE_CHART_MAX_CM) return;
                const slotWidth = plotW / chart.series.length;
                const barWidth = Math.min(54, slotWidth * 0.52);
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
                ctx.fillText(s.label, PAD.l + slotWidth * (index + 0.5), h - 5);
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

        drawTimeAxis(ctx, w, h);
        if (!isFinite(dMin)) return;

        let lo = dMin;
        let hi = dMax;
        if (lo === hi) { lo -= 1; hi += 1; }
        else { const pad = (hi - lo) * 0.1; lo -= pad; hi += pad; }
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
            ctx.fillText(formatNumber(Number(v.toFixed(2))), PAD.l - 6, y);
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
            ctx.shadowBlur = 6;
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
                ctx.globalAlpha = 0.28;
                ctx.fillStyle = grad;
                ctx.fill();
                ctx.globalAlpha = 1;
            }
        });
        ctx.restore();
    }

    function updateSensorLiveCard(data) {
        if ("front" in data) {
            const f = data.front;
            liveFront.textContent = (typeof f === "number" && f > 0) ? f.toFixed(1) + " cm" : "-- cm";
        }
        if ("back" in data) {
            const b = data.back;
            liveBack.textContent = (typeof b === "number" && b > 0) ? b.toFixed(1) + " cm" : "-- cm";
        }
        if ("mpu_ok" in data) {
            if (data.mpu_ok && typeof data.pitch === "number" && typeof data.roll === "number") {
                const tStr = typeof data.temp === "number" ? data.temp.toFixed(1) + "°C" : "--";
                liveMpu.textContent = "MPU6050: Pitch " + data.pitch.toFixed(1) + "° | Roll " + data.roll.toFixed(1) + "° | " + tStr;
                liveMpu.style.color = "#8fe06a";
            } else {
                liveMpu.textContent = "MPU6050: Chưa nhận cảm biến";
                liveMpu.style.color = "#a8987a";
            }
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
        if (data.ml) {
            liveMlPill.textContent = data.ml.text || "ML: CHƯA CÓ TRẠNG THÁI";
            liveMlPill.dataset.level = data.ml.level || "warn";
            liveMlDetail.textContent = data.ml.detail || "";
        }
    }

    function pushTelemetrySamples(data) {
        if ("front" in data || "mpu_ok" in data) {
            sampleBuffer.push({
                ts_ms: Date.now(),
                front: data.front, back: data.back,
                ax: data.ax, ay: data.ay, az: data.az,
                gx: data.gx, gy: data.gy, gz: data.gz,
                pitch: data.pitch, roll: data.roll, temp: data.temp
            });
            if (sampleBuffer.length > MAX_SAMPLE_BUFFER) sampleBuffer.shift();
        }

        const now = Date.now();
        Object.keys(data).forEach((key) => {
            if (RESERVED_KEYS.includes(key) || !keyIndex[key]) return;
            const raw = data[key];
            const entry = keyIndex[key];

            if (key === "front" || key === "back") {
                if (raw === null || raw === undefined || !isFinite(Number(raw)) || Number(raw) <= 0) {
                    entry.series.currentValue = null;
                    entry.series.labelEl.style.color = entry.series.color;
                    entry.series.labelEl.textContent = entry.series.label + " --";
                    return;
                }
                const num = Number(raw);
                entry.series.currentValue = num;
                entry.series.labelEl.style.color = num < DISTANCE_ALERT_CM ? DISTANCE_ALERT_COLOR : entry.series.color;
                entry.series.labelEl.textContent = entry.series.label + " " + num.toFixed(1);
                return;
            }

            const num = Number(raw);
            if (raw === null || raw === "" || !isFinite(num)) return;
            entry.series.points.push({ t: now, v: num });
            entry.series.labelEl.textContent = entry.series.label + " " + formatNumber(num);
        });
    }

    function redrawCharts() {
        Object.keys(seriesCharts).forEach((id) => drawSeriesChart(seriesCharts[id]));
    }

    setInterval(redrawCharts, 300);
    window.addEventListener("resize", redrawCharts);

    // ==========================================
    // CAMERA LIVE STREAM (WS & MJPEG)
    // ==========================================
    let camMode = CAMERA_URL.startsWith("ws") ? "ws" : "mjpeg";
    let camWs = null;
    let camReconnectTimer = null;
    let camRendering = false;
    let camFrames = 0;
    let camLastFrameAt = 0;

    function setCameraTag(live, extra) {
        camTag.dataset.state = live ? "live" : "off";
        camTag.textContent = live ? (extra ? "LIVE · " + extra : "LIVE") : "OFFLINE";
    }

    function stopCamera() {
        if (camReconnectTimer) { clearTimeout(camReconnectTimer); camReconnectTimer = null; }
        if (camWs) {
            try { camWs.onclose = null; camWs.onerror = null; camWs.close(); } catch (_) {}
            camWs = null;
        }
        cam.onload = null;
        cam.onerror = null;
        cam.removeAttribute("src");
        camRendering = false;
        camFrames = 0;
    }

    function reqNextCamFrame() {
        if (camWs && camWs.readyState === WebSocket.OPEN) camWs.send("f");
    }

    function sendCamCmd(cmd) {
        if (cmd === "qvga" || cmd === "vga") {
            document.getElementById("btnResQvga").classList.toggle("active", cmd === "qvga");
            document.getElementById("btnResVga").classList.toggle("active", cmd === "vga");
        }
        if (camMode === "ws" && camWs && camWs.readyState === WebSocket.OPEN) {
            camWs.send(cmd);
        } else {
            try {
                const u = new URL(CAMERA_MJPEG_URL);
                fetch("http://" + u.hostname + "/cmd?act=" + encodeURIComponent(cmd), { mode: "no-cors" }).catch(() => {});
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
                camWs.send("sync:" + Math.floor(Date.now() / 1000));
                camWs.send("t");
                reqNextCamFrame();
            };

            camWs.onclose = () => {
                setCameraTag(false);
                camOverlay.style.display = "flex";
                camOverlay.textContent = "Mất sóng camera (đang tự chụp vào PSRAM)...";
                camReconnectTimer = setTimeout(startCamera, 2000);
            };

            camWs.onerror = () => { try { camWs.close(); } catch (_) {} };

            camWs.onmessage = (ev) => {
                if (typeof ev.data === "string") {
                    try {
                        const d = JSON.parse(ev.data);
                        if (d.err) setTimeout(reqNextCamFrame, 400);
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
                        camCanvas.width = img.width;
                        camCanvas.height = img.height;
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
            camCanvas.style.display = "none";
            cam.style.display = "block";
            camOverlay.style.display = "flex";
            camOverlay.textContent = "Đang kết nối camera MJPEG...";
            setCameraTag(false);

            cam.onload = () => { camOverlay.style.display = "none"; setCameraTag(true, "MJPEG"); };
            cam.onerror = () => {
                camOverlay.style.display = "flex";
                camOverlay.textContent = "Không có hình MJPEG - đang thử lại...";
                setCameraTag(false);
                camReconnectTimer = setTimeout(startCamera, 3000);
            };
            cam.src = CAMERA_MJPEG_URL + "?t=" + Date.now();
        }
    }

    setInterval(() => {
        if (camMode !== "ws") return;
        const fps = camFrames;
        camFrames = 0;
        if (camWs && camWs.readyState === WebSocket.OPEN) {
            const idle = Date.now() - camLastFrameAt;
            if (fps > 0) setCameraTag(true, fps + " FPS");
            if (idle > 6000) { try { camWs.close(); } catch (_) {} }
            else if (idle > 2000) reqNextCamFrame();
        }
    }, 1000);

    // ==========================================
    // DASHBOARD & TELEMETRY
    // ==========================================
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
        sensor_status: "Trạng thái",
        mpu_ok: "MPU6050",
        ax: "Gia tốc X", ay: "Gia tốc Y", az: "Gia tốc Z",
        gx: "Con quay X", gy: "Con quay Y", gz: "Con quay Z",
        pitch: "Góc Pitch", roll: "Góc Roll", temp: "Nhiệt độ MPU"
    };

    function renderTelemetry() {
        const keys = Object.keys(FIELD_LABELS).filter((k) => k in telemetry);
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
            if (key === "front" || key === "back") value.textContent = (typeof raw === "number" && raw > 0) ? raw.toFixed(1) + " cm" : "--";
            else if (key === "rssi") value.textContent = (typeof raw === "number") ? raw + " dBm" : "--";
            else if (key === "mpu_ok") value.textContent = raw ? "Đã kết nối" : "Chưa nhận";
            else if (key === "ax" || key === "ay" || key === "az") value.textContent = (typeof raw === "number") ? raw.toFixed(3) + " g" : "--";
            else if (key === "gx" || key === "gy" || key === "gz") value.textContent = (typeof raw === "number") ? raw.toFixed(2) + " °/s" : "--";
            else if (key === "pitch" || key === "roll") value.textContent = (typeof raw === "number") ? raw.toFixed(1) + " °" : "--";
            else if (key === "temp") value.textContent = (typeof raw === "number") ? raw.toFixed(1) + " °C" : "--";
            else value.textContent = (raw === null || raw === undefined || raw === "") ? "--" : String(raw);
            row.appendChild(name);
            row.appendChild(value);
            telemetryElement.appendChild(row);
        });
    }

    function connectUI() {
        ws = new WebSocket("ws://" + location.host + "/ws/ui");

        ws.onopen = () => {
            setBadge(uiStatus, "Đã kết nối");
            sendCommand("dung");
        };

        ws.onmessage = (event) => {
            try {
                const data = JSON.parse(event.data);

                if (data.status) {
                    if (data.status.includes("ESP32 da ket noi")) setBadge(dashEsp, "Đã kết nối");
                    if (data.status.includes("ESP32 mat ket noi")) setBadge(dashEsp, "Mất kết nối");
                }

                if (data.controller) {
                    pyControllerConnected = data.controller.startsWith("Đã kết nối");
                    setBadge(dashController, data.controller);
                }

                if (data.active_cmd) {
                    updateCommandDashboard(data.active_cmd, data.source);
                }

                if (data.cam_offline) {
                    renderOfflineState(data.cam_offline);
                }

                updateSensorLiveCard(data);

                Object.keys(data).forEach((key) => {
                    if (!["status", "controller", "active_cmd", "source", "cam_offline", "ml"].includes(key)) {
                        telemetry[key] = data[key];
                    }
                });
                renderTelemetry();
                pushTelemetrySamples(data);
            } catch (err) {
                addLog("Lỗi JSON: " + err);
            }
        };

        ws.onclose = () => {
            setBadge(uiStatus, "Mất kết nối");
            activePointerId = null;
            setTimeout(connectUI, 2000);
        };
    }

    function sendCommand(command) {
        if (!ws || ws.readyState !== WebSocket.OPEN) return;
        ws.send(JSON.stringify({ cmd: command }));
    }

    function stopActiveControl(pointerId) {
        if (activePointerId === null || activePointerId !== pointerId) return;
        activePointerId = null;
        sendCommand("dung");
    }

    document.querySelectorAll(".controls button[data-command]").forEach((button) => {
        button.addEventListener("pointerdown", (event) => {
            if (event.pointerType === "mouse" && event.button !== 0) return;
            event.preventDefault();
            if (activePointerId !== null) return;
            activePointerId = event.pointerId;
            button.setPointerCapture(event.pointerId);
            sendCommand(button.dataset.command);
        });
        button.addEventListener("pointerup", (e) => stopActiveControl(e.pointerId));
        button.addEventListener("pointercancel", (e) => stopActiveControl(e.pointerId));
        button.addEventListener("lostpointercapture", (e) => stopActiveControl(e.pointerId));
    });

    // Dự phòng Web Gamepad API (tự kích hoạt nếu pygame chưa nối được tay cầm)
    let webPadLastCmd = "dung";
    let webPadLastSent = 0;

    setInterval(() => {
        if (pyControllerConnected) return;
        const pads = navigator.getGamepads ? navigator.getGamepads() : [];
        let pad = null;
        for (let i = 0; i < pads.length; i++) {
            if (pads[i] && pads[i].connected) { pad = pads[i]; break; }
        }
        if (!pad) return;

        setBadge(dashController, "Đã kết nối (Web)");
        const btn = (idx) => !!(pad.buttons[idx] && pad.buttons[idx].pressed);
        let cmd = "dung";
        let estop = false;

        if (btn(0) || btn(1)) { cmd = "dung"; estop = true; }
        else if (btn(12)) cmd = "len";
        else if (btn(13)) cmd = "xuong";
        else if (btn(14)) cmd = "trai";
        else if (btn(15)) cmd = "phai";
        else {
            const ax = pad.axes[0] || 0;
            const ay = pad.axes[1] || 0;
            const th = webPadLastCmd !== "dung" ? 0.22 : 0.35;
            if (Math.max(Math.abs(ax), Math.abs(ay)) >= th) {
                cmd = Math.abs(ay) >= Math.abs(ax) ? (ay < 0 ? "len" : "xuong") : (ax < 0 ? "trai" : "phai");
            }
        }

        const now = performance.now();
        if (estop && (webPadLastCmd !== "dung" || now - webPadLastSent >= 300)) {
            webPadLastCmd = "dung";
            webPadLastSent = now;
            sendCommand("dung");
        } else if (cmd !== webPadLastCmd && (cmd === "dung" || now - webPadLastSent >= 100)) {
            webPadLastCmd = cmd;
            webPadLastSent = now;
            sendCommand(cmd);
        }
    }, 33);

    window.addEventListener("blur", () => { if (activePointerId !== null) stopActiveControl(activePointerId); });
    document.addEventListener("visibilitychange", () => { if (document.hidden && activePointerId !== null) stopActiveControl(activePointerId); });

    highlightKey("dung");
    redrawCharts();
    loadOfflineGallery();
    startCamera();
    connectUI();
</script>
</body>
</html>
"""


# ==========================================
# LOGGING & OFFLINE FILE SCANNER
# ==========================================

def log(*args):
    print(time.strftime("[%H:%M:%S]"), *args, flush=True)


def list_saved_offline_images(limit=30):
    items = []
    if not os.path.isdir(OFFLINE_SAVE_DIR):
        return items, 0

    total = 0
    for day in sorted(os.listdir(OFFLINE_SAVE_DIR), reverse=True):
        day_path = os.path.join(OFFLINE_SAVE_DIR, day)
        if not os.path.isdir(day_path):
            continue
        files = [f for f in os.listdir(day_path) if f.lower().endswith(".jpg")]
        total += len(files)
        for fname in sorted(files, reverse=True):
            if len(items) < limit:
                items.append({
                    "day": day,
                    "name": fname,
                    "url": f"/offline/{day}/{fname}"
                })
    return items, total


async def broadcast(data):
    disconnected = []
    for ws in list(uis):
        try:
            await ws.send_json(data)
        except Exception:
            disconnected.append(ws)
    for ws in disconnected:
        uis.discard(ws)


async def broadcast_offline_state():
    recent, total_saved = list_saved_offline_images(limit=12)
    payload = dict(cam_offline_state)
    payload["total_saved"] = total_saved
    payload["recent"] = recent
    await broadcast({"cam_offline": payload})


async def set_controller_status(status):
    global controller_status
    if controller_status == status:
        return
    controller_status = status
    log("CONTROLLER:", status)
    await broadcast({"controller": status})


async def handle_sensor_payload(data, source="WS"):
    global latest_sensor, last_sensor_rx, last_logged_level

    front = data.get("front")
    rear = data.get("rear") if "rear" in data else data.get("back")
    lv = data.get("level") or data.get("alert")
    st = data.get("status") or data.get("msg") or ""

    # Tu suy luan muc canh bao neu ESP32 chua gui truong level
    if not lv:
        f_num = front if isinstance(front, (int, float)) else 999
        r_num = rear if isinstance(rear, (int, float)) else 999
        if f_num < 10 or r_num < 10:
            lv = "NGUY HIEM"
            st = st or "Vật cản quá sát (< 10 cm)"
        elif f_num < 12 or r_num < 12:
            lv = "CANH BAO"
            st = st or "Vào vùng cảnh báo (< 12 cm)"
        else:
            lv = "AN TOAN"
            st = st or "Đường thoáng - sẵn sàng"

    payload = {
        "front": front,
        "back": rear,
        "sensor_level": lv,
        "sensor_status": st
    }

    mpu = data.get("mpu")
    if isinstance(mpu, dict):
        mpu_ok = bool(mpu.get("ok") or mpu.get("mpu"))
        payload["mpu_ok"] = mpu_ok
        if mpu_ok:
            for k in ("ax", "ay", "az", "gx", "gy", "gz", "pitch", "roll", "temp"):
                if k in mpu and mpu[k] is not None:
                    payload[k] = mpu[k]
    elif "mpu_ok" in data:
        mpu_ok = bool(data.get("mpu_ok"))
        payload["mpu_ok"] = mpu_ok
        if mpu_ok:
            for k in ("ax", "ay", "az", "gx", "gy", "gz", "pitch", "roll", "temp"):
                if k in data and data[k] is not None:
                    payload[k] = data[k]

    first_packet = (latest_sensor is None)
    latest_sensor = payload
    last_sensor_rx = time.monotonic()

    if first_packet or lv != last_logged_level:
        last_logged_level = lv
        log(f"SENSOR ({source}) -> Truoc: {front} | Sau: {rear} | MPU: {payload.get('mpu_ok')} | Muc: {lv}")

    await broadcast(payload)


# ==========================================
# CAMERA OFFLINE SYNC LOOP (PSRAM -> PC)
# ==========================================

async def camera_offline_sync_loop():
    os.makedirs(OFFLINE_SAVE_DIR, exist_ok=True)
    timeout = aiohttp.ClientTimeout(total=3.0)
    last_time_sync = 0.0

    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            await asyncio.sleep(2.0)
            now = time.monotonic()

            try:
                # 1. Dong bo dong ho thuc moi 30s de anh offline co dung gio-phut-giay
                if now - last_time_sync >= 30.0:
                    epoch_now = int(time.time())
                    async with session.get(f"{CAMERA_HTTP_BASE}/cmd?act=sync:{epoch_now}") as r:
                        if r.status == 200:
                            last_time_sync = now

                # 2. Hoi danh sach anh dang dem trong PSRAM cua S3-CAM
                async with session.get(f"{CAMERA_HTTP_BASE}/offline/list") as resp:
                    if resp.status != 200:
                        continue
                    info = await resp.json(content_type=None)

                items = info.get("items", [])
                free_kb = info.get("free_psram_kb", 0)
                was_offline = not cam_offline_state["online"]

                cam_offline_state["online"] = True
                cam_offline_state["buffered"] = len(items)
                cam_offline_state["free_psram_kb"] = free_kb

                if not items:
                    cam_offline_state["syncing"] = False
                    cam_offline_state["last_msg"] = "S3-CAM online · Bộ đệm trống"
                    if was_offline:
                        await broadcast_offline_state()
                    continue

                cam_offline_state["syncing"] = True
                cam_offline_state["last_msg"] = f"Đang tải bù {len(items)} ảnh mất sóng..."
                log(f"CAMERA ANR: Phat hien {len(items)} anh mat song trong PSRAM, dang dong bo...")
                await broadcast_offline_state()

                downloaded = 0
                for item in items:
                    fid = item.get("id")
                    ts = item.get("ts", 0)
                    if fid is None:
                        continue

                    async with session.get(f"{CAMERA_HTTP_BASE}/offline/img?id={fid}") as img_resp:
                        if img_resp.status != 200:
                            continue
                        jpg_bytes = await img_resp.read()

                    if jpg_bytes:
                        dt_str = (
                            time.strftime("%Y%m%d_%H%M%S", time.localtime(ts))
                            if ts and ts > 1700000000
                            else f"uptime_{item.get('uptime_ms', 0)}"
                        )
                        day_str = time.strftime("%Y-%m-%d", time.localtime(ts)) if (ts and ts > 1700000000) else time.strftime("%Y-%m-%d")
                        day_folder = os.path.join(OFFLINE_SAVE_DIR, day_str)
                        os.makedirs(day_folder, exist_ok=True)
                        file_path = os.path.join(day_folder, f"cam_{dt_str}_id{fid}.jpg")

                        with open(file_path, "wb") as f:
                            f.write(jpg_bytes)

                        await session.get(f"{CAMERA_HTTP_BASE}/offline/ack?id={fid}")
                        downloaded += 1
                        cam_offline_state["recovered_session"] += 1
                        cam_offline_state["buffered"] = max(0, len(items) - downloaded)

                    await asyncio.sleep(0.05)

                cam_offline_state["syncing"] = False
                cam_offline_state["last_msg"] = f"Vừa khôi phục {downloaded} ảnh mất sóng"
                log(f"CAMERA ANR: Da luu {downloaded} anh vao {OFFLINE_SAVE_DIR}")
                await broadcast_offline_state()

            except Exception:
                if cam_offline_state["online"] or cam_offline_state["last_msg"].startswith("Đang chờ"):
                    cam_offline_state["online"] = False
                    cam_offline_state["syncing"] = False
                    cam_offline_state["last_msg"] = "Mất sóng S3-CAM · Mạch đang tự chụp lưu PSRAM"
                    await broadcast_offline_state()


# ==========================================
# SEND TO ESP32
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
        await broadcast({"active_cmd": command, "source": source})

    return True


async def keepalive_loop():
    while True:
        await asyncio.sleep(0.1)
        if active_cmd != "dung" and time.monotonic() - last_send >= KEEPALIVE_S:
            await send_motor_command(active_cmd, quiet=True)


async def sensor_poll_loop():
    while True:
        await asyncio.sleep(SENSOR_POLL_S)
        if esp is not None and not esp.closed:
            await send_to_esp('{"cmd":"sensor"}')


async def http_sensor_fallback_loop():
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
            m_rssi = re.search(r"Rssi\s*:\s*(-?\d+)", text, re.IGNORECASE)
            if m_rssi:
                val = int(m_rssi.group(1))
                if -100 <= val <= -10:
                    rssi = val

            if rssi is None:
                m_sig = re.search(r"(?:Signal|Tín hiệu)\s*:\s*(\d+)\s*%", text, re.IGNORECASE)
                if m_sig:
                    rssi = round((int(m_sig.group(1)) / 2.0) - 100.0, 1)

            if rssi is not None:
                warned = False
                latest_rssi = rssi
                await broadcast({"rssi": rssi})
        except Exception as e:
            if not warned:
                warned = True
                log("WIFI RSSI ERROR:", repr(e))


# ==========================================
# CONTROLLER (XBOX / PS / USB)
# ==========================================

def get_controller_command(joystick, current):
    n_btn = joystick.get_numbuttons()
    if (n_btn > 0 and joystick.get_button(0)) or (n_btn > 1 and joystick.get_button(1)):
        return "dung", True

    if joystick.get_numhats() > 0:
        hat_x, hat_y = joystick.get_hat(0)
        if hat_y > 0: return "len", False
        if hat_y < 0: return "xuong", False
        if hat_x < 0: return "trai", False
        if hat_x > 0: return "phai", False

    x_axis = joystick.get_axis(0) if joystick.get_numaxes() > 0 else 0.0
    y_axis = joystick.get_axis(1) if joystick.get_numaxes() > 1 else 0.0

    threshold = OFF_THRESHOLD if current != "dung" else ON_THRESHOLD
    if max(abs(x_axis), abs(y_axis)) < threshold:
        return "dung", False

    if abs(y_axis) >= abs(x_axis):
        return ("len" if y_axis < 0 else "xuong"), False
    return ("trai" if x_axis < 0 else "phai"), False


async def controller_loop():
    global controller_last_command
    os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"

    try:
        import pygame
    except ImportError:
        await set_controller_status("Chưa có pygame (dùng Web Pad)")
        return

    try:
        pygame.init()
        pygame.joystick.init()
    except pygame.error:
        await set_controller_status("Lỗi pygame (dùng Web Pad)")
        pygame.quit()
        return

    joystick = None
    ctl_last_sent = 0.0

    try:
        while True:
            command = "dung"
            emergency_stop = False

            try:
                pygame.event.pump()
                if pygame.joystick.get_count() == 0:
                    if joystick is not None:
                        joystick = None
                        await set_controller_status("Đã ngắt kết nối")
                        if controller_last_command not in (None, "dung"):
                            await send_motor_command("dung", "CONTROLLER")
                            controller_last_command = "dung"
                else:
                    if joystick is None:
                        joystick = pygame.joystick.Joystick(0)
                        joystick.init()
                        controller_last_command = "dung"
                        await set_controller_status("Đã kết nối: " + joystick.get_name())
                        log("CONTROLLER READY:", joystick.get_name())

                    command, emergency_stop = get_controller_command(joystick, controller_last_command or "dung")
            except pygame.error:
                joystick = None
                await set_controller_status("Lỗi đọc controller")

            now = time.monotonic()
            if joystick is not None:
                if emergency_stop and (active_cmd != "dung" or now - ctl_last_sent >= 0.3):
                    if await send_motor_command("dung", "CONTROLLER (STOP)"):
                        controller_last_command = "dung"
                        ctl_last_sent = now
                elif command != controller_last_command and (command == "dung" or now - ctl_last_sent >= MIN_INTERVAL):
                    if await send_motor_command(command, "CONTROLLER"):
                        controller_last_command = command
                        ctl_last_sent = now

            await asyncio.sleep(1 / 30)
    finally:
        pygame.quit()


# ==========================================
# HTTP ROUTES & BROWSER WEBSOCKET
# ==========================================

async def index(request):
    html = (
        HTML.replace("__CAMERA_URL__", CAMERA_URL)
            .replace("__CAMERA_MJPEG_URL__", CAMERA_MJPEG_URL)
    )
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})


async def api_record(request):
    global record_rows, record_name
    if record_rows is None:
        record_name = re.sub(r"\W", "_", request.query.get("name", "data"))
        record_rows = []
        return web.json_response({"recording": True})

    rows, record_rows = record_rows, None
    os.makedirs(RECORD_LOG_DIR, exist_ok=True)
    path = os.path.join(RECORD_LOG_DIR, f"{record_name}_{time.strftime('%H%M%S')}.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    response = {
        "recording": False,
        "saved": True,
        "rows": len(rows),
        "path": path,
    }
    try:
        evaluation = await asyncio.to_thread(evaluate_recording_csv, path)
    except (RuntimeError, ValueError, OSError) as e:
        response["evaluation_error"] = str(e)
        return web.json_response(response)

    response["evaluation"] = evaluation
    response["evaluation_url"] = f"/logs/{os.path.basename(evaluation['predictions_path'])}"
    return web.json_response(response)


async def serve_record_predictions(request):
    filename = os.path.basename(request.match_info["filename"])
    if not filename.endswith("_predictions.csv"):
        raise web.HTTPNotFound()
    full_path = os.path.abspath(os.path.join(RECORD_LOG_DIR, filename))
    root_path = os.path.abspath(RECORD_LOG_DIR)
    if os.path.commonpath((root_path, full_path)) != root_path or not os.path.isfile(full_path):
        raise web.HTTPNotFound()
    return web.FileResponse(
        full_path,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def api_offline_recent(request):
    items, total = list_saved_offline_images(limit=40)
    return web.json_response({
        "buffered": cam_offline_state.get("buffered", 0),
        "total_saved": total,
        "items": items
    })


async def api_offline_clear(request):
    try:
        timeout = aiohttp.ClientTimeout(total=2.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            await session.get(f"{CAMERA_HTTP_BASE}/offline/ack?id=all")
        cam_offline_state["buffered"] = 0
        cam_offline_state["last_msg"] = "Đã xóa sạch bộ đệm PSRAM"
        await broadcast_offline_state()
        return web.json_response({"ok": True})
    except Exception as e:
        return web.json_response({"ok": False, "err": repr(e)}, status=500)


async def serve_offline_image(request):
    day = os.path.basename(request.match_info["day"])
    filename = os.path.basename(request.match_info["filename"])
    full_path = os.path.abspath(os.path.join(OFFLINE_SAVE_DIR, day, filename))
    root_path = os.path.abspath(OFFLINE_SAVE_DIR)

    if not full_path.startswith(root_path) or not os.path.isfile(full_path):
        raise web.HTTPNotFound()
    return web.FileResponse(full_path)


async def ws_ui(request):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)

    uis.add(ws)
    log("UI CONNECTED | TOTAL:", len(uis))

    await ws.send_json({"status": "ESP32 da ket noi" if (esp and not esp.closed) else "ESP32 chua ket noi"})
    await ws.send_json({"controller": controller_status})
    if latest_sensor is not None:
        await ws.send_json(latest_sensor)
    await ws.send_json({"ml": ml_status})
    if latest_rssi is not None:
        await ws.send_json({"rssi": latest_rssi})

    recent, total_saved = list_saved_offline_images(limit=12)
    off_payload = dict(cam_offline_state)
    off_payload["total_saved"] = total_saved
    off_payload["recent"] = recent
    await ws.send_json({"cam_offline": off_payload})

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    command = json.loads(msg.data).get("cmd")
                except Exception:
                    command = None
                if command not in VALID_COMMANDS:
                    continue
                if esp is None or esp.closed:
                    await ws.send_json({"status": "ESP32 chưa kết nối"})
                    continue
                await send_motor_command(command, "UI")
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        uis.discard(ws)
        log("UI DISCONNECTED | TOTAL:", len(uis))
    return ws


# ==========================================
# ESP32 WEBSOCKET CLIENT LOOP
# ==========================================

async def esp_loop():
    global esp, controller_last_command, active_cmd, latest_rssi

    timeout = aiohttp.ClientTimeout(total=None, sock_connect=5)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            connected = False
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
                    log("ESP32 CONNECTED")
                    await broadcast({"status": "ESP32 da ket noi"})
                    reset_ml_stream()
                    await broadcast({"ml": ml_status})
                    await send_to_esp('{"cmd":"sensor"}')
                    await send_to_esp('{"cmd":"sub"}')

                    async for msg in ws:
                        if msg.type == WSMsgType.TEXT:
                            try:
                                data = json.loads(msg.data)
                                msg_type = data.get("type")

                                if msg_type == "imu":
                                    record_imu(data)
                                    await process_ml_packet(data)
                                    continue

                                if msg_type == "sensor":
                                    await handle_sensor_payload(data, source="WS")
                                    continue

                                if msg_type == "ack":
                                    continue

                                if msg_type == "failsafe":
                                    active_cmd = "dung"
                                    await broadcast({
                                        "active_cmd": "dung",
                                        "source": "FAILSAFE",
                                        "sensor_status": data.get("msg", "Failsafe dừng xe")
                                    })
                                    continue

                                if msg_type == "fail":
                                    active_cmd = "dung"
                                    msg_txt = data.get("msg", "Bị vật cản chặn")
                                    log("ESP32 BLOCKED:", msg_txt)
                                    await broadcast({
                                        "active_cmd": "dung",
                                        "source": "VAT CAN",
                                        "front": data.get("front"),
                                        "back": data.get("rear", data.get("back")),
                                        "sensor_level": "CANH BAO",
                                        "sensor_status": msg_txt
                                    })
                                    continue

                                if msg_type == "auto":
                                    auto_c = data.get("cmd", "dung")
                                    active_cmd = "dung"
                                    log("ESP32 AUTO:", auto_c)
                                    await broadcast({
                                        "active_cmd": auto_c,
                                        "source": "AUTO",
                                        "front": data.get("front"),
                                        "back": data.get("rear", data.get("back")),
                                        "sensor_level": "NGUY HIEM" if auto_c != "dung" else "AN TOAN",
                                        "sensor_status": f"Xe tự lùi tránh vật cản ({auto_c})" if auto_c != "dung" else "Đã về vùng an toàn"
                                    })
                                    continue

                                if msg_type == "error":
                                    await broadcast({"sensor_status": data.get("msg", "Lỗi từ ESP32")})
                                    continue

                            except Exception as e:
                                log("INVALID ESP32 JSON:", repr(e))

                        elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSED, WSMsgType.CLOSE):
                            break

            except Exception as e:
                log("ESP32 CONNECTION ERROR:", repr(e))
            finally:
                esp = None
                controller_last_command = None
                active_cmd = "dung"
                latest_rssi = None
                reset_ml_stream()

            if connected:
                log("ESP32 DISCONNECTED")
                await broadcast({"status": "ESP32 mat ket noi"})
                await publish_ml_status(
                    "ML: MẤT ESP32", "bad",
                    "Đang chờ kết nối lại để nhận dữ liệu MPU6050",
                )

            await asyncio.sleep(2)


# ==========================================
# BACKGROUND TASKS & APP
# ==========================================

async def background(app):
    global esp_send_lock
    esp_send_lock = asyncio.Lock()
    load_ml_model()

    async def status_loop():
        while True:
            connected = (esp is not None and not esp.closed)
            f_val = latest_sensor.get("front") if latest_sensor else "--"
            r_val = latest_sensor.get("back") if latest_sensor else "--"
            mpu_val = latest_sensor.get("mpu_ok") if latest_sensor else False
            log(
                "STATUS | ESP32:", connected,
                "| F:", f_val, "| R:", r_val, "| MPU:", mpu_val,
                "| CAM ANR:", cam_offline_state["online"],
                "| BUF:", cam_offline_state["buffered"]
            )
            await asyncio.sleep(5)

    tasks = [
        asyncio.create_task(esp_loop()),
        asyncio.create_task(status_loop()),
        asyncio.create_task(controller_loop()),
        asyncio.create_task(keepalive_loop()),
        asyncio.create_task(sensor_poll_loop()),
        asyncio.create_task(http_sensor_fallback_loop()),
        asyncio.create_task(wifi_rssi_loop()),
        asyncio.create_task(camera_offline_sync_loop())
    ]

    asyncio.get_running_loop().call_later(1, webbrowser.open, f"http://{UI_HOST}:{UI_PORT}")

    yield

    await send_motor_command("dung")
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = web.Application()
app.add_routes([
    web.get("/", index),
    web.get("/ws/ui", ws_ui),
    web.post("/api/record", api_record),
    web.get("/logs/{filename}", serve_record_predictions),
    web.get("/api/offline/recent", api_offline_recent),
    web.post("/api/offline/clear", api_offline_clear),
    web.get("/offline/{day}/{filename}", serve_offline_image),
])
app.cleanup_ctx.append(background)


if __name__ == "__main__":
    log("STARTING ESP32 CAR UI v5 (PSRAM ANR + AUTO SAFETY + MPU6050 + CONTROLLER)")
    web.run_app(app, host=UI_HOST, port=UI_PORT)