"""Stream each vibration recording once. Never mix bearings across partitions."""
from collections import defaultdict
from hashlib import file_digest
from pathlib import Path
from zipfile import ZipFile
import json

import numpy as np
import pandas as pd

# Predetermined holdouts, with both conditions represented in training and testing.
SPLIT = {"train": ["Bearing1_2", "Bearing1_3", "Bearing1_5", "Bearing2_1"],
         "validation": ["Bearing1_4"], "test": ["Bearing1_1", "Bearing2_2"]}
NAMES = [axis + "_" + name for axis in ("horizontal", "vertical")
         for name in ("rms", "peak", "kurtosis", "diff_rms")]


def summarize(signals):
    x = signals.astype("float64")
    x -= x.mean(axis=0)
    power = np.mean(x*x, axis=0)
    return np.stack([np.sqrt(power), np.max(np.abs(x), axis=0),
                     np.mean((x*x)**2, axis=0) / np.maximum(power**2, 1e-20),
                     np.sqrt(np.mean(np.diff(x, axis=0)**2, axis=0))], axis=1).ravel()


def prepare(source="data/raw/xjtu.zip", output="data/cache/xjtu.npz"):
    groups = defaultdict(dict)
    raw, features, records, ids, targets = [], [], [], [], []
    allowed = {b for part in SPLIT.values() for b in part}
    files = {}
    with ZipFile(source) as archive:
        for name in archive.namelist():
            p = Path(name)
            if p.suffix.lower() == ".csv" and p.stem.isdigit():
                group = groups[p.parent.name]
                index = int(p.stem)
                if index in group:
                    raise ValueError(f"Duplicate recording: {name}")
                group[index] = name
        if not allowed.issubset(groups):
            raise ValueError("Missing required bearings")
        for bearing, samples in sorted(groups.items()):
            intact = sorted(samples) == list(range(1, len(samples) + 1))
            files[bearing] = dict(count=len(samples), last=max(samples), contiguous=intact)
            if bearing not in allowed:
                continue
            if not intact:
                raise ValueError(f"Incomplete bearing: {bearing}")
            for number, name in sorted(samples.items()):
                with archive.open(name) as csv:
                    data = pd.read_csv(csv, dtype=np.float32)
                if list(data) != ["Horizontal_vibration_signals", "Vertical_vibration_signals"]:
                    raise ValueError(f"Channel mismatch: {name}")
                signal = data.to_numpy()
                if signal.shape != (32768, 2) or not np.isfinite(signal).all():
                    raise ValueError(f"Invalid recording: {name}")
                # Eight evenly spaced blocks; each block retains contiguous, two-axis samples.
                blocks = signal.reshape(8, 4096, 2)[:, :1024].transpose(0, 2, 1)
                raw.append(blocks)
                features.append(summarize(signal))
                records.append(number)
                ids.append(bearing)
                targets.append(number > (4 * len(samples)) // 5)
            print(bearing, len(samples), flush=True)
    with open(source, "rb") as stream:
        checksum = file_digest(stream, "sha256").hexdigest()
    out = Path(output)
    out.parent.mkdir(exist_ok=True, parents=True)
    np.savez(out, signals=raw, features=features, record=records, bearing=ids, late=targets,
             source=json.dumps(dict(sha256=checksum, files=files)))


if __name__ == "__main__":
    prepare()
