"""Download two open PSG-labelled wearable datasets as per-30 s summaries.

- Walch et al. 2019, Apple Watch + lab polysomnography, 31 subjects, 1 night.
  https://physionet.org/content/sleep-accel/1.0.0/  (ODC-By)
- BIDSleep (Song et al.), Apple Watch + Dreem EEG headband with expert review,
  47 subjects, 3-7 home nights. https://physionet.org/content/bidsleep-dataset/1.0.1/
  (ODC-By)

Each night is cached as {"subject", "labels", "heart", "motion"}; raw
accelerometry is never kept. PhysioNet caps each connection at ~40 KB/s, so
downloads run in parallel.
"""

from __future__ import annotations

import concurrent.futures
import http.client
import datetime
import io
import json
import re
import struct
import time
import urllib.request
import zipfile
import zlib
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

WALCH = "https://physionet.org/files/sleep-accel/1.0.0"
BIDSLEEP_ZIP = "https://physionet.org/content/bidsleep-dataset/get-zip/1.0.1/"
NIGHTS_PER_SUBJECT = 2
THREADS = 20
# Source sleep codes -> 0 awake, 1 light, 2 deep, 3 REM. Others are unscored.
WALCH_LABELS = {0: 0, 1: 1, 2: 1, 3: 2, 4: 2, 5: 3}
BIDSLEEP_LABELS = {0: 0, 1: 1, 2: 1, 3: 2, 4: 3}


def _fetch(url: str, start: int | None = None, size: int | None = None) -> bytes:
    chunk = 2_000_000  # long transfers get cut off, so ask for big files in pieces
    if size is not None and size > chunk:
        end = start + size
        return b"".join(
            _fetch(url, at, min(chunk, end - at)) for at in range(start, end, chunk)
        )
    headers = {} if start is None else {"Range": f"bytes={start}-{start + size - 1}"}
    for attempt in range(8):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=120) as response:
                data = response.read()
            if size is None or len(data) == size:
                return data
        except (OSError, http.client.HTTPException):  # 502s and cut-off reads
            if attempt == 7:
                raise
        time.sleep(5 * (attempt + 1))
    raise OSError(f"short read from {url}")


