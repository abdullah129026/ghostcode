"""User config: [tool.ghostcode] in the analyzed repo's pyproject.toml.

The adoption layer Vulture has and GhostCode lacked: a team must be
able to silence a known false positive without forking. Keys:

    [tool.ghostcode]
    exclude = ["vendor/*", "generated/**"]   # path globs, never ghosts
    ignore_names = ["legacy_*"]              # symbol name globs
    min_confidence = 0.85                    # report filter / exit gate

Unknown keys and wrong types are errors, not silently ignored: a
typo'd key that does nothing is worse than a loud failure.
"""

import os
import tomllib

_KEYS = {"exclude", "ignore_names", "min_confidence"}


class ConfigError(ValueError):
    """pyproject.toml [tool.ghostcode] is present but invalid."""


def load_config(root):
    """Config dict from root/pyproject.toml; {} when absent."""
    path = os.path.join(root, "pyproject.toml") if root else None
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read pyproject.toml: {exc}") from exc
    section = data.get("tool", {}).get("ghostcode", {})
    if not isinstance(section, dict):
        raise ConfigError("[tool.ghostcode] must be a table")
    unknown = sorted(set(section) - _KEYS)
    if unknown:
        raise ConfigError(
            f"unknown [tool.ghostcode] key(s): {', '.join(unknown)} "
            f"(known: {', '.join(sorted(_KEYS))})")
    config = {}
    for key in ("exclude", "ignore_names"):
        value = section.get(key, [])
        if (not isinstance(value, list)
                or not all(isinstance(v, str) for v in value)):
            raise ConfigError(f"[tool.ghostcode] {key} must be a "
                              "list of strings")
        if value:
            config[key] = list(value)
    if "min_confidence" in section:
        value = section["min_confidence"]
        if (not isinstance(value, (int, float))
                or isinstance(value, bool) or not 0.0 <= value <= 1.0):
            raise ConfigError("[tool.ghostcode] min_confidence must "
                              "be a number between 0 and 1")
        config["min_confidence"] = float(value)
    return config
