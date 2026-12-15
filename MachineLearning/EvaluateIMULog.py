from __future__ import annotations

import argparse
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

try:
    from .DataPreproccessing import extract_engineered_windows, preprocess_rows
except ImportError:
    from DataPreproccessing import extract_engineered_windows, preprocess_rows


BASE = Path(__file__).resolve().parent
MODELS = BASE / "Models"
DEFAULT_MODEL = MODELS / "isolation_forest_v2.joblib"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Score a raw IMU log with a saved Isolation Forest or Z-score model"
    )
    parser.add_argument("csv", type=Path, help="Path to a raw IMU CSV")
    parser.add_argument(
        "--model",
        type=Path,
        default=DEFAULT_MODEL,
        help=f"Model bundle (default: {DEFAULT_MODEL})",
    )
    parser.add_argument("--output", type=Path, help="Optional predictions CSV path")
    args = parser.parse_args()
    if not args.csv.is_file():
        raise FileNotFoundError(f"Input CSV not found: {args.csv}")
    if not args.model.is_file():
        raise FileNotFoundError(f"Model not found: {args.model}")

    raw = pd.read_csv(args.csv)
    if raw.empty:
        raise ValueError(f"{args.csv.name} contains no rows")
    raw["dataset_file"] = args.csv.name
    if "source_file" not in raw.columns:
        raw["source_file"] = args.csv.name
    else:
        raw["source_file"] = raw["source_file"].fillna(args.csv.name).astype(str)
    raw["role"] = "inference"
    raw["label"] = "unknown"
    processed = preprocess_rows(raw)

    bundle = joblib.load(args.model)
    try:
        window_ms = int(bundle["window_ms"])
        step_ms = int(bundle["window_step_ms"])
        min_samples = int(bundle["minimum_samples"])
        features = list(bundle["features"])
        threshold = float(bundle["threshold"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Model bundle has an invalid feature/window schema") from error
    windows = extract_engineered_windows(
        processed, window_ms, step_ms, min_samples
    )
    if windows.empty:
        raise ValueError(
            f"No eligible {window_ms} ms movement windows found in {args.csv.name}"
        )
    missing_features = set(features).difference(windows.columns)
    if missing_features:
        raise ValueError(
            "Extracted windows are missing model features: "
            + ", ".join(sorted(missing_features))
        )

    if "model" in bundle:
        scores = -bundle["model"].score_samples(windows[features])
    else:
        center = pd.Series(bundle["center"])
        scale = pd.Series(bundle["scale"])
        scores = (
            (windows[features] - center) / scale
        ).abs().max(axis=1).to_numpy(dtype=float)
    predicted = scores > threshold
    windows["anomaly_score"] = scores
    windows["threshold"] = threshold
    windows["predicted_anomaly"] = predicted
    windows["prediction"] = np.where(predicted, "bat_thuong", "binh_thuong")

    output = args.output or args.csv.with_name(
        f"{args.csv.stem}_{args.model.stem}_predictions.csv"
    )
    windows.to_csv(output, index=False)
    print(f"Model: {args.model.name}")
    print(f"Scored windows: {len(windows)}")
    print(f"Predictions: {windows['prediction'].value_counts().to_dict()}")
    print(f"Threshold: {threshold:.6f}")
    print(f"Output: {output}")


if __name__ == "__main__":
    main()
