"""A0 private settings. Loading a profile never authorizes a model call."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True,
                              hide_input_in_errors=True)


class Profile(Strict):
    provider: Literal["local", "cloud"]
    alias: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")
    version: str = Field(min_length=1, max_length=96)
    context: int = Field(ge=256, le=131072)
    output: int = Field(ge=1, le=4096)
    timeout_seconds: int = Field(ge=1, le=120)
    concurrency: int = Field(default=1, ge=1, le=1)
    capability: Literal["explain"] = "explain"


class Settings(Strict):
    local: Profile | None = None
    cloud: Profile | None = None
    cloud_key: SecretStr | None = Field(default=None, exclude=True, repr=False)
    issues: tuple[str, ...] = ()

    def diagnostics(self):
        return {"local": bool(self.local), "cloud": bool(self.cloud and self.cloud_key),
                "issues": self.issues}


class OllamaPins(Strict):
    """Complete Ollama manifests, distinct from GGUF file hashes."""
    version: Literal["0.40.22"]
    primary: str = Field(pattern=r"^493f0aba6905[0-9a-f]{52}$")
    backup: str = Field(pattern=r"^0cbee2a37a79[0-9a-f]{52}$")


def load_ollama(directory: Path, *, enable_local=False) -> OllamaPins | None:
    """Read only the separate lab manifest. The trial remains opt-in."""
    if enable_local is not True:
        return None
    try:
        return OllamaPins.model_validate(_read_profile(directory, "ollama-trial"))
    except (OSError, ValueError, RecursionError):
        return None


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _read_profile(directory: Path, name: str):
    path = directory / (name + ".json")
    if (not directory.is_absolute() or directory.is_symlink() or path.is_symlink()
            or not path.is_file() or path.stat().st_size > 8192):
        raise ValueError("invalid profile path or size")
    return json.loads(path.read_text(encoding="utf8"), object_pairs_hook=unique)


def load_settings(directory: Path, *, enable_local=False, enable_cloud=False):
    """Files live in an operator-owned directory, separate from releases and web assets."""
    active = {}
    issues = []
    for name, enabled in (("local", enable_local), ("cloud", enable_cloud)):
        if enabled is not True:
            continue
        try:
            profile = Profile.model_validate(_read_profile(directory, name))
            if profile.provider != name or profile.output >= profile.context:
                raise ValueError
            if name == "cloud":
                keyfile = directory / "cloud.key"
                if keyfile.is_symlink() or not keyfile.is_file() or keyfile.stat().st_size > 4096:
                    raise ValueError
                key = keyfile.read_text(encoding="utf8").strip()
                if not key or any(c.isspace() for c in key):
                    raise ValueError
                active["cloud_key"] = SecretStr(key)
            active[name] = profile
        except (OSError, ValueError, RecursionError):
            issues.append(name + "_unavailable")
    return Settings(**active, issues=tuple(issues))
