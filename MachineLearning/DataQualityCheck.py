from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


BASE = Path(__file__).resolve().parent
DATASET = BASE / "Dataset"
RAW = DATASET / "RawData.csv"
PREPROCESSED = DATASET / "Preprocessed.csv"
TRAIN = DATASET / "Train.csv"
TEST = DATASET / "Test.csv"
FEATURES = {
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
}


def read_required(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise FileNotFoundError(
            f"{path.name} not found. Run DataPreproccessing.py first."
        )
    frame = pd.read_csv(path)
    if frame.empty:
        raise ValueError(f"{path.name} is empty")
    return frame


def main() -> None:
    raw = read_required(RAW)
    required_raw = {
        "dataset_file", "source_file", "role", "label", "t_esp_ms",
        "cmd", "ax", "ay", "az", "gx", "gy", "gz",
    }
    missing = required_raw.difference(raw.columns)
    if missing:
        raise ValueError(f"RawData.csv is missing columns: {', '.join(sorted(missing))}")
    print(f"RawData.csv: {raw.shape}; source files={raw['dataset_file'].nunique()}")
    print("Raw roles:", raw["role"].value_counts().to_dict())
    print("Raw labels:", raw["label"].value_counts(dropna=False).to_dict())

    preprocessed = read_required(PREPROCESSED)
    missing = (FEATURES | {"role", "label", "window_ms", "segment"}).difference(
        preprocessed.columns
    )
    if missing:
        raise ValueError(
            f"Preprocessed.csv is missing columns: {', '.join(sorted(missing))}"
        )
    train = read_required(TRAIN)
    test = read_required(TEST)
    for path, frame in ((PREPROCESSED, preprocessed), (TRAIN, train), (TEST, test)):
        missing = (FEATURES | {"role", "label", "window_ms", "segment"}).difference(
            frame.columns
        )
        if missing:
            raise ValueError(
                f"{path.name} is missing columns: {', '.join(sorted(missing))}"
            )
        values = frame[list(FEATURES)].to_numpy(dtype=float)
        if not np.isfinite(values).all():
            raise ValueError(f"{path.name} contains missing or non-finite features")
        if frame["window_ms"].isna().any():
            raise ValueError(f"{path.name} has windows with missing window_ms")
        print(
            f"{path.name}: {frame.shape}; windows={frame['window_ms'].value_counts().sort_index().to_dict()}; "
            f"labels={frame['label'].value_counts().to_dict()}"
        )

    if not train["label"].eq("binh_thuong").all():
        raise ValueError("Train.csv must contain only binh_thuong windows")
    if not test["label"].isin({"binh_thuong", "bat_thuong"}).all():
        raise ValueError("Test.csv contains unlabeled/unknown windows")
    if not {"binh_thuong", "bat_thuong"}.issubset(set(test["label"])):
        raise ValueError("Test.csv must contain both normal and anomaly windows")
    print("PASS: schema, finite features, labels, and train/test roles are consistent.")


if __name__ == "__main__":
    main()
