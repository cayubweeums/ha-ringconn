# How sleep stages are estimated

These are estimates from a ring, not medical measurements. Trust total sleep
time more than any single stage.

## Model

A small neural network (24 inputs, 12 hidden units) picks awake, light, deep or
REM for each 150 s ring epoch, from heart rate (level, variability and trend,
normalised per night), movement over several window lengths, and time into the
night. A smoothing pass over each unbroken stretch then uses how often one stage
follows another. The code is in `custom_components/ringconn/sleep_stages.py`;
the fitted numbers are in `sleep_weights.py`.

## Training data

Both are open wrist-wearable datasets from PhysioNet, licensed under the
[Open Data Commons Attribution License v1.0](https://physionet.org/content/sleep-accel/view-license/1.0.0/).

- [Walch et al. 2019](https://physionet.org/content/sleep-accel/1.0.0/): 31
  adults, Apple Watch, one night each in a sleep lab with polysomnography.
  Sleep, 42(12). https://doi.org/10.1093/sleep/zsz180
- [BIDSleep](https://physionet.org/content/bidsleep-dataset/1.0.1/) (Song et
  al.): 47 adults, Apple Watch and a Dreem EEG headband with expert review, at
  home. Two nights per person are used.
- Goldberger, A. et al. (2000). *PhysioBank, PhysioToolkit, and PhysioNet.*
  Circulation, 101(23).

BIDSleep's labels run about 90 s ahead of its watch data (movement matches the
"awake" labels best after moving them that far), so they are shifted on load.

Refit with `python tools/train_sleep_model.py CACHE_DIR` (needs numpy), after
downloading with `python tools/sleep_data.py CACHE_DIR`.

## Measured accuracy

15 people (24 nights) were set aside and never used to choose the model. The
middle column is the earlier, simpler model's design refitted and scored on the
same people.

| Measure | This model | Earlier design | Always "light" |
| --- | --- | --- | --- |
| 4-stage accuracy | 59% | 54% | 46% |
| Cohen's kappa (agreement beyond chance) | 0.40 | 0.33 | 0.00 |
| Sleep or wake correct | 91% | 88% | 88% |
| Awake epochs found | 45% | 60% | 0% |
| Light epochs found | 65% | 58% | 100% |
| Deep epochs found | 55% | 54% | 0% |
| REM epochs found | 59% | 44% | 0% |

Kappa of 0.40 is moderate agreement at best. This model is better overall and at
REM, and worse at catching awake time.

## Limits

- **Not validated on this ring.** The model learned from wrist data. The ring's
  motion counts are mapped onto "moving or not" by an uncalibrated threshold.
- **Over half of awake time is read as sleep**, so time asleep is likely high.
- HRV and skin temperature improve staging in the literature
  ([Altini & Kinnunen, 2021](https://doi.org/10.3390/s21134302)) but the training
  data has neither, so the model does not use them.
- Staging uses the whole night's heart-rate range and looks ahead in time, so
  stages for a night in progress can change as more data arrives.
