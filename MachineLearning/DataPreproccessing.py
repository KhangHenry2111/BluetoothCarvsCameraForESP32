from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


BASE = Path(__file__).resolve().parent
DATASET = BASE / "Dataset"
SOURCE_DIR = BASE / "RawSources"
RAW_OUTPUT = DATASET / "RawData.csv"
PREPROCESSED_OUTPUT = DATASET / "Preprocessed.csv"
TRAIN_OUTPUT = DATASET / "Train.csv"
TEST_OUTPUT = DATASET / "Test.csv"

SOURCE_ROLES = {
    "Train_raw.csv": ("train", "binh_thuong"),
    "normal_session_2.csv": ("train", "binh_thuong"),
    "normal_session_1.csv": ("calibration", "binh_thuong"),
    "Test_labeled.csv": ("test", None),
    "fault_final_voltage_sag.csv": ("test", "bat_thuong"),
    "fault_missing_front_left_wheel.csv": ("test", "bat_thuong"),
    "normal_session_3_power_glitches.csv": ("stress", "unknown"),
    "merged_unlabeled.csv": ("excluded", "unknown"),
}
WINDOW_SPECS = ((400, 100, 8), (500, 125, 10))
REQUIRED_COLUMNS = {
    "t_esp_ms", "cmd", "ax", "ay", "az", "gx", "gy", "gz",
}
FEATURE_COLUMNS = (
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
)
MOVEMENT_COMMANDS = {"len", "xuong"}
MAX_GAP_MS = 200


def load_raw_sources() -> pd.DataFrame:
    if not SOURCE_DIR.is_dir():
        raise FileNotFoundError(f"Raw source directory not found: {SOURCE_DIR}")

    frames: list[pd.DataFrame] = []
    for filename, (role, default_label) in SOURCE_ROLES.items():
        path = SOURCE_DIR / filename
        if not path.is_file():
            raise FileNotFoundError(f"Required raw source is missing: {path}")
        frame = pd.read_csv(path)
        if frame.empty:
            raise ValueError(f"{filename} contains no rows")
        missing = REQUIRED_COLUMNS.difference(frame.columns)
        if missing:
            raise ValueError(
                f"{filename} is missing columns: {', '.join(sorted(missing))}"
            )

        frame = frame.copy()
        frame["dataset_file"] = filename
        if "source_file" not in frame.columns:
            frame["source_file"] = filename
        else:
            frame["source_file"] = frame["source_file"].fillna(filename).astype(str)
        frame["role"] = role
        if default_label is not None:
            frame["label"] = default_label
        elif "label" not in frame.columns:
            raise ValueError(f"{filename} must contain a label column")
        else:
            frame["label"] = (
                frame["label"].astype(str).str.strip().str.lower()
            )

        labels = frame["label"]
        allowed = {"binh_thuong", "bat_thuong", "unknown"}
        invalid = set(labels.dropna().unique()) - allowed
        if invalid or labels.isna().any():
            raise ValueError(
                f"{filename} has invalid or missing labels: {sorted(invalid)}"
            )
        frames.append(frame)

    raw = pd.concat(frames, ignore_index=True, sort=False)
    if raw.empty:
        raise ValueError("No raw rows were loaded")
    return raw


def preprocess_rows(raw: pd.DataFrame) -> pd.DataFrame:
    frame = raw.copy()
    frame["cmd"] = frame["cmd"].astype(str).str.strip().str.lower()
    numeric = ["t_esp_ms", "ax", "ay", "az", "gx", "gy", "gz"]
    for column in numeric:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")

    frame = frame.dropna(subset=numeric + ["cmd", "dataset_file", "source_file"])
    frame = frame[frame["cmd"].ne("")].copy()
    if frame.empty:
        raise ValueError("No valid IMU samples remain after preprocessing")
    if not np.isfinite(frame[numeric].to_numpy(dtype=float)).all():
        raise ValueError("Preprocessed IMU measurements contain non-finite values")

    accel = frame[["ax", "ay", "az"]].to_numpy(dtype=float)
    gyro = frame[["gx", "gy", "gz"]].to_numpy(dtype=float)
    frame["a_mag"] = np.linalg.norm(accel, axis=1)
    frame["g_mag"] = np.linalg.norm(gyro, axis=1)
    return frame.reset_index(drop=True)


def _label_for_window(window: pd.DataFrame) -> str:
    values = window["label"].dropna().astype(str).str.strip().str.lower()
    if values.empty:
        return "unknown"
    return str(values.mode().iloc[0])


