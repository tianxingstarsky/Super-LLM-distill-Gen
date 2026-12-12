"""Freeze one local exercise image in the batch, without sending a path to the model."""
from base64 import b64encode
from io import BytesIO
from pathlib import Path


def local_file(directory, name):
    if not isinstance(name, str) or not name or Path(name).anchor or ":" in name:
        raise ValueError("Use an image path relative to the exercise file")
    root = directory.resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Missing image or image outside the exercise directory")
    return path


def freeze_image(directory, name):
    from PIL import Image

    raw = local_file(directory, name).read_bytes()
    with Image.open(BytesIO(raw), formats=("PNG", "JPEG")) as image:
        mime = Image.MIME[image.format]
        if getattr(image, "is_animated", False):
            raise ValueError("Use one still image per exercise")
        image.load()
    return f"data:{mime};base64," + b64encode(raw).decode("ascii")
