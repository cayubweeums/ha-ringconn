from conftest import load_module

stages_mod = load_module("sleep_stages")
classify = stages_mod.classify
hypnogram = stages_mod.hypnogram
CE = stages_mod.COUNTER_EPOCH


def ep(counter, hr=None, motion_slots=None):
    return {"counter": counter, "heart_rate": hr, "motion_slots": motion_slots}


# --- classify behaviour -------------------------------------------------------

def test_empty_input():
    assert classify([]) == []


def test_no_heart_rate_and_no_motion_is_light():
    assert classify([ep(0)]) == ["light"]


def test_one_label_per_epoch_and_all_known_stages():
    night = [ep(150 * i, hr=58, motion_slots=[1] * 5) for i in range(40)]
    out = classify(night)
    assert len(out) == len(night)
    assert set(out) <= set(stages_mod.STAGES)


def test_feature_rows_match_weight_width():
    night = [ep(150 * i, hr=60 + i, motion_slots=[1] * 5) for i in range(10)]
    rows = stages_mod.features(night)
    width = len(stages_mod.MODEL["layers"][0][0][0])
    assert all(len(row) == width for row in rows)


def test_early_high_hr_with_movement_is_awake():
    night = [ep(0, hr=105, motion_slots=[9] * 5)] + [
        ep(150 * i, hr=58, motion_slots=[1] * 5) for i in range(1, 40)
    ]
    assert classify(night)[0] == "awake"


# Hand-made model: light by default, deep while moving (feature 5), sticky stages.
def _column(index: int, value: float) -> tuple:
    return tuple(value if i == index else 0.0 for i in range(24))


HAND_MODEL = {
    "layers": (
        (
            (_column(0, 0.0), _column(0, 0.0), _column(5, 4.0), _column(0, 0.0)),
            (-9.0, 2.0, 0.0, -9.0),  # awake, light, deep, rem
        ),
    ),
    "divisor": (1.0,) * 4,
    "transitions": tuple(tuple(0.97 if a == b else 0.01 for b in range(4)) for a in range(4)),
}
STILL, MOVING = [1] * 5, [9] * 5


def test_smoothing_takes_neighbour_stage():
    # The middle epoch scores deep, but its neighbours (150 s apart) are light.
    epochs = [ep(0, motion_slots=STILL), ep(150, motion_slots=MOVING), ep(300, motion_slots=STILL)]
    assert classify(epochs, HAND_MODEL) == ["light", "light", "light"]


def test_no_smoothing_across_data_gap():
    # Neighbours 300 s away: not smoothed even though they match each other.
    epochs = [ep(0, motion_slots=STILL), ep(300, motion_slots=MOVING), ep(600, motion_slots=STILL)]
    assert classify(epochs, HAND_MODEL) == ["light", "deep", "light"]


# --- hypnogram --------------------------------------------------------------

def test_empty_input_hypnogram():
    out = hypnogram([])
    assert out["stages"] == []
    assert out["awake_min"] == 0.0 and out["rem_min"] == 0.0
    assert out["light_min"] == 0.0 and out["deep_min"] == 0.0


def test_touching_same_stage_epochs_merge():
    out = hypnogram([ep(0), ep(150)])
    assert len(out["stages"]) == 1
    seg = out["stages"][0]
    assert seg == {"stage": "light", "start": CE, "end": CE + 300}


def test_data_gap_leaves_two_segments():
    out = hypnogram([ep(0), ep(300)])
    assert len(out["stages"]) == 2
    assert out["stages"][0]["end"] < out["stages"][1]["start"]


def test_duplicate_counters_dropped():
    out = hypnogram([ep(0), ep(0, hr=105, motion_slots=[9] * 5), ep(150)])
    assert len(out["stages"]) == 1
    assert out["stages"][0]["end"] - out["stages"][0]["start"] == 300


def test_close_epochs_clamped_and_unsorted_input_sorted():
    out = hypnogram([ep(60, hr=58), ep(0)])
    segments = out["stages"]
    assert segments[0]["start"] == CE and segments[-1]["end"] == CE + 210
    assert sum(s["end"] - s["start"] for s in segments) == 210  # no overlap


def test_minute_totals_add_up():
    epochs = [ep(0), ep(150), ep(300), ep(450), ep(750)]
    out = hypnogram(epochs)
    total_seg_min = sum((s["end"] - s["start"]) for s in out["stages"]) / 60.0
    assert out["awake_min"] + out["rem_min"] + out["light_min"] + out["deep_min"] \
        == round(total_seg_min, 1) or abs(
            out["awake_min"] + out["rem_min"] + out["light_min"] + out["deep_min"]
            - total_seg_min) < 0.15
