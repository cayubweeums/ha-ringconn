"""Choose, test and fit the sleep-stage model; writes sleep_weights.py.

Data: the two open datasets described in sleep_data.py, scored by lab
polysomnography or an EEG headband. Features and inference come from the
integration itself, so training and runtime cannot drift.

A fifth of the people are set aside first and play no part in choosing the
model. The rest are split into folds by person to compare candidates.

Usage: python tools/train_sleep_model.py CACHE_DIR   (needs numpy)
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import numpy as np

import sleep_data

# A 30 s slot counts as moving when the acceleration magnitude varies this much (g).
MOVE_STD_G = 0.015
CLASSES = ("awake", "light", "deep", "rem")
FOLDS = 5
SEED = 7
# Columns of features() the first model used.
BASIC = list(range(11))
# Class weight = (class share) ** -balance. Unweighted fits call most epochs light.
BALANCE = (0.0, 0.4, 0.75)
HIDDEN = (0, 12, 32)
# Smoothing: how far to undo the class shares, and how much to trust the order
# in which stages follow each other (0 turns it off).
ALPHA = (0.0, 0.25, 0.5)
TAU = (0.0, 0.3, 0.6, 1.0)
PACKAGE = Path(__file__).resolve().parent.parent / "custom_components" / "ringconn"


def _load_stages():
    parent = types.ModuleType("rc")
    parent.__path__ = [str(PACKAGE)]
    sys.modules["rc"] = parent
    spec = importlib.util.spec_from_file_location("rc.sleep_stages", PACKAGE / "sleep_stages.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _epochs(night: dict) -> tuple[list[dict], np.ndarray]:
    """Regroup 30 s summaries into ring-shaped 150 s epochs with one label each."""
    labels = {int(k): v for k, v in night["labels"].items()}
    heart = {int(k): v for k, v in night["heart"].items()}
    motion = {int(k): v for k, v in night["motion"].items()}
    epochs, truth = [], []
    for first in range(0, max(labels) + 1, 5):
        slots = range(first, first + 5)
        votes = [labels[s] for s in slots if s in labels]
        if len(votes) < 3:
            continue
        bpm = [heart[s] for s in slots if s in heart]
        epochs.append(
            {
                "counter": first * 30,
                "heart_rate": float(np.mean(bpm)) if bpm else None,
                "moving": sum(motion.get(s, 0.0) > MOVE_STD_G for s in slots) / 5,
            }
        )
        truth.append(max(set(votes), key=votes.count))
    return epochs, np.array(truth)


class Night:
    def __init__(self, stages, raw: dict) -> None:
        self.subject = raw["subject"]
        self.source = self.subject.split("-")[0]
        self.epochs, self.truth = _epochs(raw)
        self.x = np.array(stages.features(self.epochs))
        self.counters = [e["counter"] for e in self.epochs]


def fit(nights: list, columns: list, hidden: int, balance: float, steps: int = 700) -> tuple:
    """Softmax, or one ReLU layer then softmax. Returns layers for raw features."""
    x = np.concatenate([n.x[:, columns] for n in nights])
    y = np.concatenate([n.truth for n in nights])
    mean, std = x.mean(0), x.std(0) + 1e-6
    x = (x - mean) / std
    rng = np.random.default_rng(SEED)
    sizes = [x.shape[1], *([hidden] if hidden else []), len(CLASSES)]
    params = []
    for inputs, outputs in zip(sizes, sizes[1:]):
        params += [rng.normal(0, 1 / np.sqrt(inputs), (inputs, outputs)), np.zeros(outputs)]
    onehot = np.eye(len(CLASSES))[y]
    sample = (np.bincount(y, minlength=len(CLASSES)) / len(y))[y] ** -balance
    sample /= sample.mean()
    first = [np.zeros_like(p) for p in params]
    second = [np.zeros_like(p) for p in params]
    decay = 3e-3 if hidden else 1e-3
    for step in range(1, steps + 1):
        inner = np.maximum(x @ params[0] + params[1], 0) if hidden else x
        z = inner @ params[-2] + params[-1]
        p = np.exp(z - z.max(1, keepdims=True))
        p /= p.sum(1, keepdims=True)
        delta = (p - onehot) * sample[:, None] / len(x)
        grads = [inner.T @ delta + decay * params[-2], delta.sum(0)]
        if hidden:
            back = (delta @ params[-2].T) * (inner > 0)
            grads = [x.T @ back + decay * params[0], back.sum(0), *grads]
        for i, grad in enumerate(grads):
            first[i] = 0.9 * first[i] + 0.1 * grad
            second[i] = 0.99 * second[i] + 0.01 * grad**2
            params[i] -= 0.02 * (first[i] / (1 - 0.9**step)) / (np.sqrt(second[i] / (1 - 0.99**step)) + 1e-8)
    # Fold the standardisation into the first layer, over all feature columns.
    weights = np.zeros((nights[0].x.shape[1], params[0].shape[1]))
    weights[columns] = params[0] / std[:, None]
    bias = params[1] - mean @ (params[0] / std[:, None])
    layers = [(weights, bias)] + ([(params[2], params[3])] if hidden else [])
    return tuple(layers)


def probabilities(night: Night, layers: tuple) -> np.ndarray:
    values = night.x
    for number, (weights, bias) in enumerate(layers, 1):
        values = values @ weights + bias
        if number < len(layers):
            values = np.maximum(values, 0)
    values = np.exp(values - values.max(1, keepdims=True))
    return values / values.sum(1, keepdims=True)


def smoothing(nights: list, alpha: float, tau: float) -> tuple[list, tuple]:
    """Divisor and transition matrix for classify(), from training labels only."""
    truth = np.concatenate([n.truth for n in nights])
    share = np.bincount(truth, minlength=len(CLASSES)) / len(truth)
    counts = np.ones((len(CLASSES), len(CLASSES)))
    for night in nights:
        for a, b, gap in zip(night.truth, night.truth[1:], np.diff(night.counters)):
            if gap == 150:
                counts[a, b] += 1
    transitions = (counts / counts.sum(1, keepdims=True)) ** tau
    transitions /= transitions.sum(1, keepdims=True)
    return (share**alpha).tolist(), tuple(map(tuple, transitions.tolist()))


def decode(stages, night: Night, probs: np.ndarray, divisor: list, transitions: tuple) -> np.ndarray:
    emissions = (probs / np.array(divisor)).tolist()
    smoothed = stages._smooth(emissions, night.counters, transitions)
    return np.array([p.index(max(p)) for p in smoothed])


def scores(truth: np.ndarray, pred: np.ndarray) -> dict:
    accuracy = (truth == pred).mean()
    chance = sum((truth == c).mean() * (pred == c).mean() for c in range(len(CLASSES)))
    asleep, said = truth != 0, pred != 0
    return {
        "acc": accuracy,
        "kappa": (accuracy - chance) / (1 - chance),
        "sleep/wake": (asleep == said).mean(),
        "wake-found": (~said[~asleep]).mean(),
        **{name: (pred[truth == c] == c).mean() for c, name in enumerate(CLASSES)},
    }


def show(name: str, truth: np.ndarray, pred: np.ndarray) -> None:
    print(f"{name:52s}" + " ".join(f"{k}={v:.3f}" for k, v in scores(truth, pred).items()), flush=True)


def main() -> None:
    stages = _load_stages()
    nights = [Night(stages, raw) for raw in sleep_data.load(Path(sys.argv[1]))]
    nights = [n for n in nights if len(n.epochs) > 40]
    rng = np.random.default_rng(SEED)
    held, fold = set(), {}
    for source in ("walch", "bidsleep"):
        people = sorted({n.subject for n in nights if n.source == source})
        rng.shuffle(people)
        cut = len(people) // 5
        held.update(people[:cut])
        fold.update({p: i % FOLDS for i, p in enumerate(people[cut:])})
    dev = [n for n in nights if n.subject not in held]
    test = [n for n in nights if n.subject in held]
    print(f"nights: {len(dev)} to choose with, {len(test)} held out ({len(held)} people)")

    best = None
    sets = {"basic": BASIC, "full": list(range(dev[0].x.shape[1]))}
    for label, columns in sets.items():
        for hidden in HIDDEN:
            for balance in BALANCE:
                probs = {}
                for k in range(FOLDS):
                    layers = fit([n for n in dev if fold[n.subject] != k], columns, hidden, balance)
                    for i, night in enumerate(dev):
                        if fold[night.subject] == k:
                            probs[i] = probabilities(night, layers)
                truth = np.concatenate([n.truth for n in dev])
                for alpha in ALPHA:
                    for tau in TAU:
                        # Transition counts barely move between folds, so share them.
                        divisor, transitions = smoothing(dev, alpha, tau)
                        pred = np.concatenate(
                            [decode(stages, n, probs[i], divisor, transitions) for i, n in enumerate(dev)]
                        )
                        result = scores(truth, pred)
                        # Kappa first; accuracy breaks near ties.
                        key = result["kappa"] + 0.25 * result["acc"]
                        if best is None or key > best[0]:
                            best = (key, label, columns, hidden, balance, alpha, tau)
                        if alpha == 0.0 and tau in (0.0, 0.6):
                            show(f"cv {label} hidden={hidden} balance={balance} tau={tau}", truth, pred)
    _, label, columns, hidden, balance, alpha, tau = best
    print(f"CHOSEN features={label} hidden={hidden} balance={balance} alpha={alpha} tau={tau}")

    def evaluate(name: str, train: list, check: list, settings: tuple) -> None:
        cols, width, bal, a, t = settings
        layers = fit(train, cols, width, bal)
        divisor, transitions = smoothing(train, a, t)
        pred = [decode(stages, n, probabilities(n, layers), divisor, transitions) for n in check]
        for source in ("walch", "bidsleep", None):
            picked = [i for i, n in enumerate(check) if source in (None, n.source)]
            if picked:
                show(
                    f"{name} on {source or 'all'}",
                    np.concatenate([check[i].truth for i in picked]),
                    np.concatenate([pred[i] for i in picked]),
                )

    chosen = (columns, hidden, balance, alpha, tau)
    print("\n== held-out people (never used to choose) ==")
    truth = np.concatenate([n.truth for n in test])
    show("always light", truth, np.ones_like(truth))
    evaluate("first model", [n for n in dev if n.source == "walch"], test, (BASIC, 0, 0.75, 0.0, 0.0))
    evaluate("chosen, both datasets", dev, test, chosen)
    print("\n== does one dataset carry over to the other? ==")
    for source, other in (("walch", "bidsleep"), ("bidsleep", "walch")):
        evaluate(
            f"trained on {source}",
            [n for n in dev if n.source == source],
            [n for n in test if n.source == other],
            chosen,
        )

    layers = fit(nights, columns, hidden, balance, steps=900)
    divisor, transitions = smoothing(nights, alpha, tau)

    def literal(value) -> str:
        if isinstance(value, (list, tuple, np.ndarray)):
            return "(" + ", ".join(literal(v) for v in value) + ",)"
        return f"{float(value):.5g}"

    # classify() takes one weight column per output.
    rows = ",\n        ".join(f"({literal(w.T)}, {literal(b)})" for w, b in layers)
    (PACKAGE / "sleep_weights.py").write_text(
        '"""Fitted by tools/train_sleep_model.py. Do not edit by hand."""\n\n'
        "MODEL = {\n"
        f'    "layers": (\n        {rows},\n    ),\n'
        f'    "divisor": {literal(divisor)},\n'
        f'    "transitions": {literal(transitions)},\n'
        "}\n"
    )
    print("wrote sleep_weights.py")


if __name__ == "__main__":
    main()
