"""Explicit machine-local binary asset location, never account/state discovery."""
import json
import os
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]


def resource_root(hint=CHECKOUT):
    hint = Path(hint).resolve()
    if hint != CHECKOUT:
        return hint
    if os.environ.get('MEMORY_RESOURCE_DIR'):
        return Path(os.environ['MEMORY_RESOURCE_DIR']).resolve()
    pointer = CHECKOUT/'assets.local.json'
    if pointer.is_file():
        value = json.loads(pointer.read_text(encoding='utf-8'))
        if value.get('format') != 1 or not Path(value['resourceDir']).is_absolute():
            raise ValueError('invalid local asset pointer')
        return Path(value['resourceDir']).resolve()
    return hint


def asset_path(path):
    path = Path(path).resolve()
    if path.is_relative_to(CHECKOUT):
        relative = path.relative_to(CHECKOUT)
        text = relative.as_posix()
        if text == 'models' or text.startswith('models/') or any(
            text == name or text.startswith(name+'/') for name in ('runtime/vendor','runtime/vendor313','runtime/python313')):
            return resource_root()/relative
    return path
