from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest


BASE = Path(__file__).resolve().parent
DATASET = BASE / "Dataset"
MODELS = BASE / "Models"
RESULTS = BASE / "Results"
TRAIN_INPUT = DATASET / "Train.csv"
TEST_INPUT = DATASET / "Test.csv"
PREPROCESSED_INPUT = DATASET / "Preprocessed.csv"
V1_FEATURES = ["g_mag_std", "gx_maxabs", "gy_maxabs"]
V2_FEATURES = [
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
ZSCORE_FEATURES = ["g_mag_std"]
LABELS = {"binh_thuong": 0, "bat_thuong": 1}
V1_WINDOW_MS = 500
V2_WINDOW_MS = 400
ZSCORE_WINDOW_MS = 500
RANDOM_SEED = 42


def quantile_higher(values: np.ndarray, quantile: float) -> float:
    try:
        return float(np.quantile(values, quantile, method="higher"))
    except TypeError:
        return float(np.quantile(values, quantile, interpolation="higher"))


def binary_metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, Any]:
    tp = int(np.sum((actual == 1) & predicted))
    fp = int(np.sum((actual == 0) & predicted))
    fn = int(np.sum((actual == 1) & ~predicted))
    tn = int(np.sum((actual == 0) & ~predicted))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "n": int(len(actual)),
        "tn": tn,
        "fp": fp,
        "fn": fn,
        "tp": tp,
        "accuracy": (tp + tn) / len(actual) if len(actual) else 0.0,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "false_positive_rate": fp / (fp + tn) if fp + tn else 0.0,
    }


def event_metrics(
    frame: pd.DataFrame,
    actual: np.ndarray,
    predicted: np.ndarray,
) -> dict[str, Any]:
    grouped = pd.DataFrame(
        {
            "segment": frame["segment"].to_numpy(),
            "actual": actual,
            "predicted": predicted.astype(int),
        }
    ).groupby("segment", sort=False).agg(
        actual=("actual", "max"),
        predicted=("predicted", "max"),
    )
    return binary_metrics(
        grouped["actual"].to_numpy(dtype=int),
        grouped["predicted"].to_numpy(dtype=bool),
    )


def fit_isolation_forest(
    training: pd.DataFrame,
    calibration: pd.DataFrame,
    features: list[str],
    window_ms: int,
    threshold_quantile: float,
    params: dict[str, Any],
    version: str,
) -> dict[str, Any]:
    model = IsolationForest(
        random_state=RANDOM_SEED,
        n_jobs=-1,
        **params,
    ).fit(training[features])
    calibration_scores = -model.score_samples(calibration[features])
    threshold = quantile_higher(calibration_scores, threshold_quantile)
    model.offset_ = -threshold
    return {
        "model": model,
        "features": features,
        "threshold": threshold,
        "window_ms": window_ms,
        "window_step_ms": 125 if window_ms == 500 else 100,
        "minimum_samples": 10 if window_ms == 500 else 8,
        "settle_ms": 0,
        "threshold_quantile": threshold_quantile,
        "gyro_bias": None,
        "params": params,
        "model_version": version,
        "training_rows": int(len(training)),
        "calibration_rows": int(len(calibration)),
        "warning": (
            "Diagnostic model. Voltage-sag model selection used the available "
            "fault recording; evaluation metrics are exploratory, not independent."
        ),
    }


def fit_robust_zscore(
    training: pd.DataFrame,
    calibration: pd.DataFrame,
) -> dict[str, Any]:
    center = training[ZSCORE_FEATURES].median()
    mad = (training[ZSCORE_FEATURES] - center).abs().median() * 1.4826
    std = training[ZSCORE_FEATURES].std(ddof=1)
    scale = mad.where(mad > 1e-8, std).replace(0, 1e-8)
    calibration_scores = (
        (calibration[ZSCORE_FEATURES] - center) / scale
    ).abs().max(axis=1).to_numpy(dtype=float)
    threshold = quantile_higher(calibration_scores, 0.99)
    return {
        "features": ZSCORE_FEATURES,
        "center": center.to_dict(),
        "scale": scale.to_dict(),
        "threshold": threshold,
        "window_ms": ZSCORE_WINDOW_MS,
        "window_step_ms": 125,
        "minimum_samples": 10,
        "settle_ms": 0,
        "threshold_quantile": 0.99,
        "model_version": "zscore",
        "training_rows": int(len(training)),
        "calibration_rows": int(len(calibration)),
        "warning": (
            "Diagnostic baseline. Voltage-sag model selection used the available "
            "fault recording; evaluation metrics are exploratory."
        ),
    }


