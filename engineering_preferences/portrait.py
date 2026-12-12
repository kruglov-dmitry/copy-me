"""Turn an optional reference photo into an illustrated profile avatar."""

import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4


STYLE = (
    "Redraw the person in the reference photo as an original cartoon portrait sprite "
    "for a classic 16-bit engineering RPG skillbook, preserving their recognizable "
    "facial features, skin tone, hairstyle, and glasses if present. Center the head "
    "and shoulders in a square with clear margins. Use intentional large pixel clusters, "
    "crisp stepped edges, warm brown outlines, cream highlights, and muted sage or amber "
    "accents. Make the face readable at 72 pixels. Use a simple solid dark warm-brown "
    "background. No lettering, frames, or other people. Redraw it as pixel art; do not "
    "just mosaic, blur, or shrink the photo."
)
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def optional_photo(path, avatar, enabled=True):
    if path is not None or avatar is not None or not enabled or not sys.stdin.isatty():
        return path
    try:
        print("Photo for pixel-art avatar (local path, Enter to skip): ", end="", file=sys.stderr, flush=True)
        value = input().strip()
    except EOFError:
        return None
    return Path(value).expanduser() if value else None


def openai_portrait(photo, model, timeout):
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise ValueError("OPENAI_API_KEY is missing")
    boundary = uuid4().hex
    fields = {"model": model, "prompt": STYLE, "output_format": "png", "size": "1024x1024"}
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields.items()
    ]
    content_type = MIME[photo.suffix.lower()]
    parts += [
        f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="portrait{photo.suffix.lower()}"\r\n'
        f'Content-Type: {content_type}\r\n\r\n'.encode(),
        photo.read_bytes(),
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    request = Request(
        "https://api.openai.com/v1/images/edits", data=b"".join(parts),
        headers={"Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except HTTPError as error:
        raise ValueError(f"OpenAI image editing returned HTTP {error.code}") from error
    except URLError as error:
        raise ValueError("OpenAI image editing could not be reached") from error
    return base64.b64decode(result["data"][0]["b64_json"], validate=True)


@contextmanager
def prepared_avatar(photo, avatar, generator=None):
    if photo is None:
        yield avatar
        return
    config = generator or {}
    photo = photo.expanduser().resolve()
    with TemporaryDirectory(prefix="copy-me-avatar-") as directory:
        output = Path(directory) / "avatar.png"
        try:
            if photo.suffix.lower() not in MIME or not photo.is_file():
                raise ValueError("provide a readable PNG, JPEG, or WebP photo")
            timeout = config.get("timeout_seconds", 180)
            command = config.get("command")
            if command:
                if not isinstance(command, list) or not all(isinstance(part, str) for part in command):
                    raise ValueError("avatar_generator.command must be a YAML list of arguments")
                result = subprocess.run(
                    [*command, str(photo), str(output)], input=STYLE,
                    text=True, capture_output=True, timeout=timeout,
                )
                if result.returncode:
                    raise ValueError(f"the avatar generator exited with status {result.returncode}")
            elif config.get("provider") == "openai":
                output.write_bytes(openai_portrait(photo, config.get("model", "gpt-image-2.6-flare"), timeout))
            else:
                raise ValueError("no avatar generator is configured in evidence.yml")
            with output.open("rb") as stream:
                header = stream.read(24)
            if len(header) != 24 or not header.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
                raise ValueError("the avatar generator did not return a PNG")
        except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as error:
            print(f"Using built-in portrait: {error}.", file=sys.stderr)
            yield None
        else:
            yield output
