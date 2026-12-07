"""Load viewer configuration independently of the working directory."""

import os
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path

import yaml


APP_ROOT = Path(__file__).resolve().parent


def _absolute_path(value):
    path = Path(value).expanduser()
    return (APP_ROOT / path).resolve()


def _load_yaml(path, *, required=False):
    if not path.exists() and not required:
        return {}
    with path.open(encoding="utf-8") as stream:
        data = yaml.safe_load(stream)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected a YAML mapping in {path}")
    return data


def _deep_merge(base, override):
    merged = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _process_date_placeholders(value, today):
    formats = {
        "{DATE}": today.strftime("%Y_%m_%d"),
        "{DATE_TIME}": today.strftime("%Y_%m_%d_%H:%M:%S"),
        "{YEAR}": today.strftime("%Y"),
        "{MONTH}": today.strftime("%m"),
        "{DAY}": today.strftime("%d"),
    }
    if isinstance(value, str):
        for placeholder, replacement in formats.items():
            value = value.replace(placeholder, replacement)
        return value
    if isinstance(value, dict):
        return {key: _process_date_placeholders(item, today)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_process_date_placeholders(item, today) for item in value]
    return value


def load_config(environ=None):
    """Apply runtime environment overrides after base and overlay YAML."""
    env = os.environ if environ is None else environ

    def setting(name, default):
        if name not in env:
            return default
        value = env[name]
        if not value.strip():
            raise ValueError(f"{name} must not be empty")
        return value

    environment = setting("ENVIRONMENT", "dev").lower()
    if not re.fullmatch(r"[a-z0-9_-]+", environment):
        raise ValueError("ENVIRONMENT must contain only letters, digits, underscores or hyphens")

    directory = _absolute_path(setting("APP_CONFIG_DIR", APP_ROOT / "config"))
    base = _load_yaml(directory / "config.yml", required=True)
    overlay = _load_yaml(directory / f"{environment}.config.yml")
    defaults = base.get("default", {})
    if not isinstance(defaults, dict):
        raise ValueError("config.yml default must be a mapping")
    config = _process_date_placeholders(_deep_merge(defaults, overlay), datetime.now())

    frontend = config.get("frontend_dir", APP_ROOT.parent / "drone-image-manipulation" / "build")
    config["frontend_dir"] = str(_absolute_path(setting("APP_FRONTEND_DIR", frontend)))
    storage = config.get("storage_path", "~/ondemand/data/backend/storage")
    config["storage_path"] = str(_absolute_path(setting("APP_STORAGE_DIR", storage)))

    log_file = _absolute_path(config.get(
        "main_log_file", f"~/ondemand/data/backend/logs/{datetime.now():%Y_%m_%d}_main.log"
    ))
    if "APP_LOG_DIR" in env:
        log_file = _absolute_path(setting("APP_LOG_DIR", "")) / log_file.name
    config["main_log_file"] = str(log_file)

    database = config.setdefault("database_details", {})
    if not isinstance(database, dict):
        raise ValueError("database_details must be a mapping")
    for variable, key in (
        ("MONGODB_URI", "connection_string"),
        ("MONGODB_DATABASE", "database"),
        ("MONGODB_COLLECTION", "collection"),
    ):
        if variable in env:
            database[key] = setting(variable, "")

    return config


class Config:
    """Retain the original singleton interface for existing callers."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            instance = super().__new__(cls)
            instance._config = load_config()
            cls._instance = instance
        return cls._instance

    def get_config(self):
        return self._config

    def get(self, key, default=None):
        return self._config.get(key, default)


config = Config().get_config()
