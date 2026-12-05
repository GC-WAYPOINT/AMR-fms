"""AI-3 연속 창 점검 후보 알림."""
from __future__ import annotations

from types import SimpleNamespace

from fms_server.ai_adapter import AnomalyResult
from fms_server.anomaly_monitor import AnomalyMonitor


class Fleet:
    def __init__(self):
        self.state = SimpleNamespace(
            pose=SimpleNamespace(x=0.0, y=0.0), velocity=0.0,
            battery=SimpleNamespace(charge=80.0), localization_score=1.0,
            node_states=[SimpleNamespace(released=True)], sub_state=None,
        )

    def all(self):
        return [SimpleNamespace(robot_id="AMR-001", state=self.state)]


class Registry:
    def assignment_for(self, robot_id):
        return SimpleNamespace(site_id="site-1")


class AI:
    def anomaly_score(self, windows):
        return AnomalyResult(1.0, (("disp_m_t-0", 0.9),), "ai", "anomaly/v1", 0.2)


class Alerts:
    def __init__(self):
        self.opened = {}

    def open(self, rule, key, message, **data):
        self.opened.setdefault(key, (rule, message, data))

    def resolve(self, key):
        self.opened.pop(key, None)


def test_three_consecutive_scores_open_anomaly_candidate():
    now = [0.0]
    alerts = Alerts()
    monitor = AnomalyMonitor(Fleet(), Registry(), AI(), alerts, clock=lambda: now[0])

    for _ in range(4):
        now[0] += 1
        monitor.tick()

    rule, _, data = alerts.opened["anomaly:AMR-001"]
    assert rule == "anomaly" and data["source"] == "ai"
    assert data["reasons"] == [("disp_m_t-0", 0.9)]