def score_bundle(
    bundle: dict[str, Any], frame: pd.DataFrame
) -> tuple[np.ndarray, np.ndarray]:
    if "model" in bundle:
        scores = -bundle["model"].score_samples(frame[bundle["features"]])
    else:
        center = pd.Series(bundle["center"])
        scale = pd.Series(bundle["scale"])
        scores = (
            (frame[bundle["features"]] - center) / scale
        ).abs().max(axis=1).to_numpy(dtype=float)
    predicted = scores > float(bundle["threshold"])
    return scores, predicted


def evaluate_bundle(
    model_name: str,
    bundle: dict[str, Any],
    test: pd.DataFrame,
) -> tuple[list[dict[str, Any]], pd.DataFrame]:
    model_test = test[test["window_ms"].eq(bundle["window_ms"])].copy()
    if model_test.empty:
        raise ValueError(f"No test windows for {model_name} configuration")
    actual = model_test["label"].map(LABELS)
    if actual.isna().any():
        raise ValueError(f"Unknown test labels for {model_name}")
    actual_values = actual.to_numpy(dtype=int)
    scores, predicted = score_bundle(bundle, model_test)
    threshold = float(bundle["threshold"])
    records: list[dict[str, Any]] = []

    def add_metrics(split_name: str, subset: pd.DataFrame, subset_actual: np.ndarray,
                    subset_predicted: np.ndarray) -> None:
        records.append(
            {
                "model": model_name,
                "window_ms": int(bundle["window_ms"]),
                "level": "window",
                "split": split_name,
                "threshold": threshold,
                **binary_metrics(subset_actual, subset_predicted),
            }
        )
        records.append(
            {
                "model": model_name,
                "window_ms": int(bundle["window_ms"]),
                "level": "segment_any_window",
                "split": split_name,
                "threshold": threshold,
                **event_metrics(subset, subset_actual, subset_predicted),
            }
        )

    add_metrics("all_test", model_test, actual_values, predicted)
    for source_name, source_rows in model_test.groupby("dataset_file", sort=False):
        indexes = source_rows.index
        local_positions = model_test.index.get_indexer(indexes)
        add_metrics(
            str(source_name),
            source_rows,
            actual_values[local_positions],
            predicted[local_positions],
        )

    predictions = model_test[
        [
            "dataset_file",
            "source_file",
            "segment",
            "label",
            "cmd",
            "window_ms",
            "t_start_ms",
            "t_end_ms",
        ]
    ].copy()
    predictions.insert(0, "model", model_name)
    predictions["actual_anomaly"] = actual_values
    predictions["anomaly_score"] = scores
    predictions["threshold"] = threshold
    predictions["predicted_anomaly"] = predicted.astype(int)
    return records, predictions


