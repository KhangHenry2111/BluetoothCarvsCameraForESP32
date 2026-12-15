import csv
import io
import json
import math
import random
from collections import Counter
from pathlib import Path


BASE = Path(__file__).resolve().parent
DATASET = BASE / "Dataset"
JSON_INPUT = DATASET / "RawData.json"
CSV_FALLBACK = DATASET / "RawData.csv"
CLEAN_OUTPUT = DATASET / "DatasetFromMPU6050_clean.csv"
FEATURE_OUTPUT = DATASET / "features.csv"
TRAIN_OUTPUT = DATASET / "Train.csv"
TEST_OUTPUT = DATASET / "Test.csv"

IMU_COLUMNS = ("ax", "ay", "az", "gx", "gy", "gz", "pitch", "roll", "temp")
REQUIRED_COLUMNS = {
    "sample", "ts_ms", "t_esp_ms", "cmd", "auto", "rssi", "front_cm",
    "rear_cm", *IMU_COLUMNS, "a_mag", "g_mag",
}
VALID_COMMANDS = {"dung", "len", "xuong", "trai", "phai"}
FEATURE_COMMANDS = {"dung", "len", "xuong"}
ACCEL_COLUMNS = ("ax", "ay", "az")
GYRO_COLUMNS = ("gx", "gy", "gz")
MAX_GAP_MS = 200
WINDOW_MS = 1000
WINDOW_STEP_MS = 250
MIN_SAMPLES = 20
MIN_COVERAGE_MS = 750
TRAIN_RATIO = 0.8
RANDOM_SEED = 42

FEATURE_COLUMNS = (
    "a_mag_std", "a_mag_p2p", "ax_std", "ay_std", "az_std",
    "gx_std", "gy_std", "gz_mean", "cmd",
)


def parse_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def format_number(value):
    return format(value, ".8g")


def load_clean_rows():
    if JSON_INPUT.is_file():
        source_path = JSON_INPUT
        with source_path.open(encoding="utf-8-sig") as json_file:
            payload = json.load(json_file)
        if isinstance(payload, dict):
            payload = next(
                (payload[key] for key in ("records", "data", "samples") if isinstance(payload.get(key), list)),
                None,
            )
        if not isinstance(payload, list) or not payload or not all(isinstance(row, dict) for row in payload):
            raise ValueError("Raw JSON must be a non-empty list of records or contain records/data/samples")
        columns = list(dict.fromkeys(column for row in payload for column in row))
        source_file = io.StringIO()
        writer = csv.DictWriter(source_file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(payload)
        source_file.seek(0)
    elif CSV_FALLBACK.is_file():
        source_path = CSV_FALLBACK
        source_file = source_path.open(newline="", encoding="utf-8-sig")
    else:
        raise FileNotFoundError(f"Raw JSON or CSV dataset not found in {DATASET}")

    with source_file:
        reader = csv.DictReader(source_file)
        if reader.fieldnames is None:
            raise ValueError(f"Raw dataset has no columns: {source_path}")

        missing = REQUIRED_COLUMNS.difference(reader.fieldnames)
        if missing:
            raise ValueError(f"CSV is missing required columns: {', '.join(sorted(missing))}")

        columns = reader.fieldnames
        rows = []
        seen_samples = set()
        rejected = Counter()
        invalid_ranges = Counter()

        for line_number, raw in enumerate(reader, start=2):
            cmd = str(raw.get("cmd") or "").strip().lower()
            if cmd not in VALID_COMMANDS:
                rejected["invalid_cmd"] += 1
                continue

            numeric = {column: parse_number(raw.get(column)) for column in IMU_COLUMNS}
            sample = parse_number(raw.get("sample"))
            ts_ms = parse_number(raw.get("ts_ms"))
            t_esp_ms = parse_number(raw.get("t_esp_ms"))
            auto = parse_number(raw.get("auto"))
            if (
                sample is None or ts_ms is None or t_esp_ms is None or
                auto not in (0, 1) or any(value is None for value in numeric.values())
            ):
                rejected["invalid_required_value"] += 1
                continue
            if not sample.is_integer() or not ts_ms.is_integer() or not t_esp_ms.is_integer():
                rejected["invalid_integer_field"] += 1
                continue

            sample_id = int(sample)
            if sample_id in seen_samples:
                rejected["duplicate_sample"] += 1
                continue
            seen_samples.add(sample_id)

            if sample_id <= 0 or ts_ms <= 0 or t_esp_ms < 0:
                rejected["invalid_timestamp_or_sample"] += 1
                continue
            if any(abs(numeric[column]) > 4 for column in ACCEL_COLUMNS):
                rejected["accelerometer_out_of_range"] += 1
                continue
            if any(abs(numeric[column]) > 500 for column in GYRO_COLUMNS):
                rejected["gyroscope_out_of_range"] += 1
                continue

            clean = dict(raw)
            clean.update({
                "sample": str(sample_id),
                "ts_ms": str(int(ts_ms)),
                "t_esp_ms": str(int(t_esp_ms)),
                "cmd": cmd,
                "auto": str(int(auto)),
            })
            clean.update({column: format_number(value) for column, value in numeric.items()})

            for column in ("rssi", "front_cm", "rear_cm"):
                value = parse_number(raw.get(column))
                if value is None:
                    clean[column] = ""
                    if str(raw.get(column) or "").strip():
                        invalid_ranges[f"{column}_invalid"] += 1
                elif column == "rssi" and not -100 <= value <= 0:
                    clean[column] = ""
                    invalid_ranges[f"{column}_out_of_range"] += 1
                elif column in ("front_cm", "rear_cm") and not 2 <= value <= 200:
                    clean[column] = ""
                    invalid_ranges[f"{column}_out_of_range"] += 1
                else:
                    clean[column] = format_number(value)

            clean["a_mag"] = format_number(math.sqrt(sum(numeric[key] ** 2 for key in ACCEL_COLUMNS)))
            clean["g_mag"] = format_number(math.sqrt(sum(numeric[key] ** 2 for key in GYRO_COLUMNS)))
            rows.append((line_number, clean))

    return source_path, columns, rows, rejected, invalid_ranges


def segment_rows(rows):
    segments = []
    current = []
    previous = None

    for _, row in rows:
        t_esp_ms = int(row["t_esp_ms"])
        gap = t_esp_ms - int(previous["t_esp_ms"]) if previous else None
        starts_segment = (
            previous is None or row["cmd"] != previous["cmd"] or
            gap <= 0 or gap > MAX_GAP_MS
        )
        if starts_segment and current:
            segments.append(current)
            current = []
        current.append(row)
        previous = row

    if current:
        segments.append(current)
    return segments


def sample_std(values):
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))


