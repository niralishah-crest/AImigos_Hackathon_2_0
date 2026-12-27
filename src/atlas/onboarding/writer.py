"""Saves config/onboarded.yaml: checked first, then replaced in one step."""

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

import yaml

from atlas.config import ONBOARDED_FILE, AtlasConfig, OnboardedConfig, load_config, merge_products
from atlas.onboarding import OnboardingError

HEADER = (
    "# Written by the Sources page and merged over sources.yaml and products.yaml.\n"
    "# Safe to review, edit or revert by hand; comments are lost at the next addition.\n\n"
)


def merge_onboarded(current: OnboardedConfig, addition: OnboardedConfig) -> OnboardedConfig:
    extend = {name: list(values) for name, values in current.extend_sources.items()}
    for name, values in addition.extend_sources.items():
        extend[name] = list(dict.fromkeys([*extend.get(name, []), *values]))
    links = {name: dict(units) for name, units in current.links.items()}
    for name, units in addition.links.items():
        links.setdefault(name, {}).update(units)
    return OnboardedConfig(
        products=merge_products(current.products, addition.products),
        extend_sources=extend,
        links=links,
        sources=[*current.sources, *addition.sources],
    )


def reload_config(config: AtlasConfig, fresh: AtlasConfig) -> None:
    """Update the object the API and the agent already hold."""
    config.sources, config.products, config.links = fresh.sources, fresh.products, fresh.links
    config.base_products = fresh.base_products


def _write(path: Path, content: bytes) -> None:
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".onboarded-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(content)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def save_onboarded(config: AtlasConfig, onboarded: OnboardedConfig) -> Callable[[], None]:
    """Save, apply to the running configuration, and return a function that undoes both."""
    if config.config_dir is None:
        raise OnboardingError("This server has no configuration directory to save to.")
    try:
        fresh = load_config(config.config_dir, config.data_dir, onboarded)
    except ValueError as error:
        raise OnboardingError(f"The addition does not fit the configuration: {error}") from error

    path = config.config_dir / ONBOARDED_FILE
    before = path.read_bytes() if path.exists() else None
    previous = config.model_copy()
    data = onboarded.model_dump(mode="json", exclude_defaults=True)
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    try:
        _write(path, (HEADER + body).encode("utf-8"))
    except OSError as error:
        raise OnboardingError(f"config/{ONBOARDED_FILE} could not be written: {error}") from error
    reload_config(config, fresh)

    def undo() -> None:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            _write(path, before)
        reload_config(config, previous)

    return undo
