from conftest import load_module

stages_mod = load_module("sleep_stages")
classify = stages_mod.classify
hypnogram = stages_mod.hypnogram
CE = stages_mod.COUNTER_EPOCH


def ep(counter, hr=None, hrv=None, motion=None):
    return {"counter": counter, "heart_rate": hr, "hrv_rmssd": hrv, "motion": motion}


# --- classify rules ---------------------------------------------------------

def test_awake_when_motion_high():
    assert classify([ep(0, motion=25)]) == ["awake"]


def test_light_when_restless_but_not_awake():
    assert classify([ep(0, hr=None, motion=10)]) == ["light"]


def test_light_when_hr_none():
    assert classify([ep(0, motion=0)]) == ["light"]


def test_deep_rule_and_rem_onset():
    # hrs [40, 80]: p30=52, p70=68. First epoch deep (hr<=p30, hrv None);
    # second has hr>=p70 but counter-first < REM_ONSET_S -> light.
    assert classify([ep(0, hr=40), ep(600, hr=80)]) == ["deep", "light"]
    # past REM onset the high-hr epoch becomes rem
    assert classify([ep(0, hr=40), ep(4200, hr=80)]) == ["deep", "rem"]


def test_deep_requires_hrv_at_or_above_median():
    epochs = [ep(0, hr=40, hrv=35), ep(150, hr=90, hrv=30)]
    # median hrv 32.5; deep epoch has hrv 35 >= median -> deep
    assert classify(epochs)[0] == "deep"


def test_flat_hr_all_light():
    epochs = [ep(0, hr=60), ep(150, hr=60), ep(300, hr=60)]
    assert classify(epochs) == ["light", "light", "light"]


# --- smoothing --------------------------------------------------------------

def test_smoothing_takes_neighbour_stage():
    # Middle epoch would be deep, but its true neighbours (150 s apart) are light.
    epochs = [ep(0, motion=10), ep(150, hr=40), ep(300, motion=10), ep(900, hr=80)]
    assert classify(epochs) == ["light", "light", "light", "light"]


def test_awake_never_overwritten():
    epochs = [ep(0, motion=10), ep(150, motion=25), ep(300, motion=10)]
    assert classify(epochs) == ["light", "awake", "light"]


def test_no_smoothing_across_data_gap():
    # Neighbours 300 s away: not smoothed even though they match each other.
    epochs = [ep(0), ep(150, hr=40), ep(450), ep(600, hr=90)]
    assert classify(epochs)[1] == "deep"


# --- hypnogram --------------------------------------------------------------

def test_empty_input():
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
    out = hypnogram([ep(0, motion=5), ep(0, motion=25), ep(150, motion=5)])
    assert len(out["stages"]) == 1
    assert out["stages"][0]["end"] - out["stages"][0]["start"] == 300


def test_close_epochs_clamped_and_unsorted_input_sorted():
    out = hypnogram([ep(60, motion=25), ep(0, motion=5)])
    segs = out["stages"]
    assert [(s["start"], s["end"]) for s in segs] == [(CE, CE + 60), (CE + 60, CE + 210)]


def test_minute_totals_add_up():
    epochs = [ep(0), ep(150), ep(300, motion=25), ep(450), ep(750)]
    out = hypnogram(epochs)
    total_seg_min = sum((s["end"] - s["start"]) for s in out["stages"]) / 60.0
    assert out["awake_min"] + out["rem_min"] + out["light_min"] + out["deep_min"] \
        == round(total_seg_min, 1) or abs(
            out["awake_min"] + out["rem_min"] + out["light_min"] + out["deep_min"]
            - total_seg_min) < 0.15