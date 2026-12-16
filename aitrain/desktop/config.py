import os
import sys
import tomllib
from pathlib import Path

from .net import normalize_url


def client_config_path():
    override = os.environ.get("AITRAIN_CLIENT_CONFIG")
    if override:
        return Path(override).expanduser()
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable)
        if sys.platform == "darwin" and executable.parents[2].suffix == ".app":
            return executable.parents[3] / "client.toml"
        return executable.parent / "client.toml"
    return Path(__file__).resolve().parents[2] / "client.toml"


def load_connection(path):
    with path.open("rb") as handle:
        settings = tomllib.load(handle)["connection"]
    address = normalize_url(settings["url"])
    token = settings["token"].strip()
    if not token or not token.isascii() or any(character.isspace() for character in token):
        raise ValueError("访问令牌格式无效")
    return address, token
