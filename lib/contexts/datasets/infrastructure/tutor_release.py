"""Stage a local, portable split with relative image references and a separate audit ledger."""
from base64 import b64decode
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ..application.tutor_release import release_examples


def _line(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


def write_inspection_sheet(rows, path):
    """Publish only after the full stream has replayed, without overwriting prior decisions."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as staging:
        draft = Path(staging) / "inspection.jsonl"
        with draft.open("x", encoding="utf-8", newline="\n") as stream:
            for row in rows:
                stream.write(_line(row))
        path.hardlink_to(draft)


def _decisions(path):
    decisions = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        key = item["case_id"], item["fingerprint"]
        if key in decisions:
            raise ValueError(f"Duplicate decision for {key}")
        decisions[key] = item
    return decisions


def _save_image(root, url):
    header, encoded = url.split(",", 1)
    ext = {"data:image/png;base64": ".png", "data:image/jpeg;base64": ".jpg"}.get(header)
    if not ext:
        raise ValueError("Unsupported training image")
    raw = b64decode(encoded, validate=True)
    path = root / "images" / (sha256(raw).hexdigest() + ext)
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(raw)
    return path.relative_to(root).as_posix()


def write_tutor_dataset(deliveries, decisions, output):
    output = Path(output)
    if output.exists():
        raise FileExistsError("Use a new directory for each dataset release")
    output.parent.mkdir(parents=True, exist_ok=True)
    counts = {"train": 0, "evaluation": 0, "hold": 0}
    with TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp) / "release"
        root.mkdir()
        examples = release_examples(deliveries, _decisions(decisions), lambda url: _save_image(root, url))
        with ((root / "train.jsonl").open("w", encoding="utf-8", newline="\n") as train,
              (root / "evaluation.jsonl").open("w", encoding="utf-8", newline="\n") as evaluation,
              (root / "audit.jsonl").open("w", encoding="utf-8", newline="\n") as audit):
            for entry, row in examples:
                split = entry["split"]
                if row:
                    counts[split] += 1
                    entry["line"] = counts[split]
                    payload = _line(row)
                    entry["row_sha256"] = sha256(payload.encode()).hexdigest()
                    (train if split == "train" else evaluation).write(payload)
                else:
                    counts["hold"] += 1
                audit.write(_line(entry))
        (root / "manifest.json").write_text(
            _line({"format": "tutor-release/1", "counts": counts}), encoding="utf-8")
        root.rename(output)
    return counts
