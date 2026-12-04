from fms_server.policy_tuning import DEFAULT_WEIGHTS, PolicyTuner, candidate_score


def sample(actual_near=100.0, actual_far=10.0):
    return {
        "seed": 901,
        "candidates": [
            {"robot_id": "A-near-low", "distance_m": 0, "floors": 1, "battery": 50,
             "expected_wait_s": 0, "actual_duration_s": actual_near},
            {"robot_id": "Z-far-full", "distance_m": 10, "floors": 1, "battery": 100,
             "expected_wait_s": 0, "actual_duration_s": actual_far},
        ],
    }


def test_tuning_searches_grid_and_reduces_regret(tmp_path):
    tuner = PolicyTuner(tmp_path)

    result = tuner.tune([sample()], grid={
        "floor_penalty": [60], "battery_weight": [0, 0.5], "wait_weight": [1],
    })

    assert result["recommendation"]["battery_weight"] == 0.5
    assert result["baseline_mean_regret_s"] == 90.0
    assert result["mean_regret_s"] == 0.0 and result["improvement_s"] == 90.0


def test_applied_weights_persist_per_site(tmp_path):
    tuner = PolicyTuner(tmp_path)
    selected = {"floor_penalty": 90, "battery_weight": 0.4, "wait_weight": 1.5}

    assert tuner.apply("hq", selected) == selected
    assert PolicyTuner(tmp_path).get("hq") == selected
    assert PolicyTuner(tmp_path).get("other") == DEFAULT_WEIGHTS


def test_candidate_score_uses_floor_battery_and_wait_weights():
    value = candidate_score({
        "distance_m": 5, "floors": 2, "battery": 80,
        "expected_wait_s": 10, "actual_duration_s": 1, "robot_id": "R1",
    }, {"floor_penalty": 60, "battery_weight": 0.2, "wait_weight": 1.5})

    assert value == 5 + 60 + 4 + 9
