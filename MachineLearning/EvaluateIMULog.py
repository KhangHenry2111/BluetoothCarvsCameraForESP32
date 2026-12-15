import argparse
from pathlib import Path

import joblib
import numpy as np
import pandas as pd


DATA = Path(__file__).resolve().parent / "Dataset"
MODEL_PATH = DATA / "isolation_forest.joblib"
FEATURES = ["a_mag_std", "ax_std", "ay_std", "gx_std", "gy_std", "gz_mean"]
ACCEL_COLUMNS = ("ax", "ay", "az")
GYRO_COLUMNS = ("gx", "gy", "gz")
MAX_GAP_MS = 200
SETTLE_MS = 300
WINDOW_MS = 1000
WINDOW_STEP_MS = 250
MIN_SAMPLES = 15


def extract_windows(source: Path, gyro_bias: float) -> pd.DataFrame:
    frame = pd.read_csv(source)
    required = {
        "t_esp_ms", "cmd", *ACCEL_COLUMNS, *GYRO_COLUMNS,
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"{source.name} is missing columns: {', '.join(sorted(missing))}")
    if frame.empty:
        raise ValueError(f"{source.name} contains no IMU samples")

    numeric_columns = ["t_esp_ms", *ACCEL_COLUMNS, *GYRO_COLUMNS]
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=numeric_columns + ["cmd"]).copy()
    if frame.empty:
        raise ValueError(f"{source.name} has no rows with valid IMU values")

    dt = frame["t_esp_ms"].diff()
    frame["seg"] = (
        (frame["cmd"] != frame["cmd"].shift()) |
        (dt <= 0) |
        (dt > MAX_GAP_MS)
    ).cumsum()
    elapsed = frame["t_esp_ms"] - frame.groupby("seg")["t_esp_ms"].transform("first")
    frame = frame[frame["cmd"].isin(["len", "xuong"]) & (elapsed >= SETTLE_MS)]

    rows = []
    for segment_id, segment in frame.groupby("seg"):
        relative_ms = segment["t_esp_ms"] - segment["t_esp_ms"].iloc[0]
        for offset_ms in range(0, int(relative_ms.max()) - 700, WINDOW_STEP_MS):
            window = segment[
                (relative_ms >= offset_ms) &
                (relative_ms < offset_ms + WINDOW_MS)
            ]
            if len(window) < MIN_SAMPLES:
                continue

            values = {
                column: window[column].to_numpy(dtype=float)
                for column in (*ACCEL_COLUMNS, *GYRO_COLUMNS)
            }
            accel_magnitude = np.sqrt(sum(values[key] ** 2 for key in ACCEL_COLUMNS))
            rows.append({
                "segment": int(segment_id),
                "cmd": str(window["cmd"].iloc[0]),
                "t_start_ms": int(window["t_esp_ms"].iloc[0]),
                "t_end_ms": int(window["t_esp_ms"].iloc[-1]),
                "samples": len(window),
                "a_mag_std": float(np.std(accel_magnitude, ddof=1)),
                "ax_std": float(np.std(values["ax"], ddof=1)),
                "ay_std": float(np.std(values["ay"], ddof=1)),
                "gx_std": float(np.std(values["gx"], ddof=1)),
                "gy_std": float(np.std(values["gy"], ddof=1)),
                "gz_mean": float(np.mean(values["gz"] - gyro_bias)),
            })

    return pd.DataFrame(rows)


def main():
    parser = argparse.ArgumentParser(
        description="Score forward/reverse IMU windows with the trained Isolation Forest"
    )
    parser.add_argument("csv", type=Path, help="Path to a recorded IMU CSV")
    parser.add_argument(
        "--output",
        type=Path,
        help="Output CSV path (default: <input>_predictions.csv)",
    )
    parser.add_argument(
        "--model",
        type=Path,
        default=MODEL_PATH,
        help=f"Trained model path (default: {MODEL_PATH})",
    )
    args = parser.parse_args()

    if not args.csv.is_file():
        raise FileNotFoundError(f"Input CSV not found: {args.csv}")
    if not args.model.is_file():
        raise FileNotFoundError(f"Trained model not found: {args.model}")

    bundle = joblib.load(args.model)
    if bundle.get("features") != FEATURES:
        raise ValueError(
            f"Model feature schema mismatch: expected {FEATURES}, "
            f"got {bundle.get('features')}"
        )

    windows = extract_windows(args.csv, float(bundle["gyro_bias"]))
    if windows.empty:
        raise ValueError(
            "No eligible forward/reverse windows found "
            "(need at least 15 samples in a 1-second window after settling)"
        )

    model = bundle["model"]
    windows["anomaly_score"] = -model.score_samples(windows[FEATURES])
    windows["threshold"] = float(-model.offset_)
    windows["prediction"] = np.where(
        windows["anomaly_score"] > windows["threshold"],
        "bat_thuong",
        "binh_thuong",
    )

    output = args.output or args.csv.with_name(f"{args.csv.stem}_predictions.csv")
    windows.to_csv(output, index=False)
    counts = windows["prediction"].value_counts().to_dict()
    print(f"Input rows: {len(pd.read_csv(args.csv))}")
    print(f"Scored windows: {len(windows)}")
    print(f"Predictions: {counts}")
    print(f"Threshold: {windows['threshold'].iloc[0]:.6f}")
    print(f"Window predictions: {output}")


if __name__ == "__main__":
    main()