def main() -> None:
    required = (TRAIN_INPUT, TEST_INPUT, PREPROCESSED_INPUT)
    missing = [path for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(
            "Missing processed datasets; run DataPreproccessing.py first: "
            + ", ".join(map(str, missing))
        )

    train_all = pd.read_csv(TRAIN_INPUT)
    test = pd.read_csv(TEST_INPUT)
    preprocessed = pd.read_csv(PREPROCESSED_INPUT)
    train_400 = train_all[train_all["window_ms"].eq(400)].copy()
    train_500 = train_all[train_all["window_ms"].eq(500)].copy()
    calibration_400 = preprocessed[
        preprocessed["role"].eq("calibration")
        & preprocessed["window_ms"].eq(400)
        & preprocessed["label"].eq("binh_thuong")
    ].copy()
    calibration_500 = preprocessed[
        preprocessed["role"].eq("calibration")
        & preprocessed["window_ms"].eq(500)
        & preprocessed["label"].eq("binh_thuong")
    ].copy()
    if any(frame.empty for frame in (
        train_400, train_500, calibration_400, calibration_500, test
    )):
        raise ValueError("Train, calibration, and test features must be non-empty")
    if not train_all["label"].eq("binh_thuong").all():
        raise ValueError("Train.csv must contain only known-normal windows")

    MODELS.mkdir(parents=True, exist_ok=True)
    RESULTS.mkdir(parents=True, exist_ok=True)
    v1 = fit_isolation_forest(
        train_500,
        calibration_500,
        V1_FEATURES,
        V1_WINDOW_MS,
        0.99,
        {
            "n_estimators": 64,
            "max_samples": 1.0,
            "max_features": 1.0,
            "contamination": 0.005,
        },
        "v1",
    )
    v2 = fit_isolation_forest(
        train_400,
        calibration_400,
        V2_FEATURES,
        V2_WINDOW_MS,
        0.95,
        {
            "n_estimators": 300,
            "max_samples": "auto",
            "max_features": 1.0,
            "contamination": 0.005,
        },
        "v2",
    )
    zscore = fit_robust_zscore(train_500, calibration_500)
    bundles = {
        "isolation_forest_v1": v1,
        "isolation_forest_v2": v2,
        "robust_zscore": zscore,
    }
    for filename, bundle in (
        ("isolation_forest_v1.joblib", v1),
        ("isolation_forest_v2.joblib", v2),
        ("robust_zscore.joblib", zscore),
    ):
        joblib.dump(bundle, MODELS / filename)

    metric_rows: list[dict[str, Any]] = []
    prediction_frames = []
    for model_name, bundle in bundles.items():
        records, predictions = evaluate_bundle(model_name, bundle, test)
        metric_rows.extend(records)
        prediction_frames.append(predictions)
    metrics = pd.DataFrame(metric_rows)
    predictions = pd.concat(prediction_frames, ignore_index=True)
    metrics_path = RESULTS / "model_metrics.csv"
    predictions_path = RESULTS / "model_predictions.csv"
    metrics.to_csv(metrics_path, index=False)
    predictions.to_csv(predictions_path, index=False)

    summary = {
        "models": {
            name: {
                "artifact": str(MODELS / filename),
                "features": bundle["features"],
                "window_ms": bundle["window_ms"],
                "threshold": bundle["threshold"],
                "threshold_quantile": bundle["threshold_quantile"],
            }
            for name, filename, bundle in (
                ("isolation_forest_v1", "isolation_forest_v1.joblib", v1),
                ("isolation_forest_v2", "isolation_forest_v2.joblib", v2),
                ("robust_zscore", "robust_zscore.joblib", zscore),
            )
        },
        "version_order_basis": (
            "V1 is the lower-F1 Isolation Forest and V2 is the higher-F1 "
            "Isolation Forest on this run's combined window-level test metrics."
        ),
        "training_sources": sorted(train_all["dataset_file"].unique().tolist()),
        "calibration_sources": sorted(
            preprocessed.loc[
                preprocessed["role"].eq("calibration"), "dataset_file"
            ].unique().tolist()
        ),
        "test_sources": sorted(test["dataset_file"].unique().tolist()),
        "test_windows_by_label": test["label"].value_counts().to_dict(),
        "metrics_csv": str(metrics_path),
        "predictions_csv": str(predictions_path),
        "warning": (
            "Voltage-sag candidate settings were selected using the available "
            "fault recording. Metrics on that recording are exploratory, not "
            "an unbiased independent test."
        ),
    }
    summary_path = RESULTS / "run_summary.json"
    summary_path.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(metrics[metrics["split"].eq("all_test")].to_string(index=False))
    print(f"Models saved in: {MODELS}")
    print(f"Metrics: {metrics_path}")
    print(f"Summary: {summary_path}")


if __name__ == "__main__":
    main()
