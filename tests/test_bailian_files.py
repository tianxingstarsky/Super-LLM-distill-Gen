"""Bailian upload files, independent of source publication and the model server."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

from PIL import Image
import pytest

from lib.contexts.datasets.infrastructure import bailian_files
from lib.contexts.datasets.infrastructure.bailian_files import BailianFiles


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


def _asset(size=(9, 7), fmt="PNG", **kwargs):
    buffer = BytesIO()
    mode = "RGB" if fmt == "JPEG" else "RGBA"
    Image.new(mode, size, "red").save(buffer, format=fmt, **kwargs)
    raw = buffer.getvalue()
    return f"images/{sha256(raw).hexdigest()}.{fmt.lower()}", raw


def _sft(*images, answer="答\n案"):
    user = [{"image": Path(name).name} for name in images] + [{"text": "问题"}]
    messages = [{"role": "user", "content": user if images else "问题"},
                {"role": "assistant", "content": [{"text": answer}] if images else answer}]
    return {"kind": "vision" if images else "text", "record": {"messages": messages}, "images": list(images)}


def _line(item):
    return (json.dumps(item["record"], ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def test_all_kinds_have_separate_files_and_each_image_is_read_once_per_part(tmp_path):
    ref, raw = _asset()
    reads = []

    def read_image(name):
        reads.append(name)
        return raw

    text = _sft()
    vision, repeated = _sft(ref), _sft(ref, ref)
    dpo = {"kind": "dpo", "images": [], "record": {
        "messages": text["record"]["messages"][:1], "chosen": text["record"]["messages"][1],
        "rejected": {"role": "assistant", "content": "错"}}}
    cpt = {"kind": "cpt", "record": {"text": "纯文本"}, "images": []}
    tools = {"kind": "tools", "images": [], "record": {
        "tools": [{"type": "function", "function": {"name": "get_time"}}],
        "messages": [{"role": "user", "content": [{"text": "几点"}]},
                     {"role": "assistant", "content": [{"text": "十点"}]}]}}
    with BailianFiles(tmp_path, read_image) as writer:
        writer.add([text, vision, repeated])
        writer.add([vision])
        for item in (dpo, cpt, tools):
            writer.add([item])

    files = {part["name"]: part for part in writer.files}
    assert {path.name for path in tmp_path.iterdir()} == set(files) == {
        "text.jsonl", "dpo.jsonl", "cpt.jsonl", "vision.zip", "tools.zip"}
    for item in (text, dpo, cpt):
        name = item["kind"] + ".jsonl"
        assert (tmp_path / name).read_bytes() == _line(item)
        assert files[name] == {"kind": item["kind"], "name": name, "rows": 1, "images": 0, "resized": 0}
    assert reads == [ref]
    assert files["vision.zip"] == {"kind": "vision", "name": "vision.zip", "rows": 3, "images": 1, "resized": 0}
    with ZipFile(tmp_path / "vision.zip") as archive:
        assert sorted(archive.namelist()) == sorted(["data.jsonl", Path(ref).name])
        assert archive.read(Path(ref).name) == raw
        assert archive.read("data.jsonl") == _line(vision) + _line(repeated) + _line(vision)
    with ZipFile(tmp_path / "tools.zip") as archive:
        assert archive.namelist() == ["data.jsonl"]
        assert archive.read("data.jsonl") == _line(tools)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_only_large_export_copy_is_resized_with_original_format(tmp_path, fmt):
    kwargs = {}
    if fmt == "JPEG":
        exif = Image.Exif()
        exif[274] = 6  # Rotate the camera frame 90 degrees clockwise.
        kwargs["exif"] = exif
    ref, raw = _asset((1536, 768), fmt, **kwargs)
    small, original = _asset((8, 1024), fmt)
    source = {ref: raw, small: original}
    with BailianFiles(tmp_path, source.__getitem__) as writer:
        writer.add([_sft(small, ref, ref)])
    assert writer.files[0]["resized"] == 1
    assert writer.files[0]["images"] == 2
    with ZipFile(tmp_path / "vision.zip") as archive:
        assert archive.read(Path(small).name) == original
        with Image.open(BytesIO(archive.read(Path(ref).name))) as image:
            assert image.format == fmt
            assert image.size == ((512, 1024) if fmt == "JPEG" else (1024, 512))
    assert sha256(source[ref]).hexdigest() == Path(ref).stem


def test_rewrite_oversize_bytes_without_reducing_pixel_dimensions(tmp_path, monkeypatch):
    _, raw = _asset()
    padded = raw + bytes(512)
    ref = f"images/{sha256(padded).hexdigest()}.png"
    monkeypatch.setattr(bailian_files, "_IMAGE_BYTES", 256)
    with BailianFiles(tmp_path, {ref: padded}.__getitem__) as writer:
        writer.add([_sft(ref)])
    with ZipFile(tmp_path / "vision.zip") as archive:
        assert archive.read(Path(ref).name) == raw


def test_utf8_byte_limits_and_late_failure_leave_no_partial_projection(tmp_path, monkeypatch):
    first, second = _sft(answer="甲"), _sft(answer="乙")
    monkeypatch.setitem(bailian_files._LIMITS, "text", len(_line(first)))
    with BailianFiles(tmp_path, {}.__getitem__) as writer:
        writer.add([first])
        with pytest.raises(ValueError, match="bailian_record_too_large"):
            writer.add([first, _sft(answer="丙丁")])
        writer.add([second, first])
    assert [part["name"] for part in writer.files] == ["text.jsonl", "text-0002.jsonl", "text-0003.jsonl"]
    assert [(tmp_path / part["name"]).read_bytes() for part in writer.files] == [
        _line(first), _line(second), _line(first)]


def test_rotated_zips_reinclude_shared_images_and_count_headers(tmp_path, monkeypatch):
    ref, raw = _asset((2048, 128))
    row = _sft(ref)
    with BailianFiles(tmp_path / "reference", {ref: raw}.__getitem__) as writer:
        writer.add([row])
    size = (tmp_path / "reference" / "vision.zip").stat().st_size
    monkeypatch.setitem(bailian_files._LIMITS, "vision", size)
    with BailianFiles(tmp_path, {ref: raw}.__getitem__) as writer:
        writer.add([row, row])
        writer.add([row])
    assert [part["name"] for part in writer.files] == ["vision.zip", "vision-0002.zip", "vision-0003.zip"]
    for part in writer.files:
        assert part["rows"] == part["images"] == part["resized"] == 1
        path = tmp_path / part["name"]
        assert path.stat().st_size == size
        with ZipFile(path) as archive:
            assert archive.read("data.jsonl") == _line(row)
            assert archive.read(Path(ref).name)
    monkeypatch.setitem(bailian_files._LIMITS, "vision", size - 1)
    with BailianFiles(tmp_path / "too-small", {ref: raw}.__getitem__) as writer:
        with pytest.raises(ValueError, match="bailian_record_too_large"):
            writer.add([row])
    assert not writer.files


def test_bad_images_and_invalid_records_reject_entire_sample_before_write(tmp_path, monkeypatch):
    ref, raw = _asset((100, 100))
    _, jpeg = _asset(fmt="JPEG")
    source = {}
    with BailianFiles(tmp_path, source.__getitem__) as writer:
        for bad in (None, b"not an image", raw[:64], jpeg):
            if bad is not None:
                source[ref] = bad
            with pytest.raises(ValueError, match="bailian_invalid_image"):
                writer.add([_sft(), _sft(ref)])
        invalid = _sft(ref)
        invalid["images"] = []
        with pytest.raises(ValueError, match="bailian_image_binding_mismatch"):
            writer.add([_sft(), invalid])
        for item in (_sft("../unsafe.png"), _sft(answer=float("nan")), {"kind": "unknown"}):
            with pytest.raises(ValueError, match="bailian_invalid_projection"):
                writer.add([_sft(), item])
        source[ref] = raw
        monkeypatch.setattr(bailian_files, "_IMAGE_BYTES", 8)
        with pytest.raises(ValueError, match="bailian_image_too_large"):
            writer.add([_sft(), _sft(ref)])
    assert writer.files == []
    assert not list(tmp_path.iterdir())


def test_zip_member_limit_accounts_for_data_and_does_not_leave_unreferenced_images(tmp_path, monkeypatch):
    first, red = _asset()
    second, other = _asset((11, 11))
    monkeypatch.setattr(bailian_files, "ZIP_FILECOUNT_LIMIT", 2)
    with BailianFiles(tmp_path, {first: red, second: other}.__getitem__) as writer:
        writer.add([_sft(first)])
        with pytest.raises(ValueError, match="bailian_record_too_large"):
            writer.add([_sft(first), _sft(first, second)])
        writer.add([_sft(second)])
    assert len(writer.files) == 2
    for part, ref in zip(writer.files, (first, second)):
        with ZipFile(tmp_path / part["name"]) as archive:
            assert set(archive.namelist()) == {"data.jsonl", Path(ref).name}
            assert archive.read("data.jsonl") == _line(_sft(ref))


def test_animated_png_preserved_or_rejected_without_flattening(tmp_path, monkeypatch):
    buffer = BytesIO()
    frames = [Image.new("RGB", (9, 7), color) for color in ("blue", "green")]
    frames[0].save(buffer, "PNG", save_all=True, append_images=frames[1:])
    raw = buffer.getvalue()
    ref = f"images/{sha256(raw).hexdigest()}.png"
    with BailianFiles(tmp_path, {ref: raw}.__getitem__) as writer:
        writer.add([_sft(ref)])
    with ZipFile(tmp_path / "vision.zip") as archive:
        assert archive.read(Path(ref).name) == raw
    monkeypatch.setattr(bailian_files, "_EDGE", 8)
    with BailianFiles(tmp_path / "small", {ref: raw}.__getitem__) as writer:
        with pytest.raises(ValueError, match="bailian_invalid_image"):
            writer.add([_sft(ref)])
    assert not writer.files


def test_interruption_closes_all_streams_and_removes_temporary_data(tmp_path):
    ref, raw = _asset()
    with pytest.raises(RuntimeError, match="cancelled"):
        with BailianFiles(tmp_path, {ref: raw}.__getitem__) as writer:
            writer.add([_sft(), _sft(ref)])
            raise RuntimeError("cancelled")
    assert not writer.files
    assert {path.name for path in tmp_path.iterdir()} == {"text.jsonl", "vision.zip"}
    for path in tmp_path.iterdir():
        path.unlink()  # Staging cleanup also needs handles released on Windows.
