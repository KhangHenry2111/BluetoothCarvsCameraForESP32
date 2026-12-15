from pathlib import Path
import random

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest


DATA = Path(__file__).resolve().parent / "Dataset"
TRAIN_INPUT = DATA / "Train.csv"
TEST_INPUT = DATA / "Test.csv"
MODEL_OUTPUT = DATA / "isolation_forest.joblib"
EVALUATION_OUTPUT = DATA / "test_evaluation.csv"
FEATS = ["a_mag_std", "ax_std", "ay_std", "gx_std", "gy_std", "gz_mean"]
ACCEL_COLUMNS = ("ax", "ay", "az")
GYRO_COLUMNS = ("gx", "gy", "gz")
MAX_GAP_MS = 200
SETTLE_MS = 300
WINDOW_MS = 1000
WINDOW_STEP_MS = 250
MIN_SAMPLES = 15
RANDOM_SEED = 42
PARAM_CANDIDATES = [
    dict(n_estimators=200, max_samples="auto", max_features=1.0, contamination=0.02),
    dict(n_estimators=200, max_samples="auto", max_features=1.0, contamination=0.01),
    dict(n_estimators=200, max_samples="auto", max_features=1.0, contamination=0.005),
    dict(n_estimators=500, max_samples="auto", max_features=1.0, contamination=0.01),
    dict(n_estimators=100, max_samples="auto", max_features=1.0, contamination=0.01),
    dict(n_estimators=300, max_samples=0.7, max_features=1.0, contamination=0.01),
    dict(n_estimators=300, max_samples=1.0, max_features=1.0, contamination=0.01),
    dict(n_estimators=300, max_samples="auto", max_features=0.8, contamination=0.01),
    dict(n_estimators=500, max_samples=0.7, max_features=0.8, contamination=0.005),
    dict(n_estimators=1000, max_samples="auto", max_features=1.0, contamination=0.005),
    dict(n_estimators=200, max_samples=0.9, max_features=1.0, contamination=0.005),
    dict(n_estimators=150, max_samples="auto", max_features=1.0, contamination=0.002),
    dict(n_estimators=250, max_samples="auto", max_features=0.9, contamination=0.001),
]


def gyro_bias(frame: pd.DataFrame) -> float:
    stationary = pd.to_numeric(
        frame.loc[frame["cmd"].astype(str).str.lower() == "dung", "gz"],
        errors="coerce",
    ).dropna()
    if stationary.empty:
        raise ValueError(f"{TRAIN_INPUT.name} has no valid gz readings with cmd='dung'")
    return float(stationary.median())


def extract_features(path: Path, bias: float) -> pd.DataFrame:
    frame = pd.read_csv(path)
    required = {"t_esp_ms", "cmd", "a_mag", *ACCEL_COLUMNS, *GYRO_COLUMNS}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"{path.name} is missing columns: {', '.join(sorted(missing))}")
    if frame.empty:
        raise ValueError(f"{path.name} contains no IMU samples")

    frame["cmd"] = frame["cmd"].astype(str).str.lower()
    numeric_columns = ["t_esp_ms", "a_mag", *ACCEL_COLUMNS, *GYRO_COLUMNS]
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=numeric_columns + ["cmd"]).copy()
    if frame.empty:
        raise ValueError(f"{path.name} has no rows with valid IMU values")

    delta = frame["t_esp_ms"].diff()
    frame["segment"] = (
        (frame["cmd"] != frame["cmd"].shift()) |
        (delta <= 0) |
        (delta > MAX_GAP_MS)
    ).cumsum()
    elapsed = frame["t_esp_ms"] - frame.groupby("segment")["t_esp_ms"].transform("first")
    frame = frame[frame["cmd"].isin(["len", "xuong"]) & (elapsed >= SETTLE_MS)]

    rows = []
    for segment_id, segment in frame.groupby("segment"):
        relative_ms = segment["t_esp_ms"] - segment["t_esp_ms"].iloc[0]
        final_offset = int(relative_ms.max()) - WINDOW_MS
        for offset_ms in range(0, final_offset + 1, WINDOW_STEP_MS):
            window = segment[
                (relative_ms >= offset_ms) &
                (relative_ms < offset_ms + WINDOW_MS)
            ]
            if len(window) < MIN_SAMPLES:
                continue

            values = {
                column: window[column].to_numpy(dtype=float)
                for column in ("a_mag", *ACCEL_COLUMNS, *GYRO_COLUMNS)
            }
            label = "unlabeled"
            if "label" in window and window["label"].notna().any():
                labels = window["label"].dropna().astype(str)
                if not labels.empty:
                    label = str(labels.mode().iloc[0])
            rows.append({
                "segment": f"{path.stem}_{segment_id:04d}",
                "cmd": str(window["cmd"].iloc[0]),
                "label": label,
                "t_start_ms": int(window["t_esp_ms"].iloc[0]),
                "t_end_ms": int(window["t_esp_ms"].iloc[-1]),
                "samples": len(window),
                "a_mag_std": float(np.std(values["a_mag"], ddof=1)),
                "ax_std": float(np.std(values["ax"], ddof=1)),
                "ay_std": float(np.std(values["ay"], ddof=1)),
                "gx_std": float(np.std(values["gx"], ddof=1)),
                "gy_std": float(np.std(values["gy"], ddof=1)),
                "gz_mean": float(np.mean(values["gz"] - bias)),
            })

    result = pd.DataFrame(rows)
    print(f"{path.name}: {len(result)} feature windows")
    return result