def make_features(segments):
    features = []
    for segment in segments:
        command = segment[0]["cmd"]
        if command not in FEATURE_COMMANDS:
            continue

        first_ms = int(segment[0]["t_esp_ms"])
        last_ms = int(segment[-1]["t_esp_ms"])
        window_start = first_ms
        while window_start + WINDOW_MS <= last_ms:
            window_end = window_start + WINDOW_MS
            window = [
                row for row in segment
                if window_start <= int(row["t_esp_ms"]) < window_end
            ]
            coverage = (
                int(window[-1]["t_esp_ms"]) - int(window[0]["t_esp_ms"])
                if len(window) >= 2 else 0
            )
            if len(window) >= MIN_SAMPLES and coverage >= MIN_COVERAGE_MS:
                values = {
                    column: [float(row[column]) for row in window]
                    for column in ("a_mag", "ax", "ay", "az", "gx", "gy", "gz")
                }
                features.append({
                    "a_mag_std": sample_std(values["a_mag"]),
                    "a_mag_p2p": max(values["a_mag"]) - min(values["a_mag"]),
                    "ax_std": sample_std(values["ax"]),
                    "ay_std": sample_std(values["ay"]),
                    "az_std": sample_std(values["az"]),
                    "gx_std": sample_std(values["gx"]),
                    "gy_std": sample_std(values["gy"]),
                    "gz_mean": sum(values["gz"]) / len(values["gz"]),
                    "cmd": command,
                })
            window_start += WINDOW_STEP_MS
    return features


def write_csv(path, columns, rows):
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main():
    source_path, columns, located_rows, rejected, invalid_ranges = load_clean_rows()
    rows = [row for _, row in located_rows]
    segments = segment_rows(located_rows)
    features = make_features(segments)

    if len(segments) < 2:
        raise ValueError("At least two independent segments are required to create train/test sets")
    segment_order = list(range(len(segments)))
    random.Random(RANDOM_SEED).shuffle(segment_order)
    split_index = max(1, min(len(segments) - 1, int(len(segments) * TRAIN_RATIO)))
    train_segment_ids = set(segment_order[:split_index])
    train_rows = [row for index, segment in enumerate(segments) if index in train_segment_ids for row in segment]
    test_rows = [row for index, segment in enumerate(segments) if index not in train_segment_ids for row in segment]

    write_csv(CLEAN_OUTPUT, columns, rows)
    write_csv(FEATURE_OUTPUT, FEATURE_COLUMNS, features)
    write_csv(TRAIN_OUTPUT, columns, train_rows)
    if source_path == JSON_INPUT or not TEST_OUTPUT.exists():
        write_csv(TEST_OUTPUT, columns, test_rows)
    else:
        print(f"Preserved existing test set (CSV fallback has no labels): {TEST_OUTPUT}")

    print(f"Raw input: {source_path}")
    print(f"Raw rows: {len(located_rows) + sum(rejected.values())}")
    print(f"Clean rows: {len(rows)}; rejected rows: {sum(rejected.values())}")
    for reason, count in sorted(rejected.items()):
        print(f"  rejected {reason}: {count}")
    for reason, count in sorted(invalid_ranges.items()):
        print(f"  blanked {reason}: {count}")
    print(f"Segments: {len(segments)} (command changes or gaps > {MAX_GAP_MS} ms)")
    print(f"Feature windows: {len(features)}; commands: {dict(Counter(row['cmd'] for row in features))}")
    print(f"Clean dataset: {CLEAN_OUTPUT}")
    print(f"Feature dataset: {FEATURE_OUTPUT}")
    print(f"Train: {len(train_rows)} rows across {split_index} segments -> {TRAIN_OUTPUT}")
    print(f"Test: {len(test_rows)} rows across {len(segments) - split_index} segments -> {TEST_OUTPUT}")


if __name__ == "__main__":
    main()