def extract_engineered_windows(
    frame: pd.DataFrame,
    window_ms: int,
    step_ms: int,
    min_samples: int,
) -> pd.DataFrame:
    missing = REQUIRED_COLUMNS.union(
        {"dataset_file", "source_file", "role", "label"}
    ).difference(frame.columns)
    if missing:
        raise ValueError(
            "Preprocessed samples are missing columns: "
            + ", ".join(sorted(missing))
        )

    rows: list[dict[str, Any]] = []
    group_columns = ["dataset_file", "source_file"]
    for (dataset_file, source_file), source in frame.groupby(
        group_columns, sort=False, dropna=False
    ):
        source = source.reset_index(drop=True)
        delta = source["t_esp_ms"].diff()
        breaks = (
            source["cmd"].ne(source["cmd"].shift())
            | delta.le(0)
            | delta.gt(MAX_GAP_MS)
        )
        source["segment_number"] = breaks.cumsum()

        for segment_number, segment in source.groupby("segment_number", sort=True):
            command = str(segment["cmd"].iloc[0])
            if command not in MOVEMENT_COMMANDS:
                continue
            times = segment["t_esp_ms"].to_numpy(dtype=float)
            relative = times - times[0]
            final_offset = int(relative.max()) - window_ms
            for offset in range(0, final_offset + 1, step_ms):
                mask = (relative >= offset) & (relative < offset + window_ms)
                window = segment.loc[mask]
                if len(window) < min_samples:
                    continue
                accel = window[["ax", "ay", "az"]].to_numpy(dtype=float)
                gyro = window[["gx", "gy", "gz"]].to_numpy(dtype=float)
                timestamps = window["t_esp_ms"].to_numpy(dtype=float)
                dt = np.diff(timestamps) / 1000.0
                if len(dt) == 0 or np.any(dt <= 0):
                    continue
                jerk = np.diff(accel, axis=0) / dt[:, None]
                accel_magnitude = np.linalg.norm(accel, axis=1)
                gyro_magnitude = np.linalg.norm(gyro, axis=1)
                segment_id = (
                    f"{dataset_file}:{source_file}:{int(segment_number):04d}"
                )
                rows.append(
                    {
                        "dataset_file": str(dataset_file),
                        "source_file": str(source_file),
                        "role": str(window["role"].iloc[0]),
                        "segment": segment_id,
                        "label": _label_for_window(window),
                        "cmd": command,
                        "window_ms": window_ms,
                        "step_ms": step_ms,
                        "min_samples": min_samples,
                        "t_start_ms": int(window["t_esp_ms"].iloc[0]),
                        "t_end_ms": int(window["t_esp_ms"].iloc[-1]),
                        "samples": int(len(window)),
                        "a_mag_std": float(np.std(accel_magnitude, ddof=1)),
                        "a_mag_max": float(np.max(accel_magnitude)),
                        "g_mag_mean": float(np.mean(gyro_magnitude)),
                        "g_mag_std": float(np.std(gyro_magnitude, ddof=1)),
                        "g_mag_max": float(np.max(gyro_magnitude)),
                        "gx_maxabs": float(np.max(np.abs(gyro[:, 0]))),
                        "gy_maxabs": float(np.max(np.abs(gyro[:, 1]))),
                        "gz_maxabs": float(np.max(np.abs(gyro[:, 2]))),
                        "acc_dyn_rms": float(
                            np.sqrt(
                                np.mean(
                                    np.sum(
                                        (accel - np.mean(accel, axis=0)) ** 2,
                                        axis=1,
                                    )
                                )
                            )
                        ),
                        "jerk_rms": float(np.sqrt(np.mean(np.sum(jerk**2, axis=1)))),
                    }
                )
    return pd.DataFrame(rows)


def main() -> None:
    raw = load_raw_sources()
    preprocessed = preprocess_rows(raw)
    feature_frames = [
        extract_engineered_windows(preprocessed, *spec)
        for spec in WINDOW_SPECS
    ]
    features = pd.concat(feature_frames, ignore_index=True)
    if features.empty:
        raise ValueError("No eligible movement windows were generated")

    train = features[features["role"].eq("train")].copy()
    test = features[features["role"].eq("test")].copy()
    if train.empty or test.empty:
        raise ValueError("Processed train and test splits must both contain windows")
    if not train["label"].eq("binh_thuong").all():
        raise ValueError("Training data must contain only known-normal windows")
    if not {"binh_thuong", "bat_thuong"}.issubset(set(test["label"])):
        raise ValueError("Test data must contain normal and anomaly windows")

    RAW_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    raw.to_csv(RAW_OUTPUT, index=False)
    features.to_csv(PREPROCESSED_OUTPUT, index=False)
    train.to_csv(TRAIN_OUTPUT, index=False)
    test.to_csv(TEST_OUTPUT, index=False)

    print(f"Raw samples: {len(raw)} -> {RAW_OUTPUT}")
    print(
        f"Preprocessed feature windows: {len(features)} -> {PREPROCESSED_OUTPUT}"
    )
    print(
        f"Train feature windows: {len(train)} "
        f"({train['window_ms'].value_counts().sort_index().to_dict()}) -> {TRAIN_OUTPUT}"
    )
    print(
        f"Test feature windows: {len(test)} "
        f"({test['window_ms'].value_counts().sort_index().to_dict()}) -> {TEST_OUTPUT}"
    )
    print(f"Calibration windows: {int(features['role'].eq('calibration').sum())}")
    print(f"Excluded/stress windows: {int(features['role'].isin(['excluded', 'stress']).sum())}")


if __name__ == "__main__":
    main()
