"""Configuration loader for wheel-pilot."""
import os
import yaml


_DEFAULT_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.yaml")


def load_config(path: str = None) -> dict:
    """Load config from YAML file."""
    config_path = path or _DEFAULT_CONFIG_PATH
    with open(config_path, "r") as f:
        cfg = yaml.safe_load(f)
    return cfg
