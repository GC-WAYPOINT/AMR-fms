"""AI-1 혼잡 예측용 실제 LSTM/T-GCN 시계열 모델.

운영 스냅샷의 숫자 특징만 사용한다. LSTM은 같은 존의 최근 표본을,
T-GCN은 한 맵의 모든 존을 시간별 그래프 스냅샷으로 묶어 학습한다.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

import numpy as np
import torch
from torch import nn

from ai.modeling import ModelingError, mean_absolute_error


TEMPORAL_FEATURES = [
    "entries_1m", "entries_3m", "queue_len", "queue_len_dir",
    "reserved_ahead", "avg_pass_s", "occupied", "occ_elapsed_s",
    "eta_to_wait_s", "order_density", "moving_robots", "floor_cap",
]


@dataclass(frozen=True)
class TemporalResult:
    model: nn.Module
    example: torch.Tensor
    actual: list[float]
    predicted: list[float]
    baseline: list[float]
    params: dict[str, Any]
    nodes: list[str]


def _number(row: Mapping[str, Any], name: str) -> float:
    try:
        value = float(row[name])
    except (KeyError, TypeError, ValueError) as exc:
        raise ModelingError(f"시계열 특징 {name} 값이 없습니다") from exc
    if not math.isfinite(value):
        raise ModelingError(f"시계열 특징 {name} 값은 유한해야 합니다")
    return value


def _vector(row: Mapping[str, Any]) -> list[float]:
    return [_number(row, name) for name in TEMPORAL_FEATURES]


def _time(row: Mapping[str, Any], index: int) -> float:
    value = row.get("t_assign", index)
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ModelingError("t_assign 값이 숫자가 아닙니다") from exc
    if not math.isfinite(result):
        raise ModelingError("t_assign 값은 유한해야 합니다")
    return result


def zone_sequences(rows: Sequence[Mapping[str, Any]], window: int = 15):
    """같은 운행·맵·존·방향의 최근 ``window``개 표본을 만든다."""
    if window < 2:
        raise ModelingError("시계열 window는 2 이상이어야 합니다")
    groups: dict[tuple[str, str, str, str], list[tuple[float, Mapping[str, Any]]]] = {}
    for index, row in enumerate(rows):
        key = (
            str(row.get("run_id", "")), str(row.get("map_id", "")),
            str(row.get("zone_id", "")), str(row.get("direction", "")),
        )
        groups.setdefault(key, []).append((_time(row, index), row))
    matrix, actual, baseline = [], [], []
    for items in groups.values():
        items.sort(key=lambda item: item[0])
        for end in range(window - 1, len(items)):
            chunk = [row for _, row in items[end - window + 1:end + 1]]
            current = chunk[-1]
            matrix.append([_vector(row) for row in chunk])
            actual.append(_number(current, "wait_s"))
            baseline.append(
                (_number(current, "queue_len") + _number(current, "reserved_ahead"))
                * _number(current, "avg_pass_s")
            )
    if not matrix:
        raise ModelingError(f"LSTM 학습에는 그룹별 최소 {window}개 표본이 필요합니다")
    return np.asarray(matrix, dtype=np.float32), actual, baseline


class LSTMWaitModel(nn.Module):
    def __init__(self, x_mean, x_std, y_mean: float, y_std: float, hidden: int = 32):
        super().__init__()
        self.register_buffer("x_mean", torch.as_tensor(x_mean, dtype=torch.float32))
        self.register_buffer("x_std", torch.as_tensor(x_std, dtype=torch.float32))
        self.register_buffer("y_mean", torch.tensor(float(y_mean), dtype=torch.float32))
        self.register_buffer("y_std", torch.tensor(float(y_std), dtype=torch.float32))
        self.lstm = nn.LSTM(len(TEMPORAL_FEATURES), hidden, batch_first=True)
        self.head = nn.Linear(hidden, 1)

    def forward(self, values):
        scaled = (values - self.x_mean) / self.x_std
        encoded, _ = self.lstm(scaled)
        normalized = self.head(encoded[:, -1]).squeeze(-1)
        return torch.clamp(normalized * self.y_std + self.y_mean, min=0.0)


def _fit(
    model: nn.Module,
    train_x: torch.Tensor,
    train_y: torch.Tensor,
    val_x: torch.Tensor,
    val_y: torch.Tensor,
    *,
    epochs: int,
    patience: int,
    learning_rate: float,
) -> tuple[nn.Module, int]:
    optimizer = torch.optim.Adam(model.parameters(), lr=learning_rate)
    loss_fn = nn.L1Loss()
    best_loss = float("inf")
    best_state = None
    stale = 0
    completed = 0
    for epoch in range(epochs):
        model.train()
        optimizer.zero_grad()
        loss = loss_fn(model(train_x), train_y)
        loss.backward()
        optimizer.step()
        model.eval()
        with torch.no_grad():
            val_loss = float(loss_fn(model(val_x), val_y))
        completed = epoch + 1
        if val_loss + 1e-8 < best_loss:
            best_loss = val_loss
            best_state = {name: value.detach().clone() for name, value in model.state_dict().items()}
            stale = 0
        else:
            stale += 1
            if stale >= patience:
                break
    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()
    return model, completed


def train_lstm(
    train_rows: Sequence[Mapping[str, Any]],
    validation_rows: Sequence[Mapping[str, Any]],
    *,
    window: int = 15,
    hidden: int = 32,
    epochs: int = 50,
    patience: int = 5,
    learning_rate: float = 1e-3,
    seed: int = 0,
) -> TemporalResult:
    torch.manual_seed(seed)
    np.random.seed(seed)
    torch.set_num_threads(1)
    train_x_np, train_actual, _ = zone_sequences(train_rows, window)
    val_x_np, val_actual, val_baseline = zone_sequences(validation_rows, window)
    x_mean = train_x_np.mean(axis=(0, 1))
    x_std = np.maximum(train_x_np.std(axis=(0, 1)), 1e-6)
    y_mean = float(np.mean(train_actual))
    y_std = max(float(np.std(train_actual)), 1e-6)
    model = LSTMWaitModel(x_mean, x_std, y_mean, y_std, hidden)
    model, completed = _fit(
        model,
        torch.from_numpy(train_x_np), torch.tensor(train_actual, dtype=torch.float32),
        torch.from_numpy(val_x_np), torch.tensor(val_actual, dtype=torch.float32),
        epochs=epochs, patience=patience, learning_rate=learning_rate,
    )
    with torch.no_grad():
        predicted = [float(value) for value in model(torch.from_numpy(val_x_np))]
    params = {
        "algorithm": "lstm", "window": window, "hidden": hidden, "layers": 1,
        "dropout": 0.0, "optimizer": "adam", "learning_rate": learning_rate,
        "epochs": epochs, "completed_epochs": completed, "patience": patience,
        "seed": seed,
    }
    return TemporalResult(
        model, torch.from_numpy(val_x_np[:1]), val_actual, predicted,
        val_baseline, params, [],
    )


def graph_sequences(rows: Sequence[Mapping[str, Any]], window: int = 15):
    """맵의 존들을 노드로 보고 최근 ``window``개 그래프 스냅샷을 만든다."""
    if window < 2:
        raise ModelingError("시계열 window는 2 이상이어야 합니다")
    nodes = sorted({str(row.get("zone_id", "")) for row in rows})
    if not nodes or any(not node for node in nodes):
        raise ModelingError("T-GCN 학습에는 zone_id가 필요합니다")
    node_index = {node: index for index, node in enumerate(nodes)}
    groups: dict[tuple[str, str], list[tuple[float, Mapping[str, Any]]]] = {}
    for index, row in enumerate(rows):
        key = (str(row.get("run_id", "")), str(row.get("map_id", "")))
        groups.setdefault(key, []).append((_time(row, index), row))
    matrix, targets, target_nodes, baseline = [], [], [], []
    for items in groups.values():
        items.sort(key=lambda item: item[0])
        latest = np.zeros((len(nodes), len(TEMPORAL_FEATURES)), dtype=np.float32)
        seen: set[str] = set()
        snapshots: list[np.ndarray] = []
        for _, row in items:
            node = str(row.get("zone_id", ""))
            latest[node_index[node]] = np.asarray(_vector(row), dtype=np.float32)
            seen.add(node)
            if len(seen) < len(nodes):
                continue
            snapshots.append(latest.copy())
            if len(snapshots) < window:
                continue
            matrix.append(snapshots[-window:])
            targets.append(_number(row, "wait_s"))
            target_nodes.append(node_index[node])
            baseline.append(
                (_number(row, "queue_len") + _number(row, "reserved_ahead"))
                * _number(row, "avg_pass_s")
            )
    if not matrix:
        raise ModelingError(f"T-GCN 학습에는 모든 존 관측 뒤 최소 {window}개 스냅샷이 필요합니다")
    adjacency = np.eye(len(nodes), dtype=np.float32)
    has_explicit_edge = False
    for row in rows:
        source = str(row.get("zone_id", ""))
        neighbors = row.get("neighbors")
        if not isinstance(neighbors, (list, tuple)):
            continue
        for neighbor in neighbors:
            target = str(neighbor)
            if source in node_index and target in node_index:
                adjacency[node_index[source], node_index[target]] = 1.0
                adjacency[node_index[target], node_index[source]] = 1.0
                has_explicit_edge = True
    if not has_explicit_edge:
        adjacency[:] = 1.0
    adjacency /= np.maximum(adjacency.sum(axis=1, keepdims=True), 1.0)
    return (
        np.asarray(matrix, dtype=np.float32), targets,
        np.asarray(target_nodes, dtype=np.int64), baseline, nodes, adjacency,
    )


class TGCNCell(nn.Module):
    """그래프 컨볼루션을 GRU의 세 게이트 안에 넣은 T-GCN 셀."""

    def __init__(self, input_size: int, hidden: int, adjacency):
        super().__init__()
        self.hidden = hidden
        self.register_buffer("adjacency", torch.as_tensor(adjacency, dtype=torch.float32))
        self.update = nn.Linear(input_size + hidden, hidden)
        self.reset = nn.Linear(input_size + hidden, hidden)
        self.candidate = nn.Linear(input_size + hidden, hidden)

    def _graph(self, values):
        return torch.einsum("ij,bjf->bif", self.adjacency, values)

    def forward(self, values, state):
        joined = self._graph(torch.cat((values, state), dim=-1))
        update = torch.sigmoid(self.update(joined))
        reset = torch.sigmoid(self.reset(joined))
        candidate_input = self._graph(torch.cat((values, reset * state), dim=-1))
        candidate = torch.tanh(self.candidate(candidate_input))
        return update * state + (1.0 - update) * candidate


class TGCNWaitModel(nn.Module):
    def __init__(self, x_mean, x_std, y_mean: float, y_std: float, adjacency, hidden: int = 32):
        super().__init__()
        self.register_buffer("x_mean", torch.as_tensor(x_mean, dtype=torch.float32))
        self.register_buffer("x_std", torch.as_tensor(x_std, dtype=torch.float32))
        self.register_buffer("y_mean", torch.tensor(float(y_mean), dtype=torch.float32))
        self.register_buffer("y_std", torch.tensor(float(y_std), dtype=torch.float32))
        self.cell = TGCNCell(len(TEMPORAL_FEATURES), hidden, adjacency)
        self.head = nn.Linear(hidden, 1)

    def forward(self, values):
        scaled = (values - self.x_mean) / self.x_std
        state = torch.zeros(
            values.shape[0], values.shape[2], self.cell.hidden,
            dtype=values.dtype, device=values.device,
        )
        for step in range(values.shape[1]):
            state = self.cell(scaled[:, step], state)
        normalized = self.head(state).squeeze(-1)
        return torch.clamp(normalized * self.y_std + self.y_mean, min=0.0)


def _fit_graph(
    model: nn.Module,
    train_x: torch.Tensor,
    train_nodes: torch.Tensor,
    train_y: torch.Tensor,
    val_x: torch.Tensor,
    val_nodes: torch.Tensor,
    val_y: torch.Tensor,
    *,
    epochs: int,
    patience: int,
    learning_rate: float,
) -> tuple[nn.Module, int]:
    optimizer = torch.optim.Adam(model.parameters(), lr=learning_rate)
    loss_fn = nn.L1Loss()
    best_loss = float("inf")
    best_state = None
    stale = 0
    completed = 0
    for epoch in range(epochs):
        model.train()
        optimizer.zero_grad()
        predictions = model(train_x).gather(1, train_nodes[:, None]).squeeze(1)
        loss = loss_fn(predictions, train_y)
        loss.backward()
        optimizer.step()
        model.eval()
        with torch.no_grad():
            val_predictions = model(val_x).gather(1, val_nodes[:, None]).squeeze(1)
            val_loss = float(loss_fn(val_predictions, val_y))
        completed = epoch + 1
        if val_loss + 1e-8 < best_loss:
            best_loss = val_loss
            best_state = {name: value.detach().clone() for name, value in model.state_dict().items()}
            stale = 0
        else:
            stale += 1
            if stale >= patience:
                break
    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()
    return model, completed


def train_tgcn(
    train_rows: Sequence[Mapping[str, Any]],
    validation_rows: Sequence[Mapping[str, Any]],
    *,
    window: int = 15,
    hidden: int = 32,
    epochs: int = 50,
    patience: int = 5,
    learning_rate: float = 1e-3,
    seed: int = 0,
) -> TemporalResult:
    torch.manual_seed(seed)
    np.random.seed(seed)
    torch.set_num_threads(1)
    train_x_np, train_actual, train_nodes, _, nodes, adjacency = graph_sequences(train_rows, window)
    val_x_np, val_actual, val_nodes, val_baseline, val_node_names, _ = graph_sequences(validation_rows, window)
    if nodes != val_node_names:
        raise ModelingError("train과 val의 T-GCN 존 목록이 다릅니다")
    x_mean = train_x_np.mean(axis=(0, 1, 2))
    x_std = np.maximum(train_x_np.std(axis=(0, 1, 2)), 1e-6)
    y_mean = float(np.mean(train_actual))
    y_std = max(float(np.std(train_actual)), 1e-6)
    model = TGCNWaitModel(x_mean, x_std, y_mean, y_std, adjacency, hidden)
    model, completed = _fit_graph(
        model,
        torch.from_numpy(train_x_np), torch.from_numpy(train_nodes),
        torch.tensor(train_actual, dtype=torch.float32),
        torch.from_numpy(val_x_np), torch.from_numpy(val_nodes),
        torch.tensor(val_actual, dtype=torch.float32),
        epochs=epochs, patience=patience, learning_rate=learning_rate,
    )
    with torch.no_grad():
        all_predictions = model(torch.from_numpy(val_x_np))
        predicted = [
            float(all_predictions[index, node])
            for index, node in enumerate(val_nodes)
        ]
    params = {
        "algorithm": "tgcn", "window": window, "hidden": hidden,
        "graph_nodes": nodes, "adjacency": adjacency.tolist(),
        "optimizer": "adam", "learning_rate": learning_rate,
        "epochs": epochs, "completed_epochs": completed, "patience": patience,
        "seed": seed,
    }
    return TemporalResult(
        model, torch.from_numpy(val_x_np[:1]), val_actual, predicted,
        val_baseline, params, nodes,
    )


def temporal_metrics(result: TemporalResult) -> dict[str, float]:
    mae = mean_absolute_error(result.actual, result.predicted)
    baseline = mean_absolute_error(result.actual, result.baseline)
    return {
        "val_mae": mae,
        "val_baseline_mae": baseline,
        "val_improvement": 1.0 - mae / baseline if baseline else 0.0,
    }