def _summarise(subject: str, labels: dict, times, bpm, accel) -> dict:
    """Reduce one night to per-30 s labels, mean HR and accel magnitude spread."""
    heart: dict[int, list] = {}
    for when, rate in zip(times, bpm):
        heart.setdefault(int(when // 30), []).append(float(rate))
    accel = accel[accel[:, 0] >= 0]
    slot = (accel[:, 0] // 30).astype(int)
    magnitude = np.linalg.norm(accel[:, 1:4], axis=1)
    order = np.argsort(slot, kind="stable")
    slot, magnitude = slot[order], magnitude[order]
    keys, starts = np.unique(slot, return_index=True)
    return {
        "subject": subject,
        "labels": labels,
        "heart": {k: float(np.mean(v)) for k, v in heart.items()},
        "motion": {int(k): float(np.std(v)) for k, v in zip(keys, np.split(magnitude, starts[1:]))},
    }


def _walch_night(cache: Path, sid: str) -> None:
    path = cache / f"walch-{sid}.json"
    if path.exists():
        return
    labels = {}
    for line in _fetch(f"{WALCH}/labels/{sid}_labeled_sleep.txt").decode().split("\n"):
        parts = line.split()
        if parts and int(float(parts[1])) in WALCH_LABELS:
            labels[int(float(parts[0]) // 30)] = WALCH_LABELS[int(float(parts[1]))]
    text = _fetch(f"{WALCH}/heart_rate/{sid}_heartrate.txt").decode()
    pairs = [line.split(",") for line in text.split("\n") if "," in line]
    accel = np.loadtxt(io.BytesIO(_fetch(f"{WALCH}/motion/{sid}_acceleration.txt")))
    night = _summarise(f"walch-{sid}", labels, [float(a) for a, _ in pairs], [b for _, b in pairs], accel)
    path.write_text(json.dumps(night))


class _HttpFile(io.RawIOBase):
    """Just enough of a seekable file for zipfile to read the central directory."""

    def __init__(self, url: str) -> None:
        self.url, self.pos = url, 0
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=120) as r:
            self.size = int(r.headers["Content-Length"])

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = offset + (0, self.pos, self.size)[whence]
        return self.pos

    def read(self, size: int = -1) -> bytes:
        size = self.size - self.pos if size < 0 else min(size, self.size - self.pos)
        data = _fetch(self.url, self.pos, size) if size else b""
        self.pos += len(data)
        return data


def _member(info: zipfile.ZipInfo) -> bytes:
    """Fetch and inflate one zip member with its own range requests."""
    header = _fetch(BIDSLEEP_ZIP, info.header_offset, 30)
    name_len, extra_len = struct.unpack("<HH", header[26:30])
    start = info.header_offset + 30 + name_len + extra_len
    data = _fetch(BIDSLEEP_ZIP, start, info.compress_size)
    return zlib.decompress(data, -15) if info.compress_type == zipfile.ZIP_DEFLATED else data


def _bidsleep_night(cache: Path, key: tuple, files: dict) -> None:
    import scipy.io

    subject, number = key
    path = cache / f"bidsleep-{subject}-{number}.json"
    if path.exists():
        return
    mat = scipy.io.loadmat(io.BytesIO(_member(files["labels.mat"])), squeeze_me=True)
    started = datetime.datetime.strptime(str(mat["recStart"]), "%Y-%m-%d %H:%M:%S")
    start = started.replace(tzinfo=ZoneInfo("America/New_York")).timestamp()
    labels = {
        i: BIDSLEEP_LABELS[int(v)] for i, v in enumerate(mat["expert_label"]) if int(v) in BIDSLEEP_LABELS
    }
    heart = np.loadtxt(io.BytesIO(_member(files["hr.csv"])), delimiter=",", ndmin=2)
    accel = np.loadtxt(io.BytesIO(_member(files["motion.csv"])), delimiter=",", skiprows=1)
    accel[:, 0] -= start
    heart = heart[heart[:, 0] >= start]
    night = _summarise(f"bidsleep-{subject}", labels, heart[:, 0] - start, heart[:, 1], accel)
    path.write_text(json.dumps(night))


def download(cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    listing = _fetch(f"{WALCH}/labels/").decode()
    jobs = [
        (f"walch {sid}", _walch_night, (cache, sid))
        for sid in sorted(set(re.findall(r'href="(\d+)_labeled_sleep\.txt"', listing)))
    ]
    nights: dict[tuple, dict] = {}
    with zipfile.ZipFile(_HttpFile(BIDSLEEP_ZIP)) as archive:
        for info in archive.infolist():
            found = re.search(r"(Bidslab\d+)/(\d+)/(motion\.csv|hr\.csv|labels\.mat)$", info.filename)
            if found:
                nights.setdefault((found[1], int(found[2])), {})[found[3]] = info
    complete = {k: v for k, v in nights.items() if len(v) == 3}
    picked = []
    for subject in {s for s, _ in complete}:
        own = sorted(n for s, n in complete if s == subject)[:NIGHTS_PER_SUBJECT]
        picked += [(rank, subject, number) for rank, number in enumerate(own)]
    # Every subject's first night before anyone's second, so a partial run is usable.
    jobs += [
        (f"bidsleep {s}/{n}", _bidsleep_night, (cache, (s, n), complete[s, n]))
        for _, s, n in sorted(picked)
    ]
    with concurrent.futures.ThreadPoolExecutor(THREADS) as pool:
        running = {pool.submit(fn, *args): name for name, fn, args in jobs}
        for done, future in enumerate(concurrent.futures.as_completed(running), 1):
            error = future.exception()
            print(f"{done}/{len(running)} {running[future]} {error or 'ok'}", flush=True)


# BIDSleep's label clock runs ahead of its watch clock: movement matches the
# "awake" labels best when labels are moved this many 30 s slots earlier. The
# other dataset peaks at zero shift.
BIDSLEEP_LABEL_SHIFT = -3


def load(cache: Path) -> list[dict]:
    nights = [json.loads(p.read_text()) for p in sorted(cache.glob("*-*.json"))]
    for night in nights:
        if night["subject"].startswith("bidsleep"):
            night["labels"] = {
                str(int(k) + BIDSLEEP_LABEL_SHIFT): v for k, v in night["labels"].items()
            }
    return nights


if __name__ == "__main__":
    import sys

    download(Path(sys.argv[1]))