def select_params(train: pd.DataFrame) -> dict:
    segments = train["segment"].drop_duplicates().tolist()
    if len(segments) < 2:
        raise ValueError("Train.csv needs at least two movement segments for parameter selection")

    random.Random(RANDOM_SEED).shuffle(segments)
    split_index = max(1, min(len(segments) - 1, int(len(segments) * 0.8)))
    fit_segments = set(segments[:split_index])
    fit_rows = train[train["segment"].isin(fit_segments)]
    validation_rows = train[~train["segment"].isin(fit_segments)]

    best = None
    for trial, params in enumerate(PARAM_CANDIDATES, start=1):
        candidate = IsolationForest(random_state=RANDOM_SEED, n_jobs=-1, **params).fit(fit_rows[FEATS])
        false_positive_rate = float((candidate.predict(validation_rows[FEATS]) == -1).mean())
        calibration_error = abs(false_positive_rate - params["contamination"])
        print(
            f"Trial {trial}: validation FPR={false_positive_rate:.1%}, "
            f"contamination={params['contamination']:.1%}"
        )
        quality = (calibration_error, params["n_estimators"])
        if best is None or quality < best["quality"]:
            best = {"quality": quality, "params": params}
    return best["params"]


def main() -> None:
    for input_path in (TRAIN_INPUT, TEST_INPUT):
        if not input_path.is_file():
            raise FileNotFoundError(f"Dataset not found: {input_path}. Run DataPreproccessing.py first.")

    training_frame = pd.read_csv(TRAIN_INPUT)
    bias = gyro_bias(training_frame)
    train = extract_features(TRAIN_INPUT, bias)
    test = extract_features(TEST_INPUT, bias)
    if train.empty:
        raise ValueError("No valid feature windows were generated from Train.csv")
    if test.empty:
        raise ValueError("No valid feature windows were generated from Test.csv")

    params = select_params(train)
    model = IsolationForest(random_state=RANDOM_SEED, n_jobs=-1, **params).fit(train[FEATS])
    joblib.dump({
        "model": model,
        "features": FEATS,
        "gyro_bias": bias,
        "params": params,
        "training_file": TRAIN_INPUT.name,
    }, MODEL_OUTPUT)

    evaluation = test.copy()
    evaluation.insert(0, "evaluation_sample", np.arange(1, len(evaluation) + 1))
    evaluation["predicted_anomaly"] = model.predict(evaluation[FEATS]) == -1
    evaluation["anomaly_score"] = -model.score_samples(evaluation[FEATS])
    evaluation["dataset"] = TEST_INPUT.name
    evaluation.to_csv(EVALUATION_OUTPUT, index=False)

    labels = evaluation["label"].astype(str).str.strip().str.lower()
    normal_labels = {"normal", "binh_thuong", "bình_thường", "healthy", "0"}
    normal_rows = labels.isin(normal_labels)
    fault_rows = ~normal_rows & ~labels.isin({"", "unlabeled", "nan", "none"})
    print(f"Selected params: {params}")
    print(f"Train windows: {len(train)}; train anomalies: {(model.predict(train[FEATS]) == -1).mean():.1%}")
    if normal_rows.any():
        print(f"Test normal windows: {int(normal_rows.sum())}; FPR: {evaluation.loc[normal_rows, 'predicted_anomaly'].mean():.1%}")
    if fault_rows.any():
        print(f"Test labeled fault windows: {int(fault_rows.sum())}; recall: {evaluation.loc[fault_rows, 'predicted_anomaly'].mean():.1%}")
    print(f"Model: {MODEL_OUTPUT}")
    print(f"Test predictions: {EVALUATION_OUTPUT}")


if __name__ == "__main__":
    main()