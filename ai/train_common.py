"""세 학습 CLI의 공통 저장·격자 탐색 도구."""
from __future__ import annotations

import csv
import itertools
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ai.model_card import create_model_card, save_model_card
from ai.modeling import TabularRegressor, dataset_seeds, mean_absolute_error


def fit_hist_regressor(
    train_rows: Sequence[Mapping[str, Any]],
    validation_rows: Sequence[Mapping[str, Any]],
    *,
    features: Sequence[str],
    categorical: Sequence[str],
    target: str,
    seed: int,
    monotonic: Sequence[int] | None = None,
) -> tuple[TabularRegressor, dict[str, Any], dict[str, float]]:
    from sklearn.ensemble import HistGradientBoostingRegressor

    all_rows = [*train_rows, *validation_rows]
    _, categories = TabularRegressor.fit_matrix(train_rows, features, categorical)
    encoder = TabularRegressor(None, list(features), list(categorical), categories)
    x_train = encoder.matrix(train_rows)
    x_validation = encoder.matrix(validation_rows)
    y_train = [float(row[target]) for row in train_rows]
    y_validation = [float(row[target]) for row in validation_rows]
    grid = itertools.product((0.02, 0.05, 0.1), (15, 31, 63), (10, 20, 40))
    best: tuple[float, dict[str, Any]] | None = None
    for learning_rate, max_leaf_nodes, min_samples_leaf in grid:
        params = {
            "loss": "absolute_error",
            "learning_rate": learning_rate,
            "max_leaf_nodes": max_leaf_nodes,
            "min_samples_leaf": min_samples_leaf,
            "max_iter": 300,
            "early_stopping": len(train_rows) >= 100,
            "random_state": seed,
        }
        if monotonic is not None:
            params["monotonic_cst"] = list(monotonic)
        estimator = HistGradientBoostingRegressor(**params).fit(x_train, y_train)
        predicted = estimator.predict(x_validation)
        score = mean_absolute_error(y_validation, predicted)
        if best is None or score < best[0]:
            best = (score, params)
    assert best is not None
    estimator = HistGradientBoostingRegressor(**best[1]).fit(
        encoder.matrix(all_rows), [float(row[target]) for row in all_rows],
    )
    model = TabularRegressor(
        estimator, list(features), list(categorical), categories,
        clip_min=0.0,
        clip_max=100.0 if target == "soc_end" else None,
    )
    return model, best[1], {"val_mae": best[0]}


def fit_battery_candidates(
    train_rows: Sequence[Mapping[str, Any]],
    validation_rows: Sequence[Mapping[str, Any]],
    *,
    features: Sequence[str],
    target: str,
    seed: int,
    monotonic: Sequence[int],
) -> tuple[TabularRegressor, dict[str, Any], dict[str, Any]]:
    """LightGBM과 MLP를 같은 검증 split에서 비교하고 MAE가 낮은 모델을 선택한다."""
    from lightgbm import LGBMRegressor
    from sklearn.neural_network import MLPRegressor
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    all_rows = [*train_rows, *validation_rows]
    _, categories = TabularRegressor.fit_matrix(train_rows, features, [])
    encoder = TabularRegressor(None, list(features), [], categories)
    x_train, x_validation = encoder.matrix(train_rows), encoder.matrix(validation_rows)
    y_train = [float(row[target]) for row in train_rows]
    y_validation = [float(row[target]) for row in validation_rows]
    candidates: list[tuple[str, Any, dict[str, Any]]] = [
        ("lightgbm", LGBMRegressor(
            objective="regression", n_estimators=200, learning_rate=0.05,
            num_leaves=31, min_child_samples=1, monotone_constraints=list(monotonic),
            random_state=seed, verbosity=-1,
        ), {
            "objective": "regression", "n_estimators": 200, "learning_rate": 0.05,
            "num_leaves": 31, "min_child_samples": 1,
            "monotone_constraints": list(monotonic), "random_state": seed,
        }),
        ("mlp", make_pipeline(
            StandardScaler(),
            MLPRegressor(hidden_layer_sizes=(32, 16), activation="relu", solver="lbfgs",
                         max_iter=1000, random_state=seed),
        ), {
            "hidden_layer_sizes": [32, 16], "activation": "relu",
            "solver": "lbfgs", "max_iter": 1000, "random_state": seed,
        }),
    ]
    scores: dict[str, float] = {}
    fitted: dict[str, tuple[Any, dict[str, Any]]] = {}
    for name, estimator, params in candidates:
        estimator.fit(x_train, y_train)
        scores[name] = mean_absolute_error(y_validation, estimator.predict(x_validation))
        fitted[name] = (estimator, params)
    selected = min(scores, key=lambda name: (scores[name], name))
    estimator, selected_params = fitted[selected]
    estimator.fit(encoder.matrix(all_rows), [float(row[target]) for row in all_rows])
    model = TabularRegressor(
        estimator, list(features), [], categories, clip_min=0.0, clip_max=100.0,
    )
    params = {"algorithm": selected, **selected_params,
              "candidate_val_mae": {name: round(value, 6) for name, value in scores.items()}}
    metrics: dict[str, Any] = {
        "val_mae": scores[selected], "selected_algorithm": selected,
        "candidate_val_mae": {name: round(value, 6) for name, value in scores.items()},
    }
    return model, params, metrics


def save_training_result(
    *,
    out_dir: str | Path,
    model: Any,
    name: str,
    kind: str,
    version: str,
    features: list[str],
    metrics: Mapping[str, Any],
    manifest: Mapping[str, Any],
    params: Mapping[str, Any],
    commit: str,
    map_id: str | None = None,
    scaler: Mapping[str, Any] | None = None,
    threshold: float | None = None,
) -> dict[str, Any]:
    import joblib

    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, target / "model.joblib")
    card = create_model_card(
        name=name, kind=kind, version=version, features=features,
        metrics=metrics, dataset_version=str(manifest.get("version", "unknown")),
        dataset_sha256=str(manifest.get("sha256", "")), seeds=dataset_seeds(manifest),
        params=params, commit=commit, accepted=False, map_id=map_id,
        scaler=scaler, threshold=threshold,
    )
    save_model_card(target / "model_card.json", card)
    return card


def save_importance(
    path: str | Path,
    model: TabularRegressor,
    validation_rows: Sequence[Mapping[str, Any]],
    target: str,
    *,
    seed: int,
) -> None:
    """검증 데이터가 충분할 때 퍼뮤테이션 중요도를 CSV로 남긴다."""

    from sklearn.inspection import permutation_importance

    result = permutation_importance(
        model.estimator, model.matrix(validation_rows),
        [float(row[target]) for row in validation_rows],
        n_repeats=5, random_state=seed, scoring="neg_mean_absolute_error",
    )
    encoded_names: list[str] = []
    for feature in model.features:
        if feature in model.categorical:
            encoded_names.extend(f"{feature}={value}" for value in model.categories[feature])
        else:
            encoded_names.append(feature)
    with Path(path).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["feature", "importance_mean", "importance_std"])
        for feature, mean, std in sorted(
            zip(encoded_names, result.importances_mean, result.importances_std),
            key=lambda item: item[1], reverse=True,
        ):
            writer.writerow([feature, float(mean), float(std)])


def print_card(card: Mapping[str, Any]) -> None:
    print(json.dumps(card, ensure_ascii=False, indent=2, sort_keys=True))
