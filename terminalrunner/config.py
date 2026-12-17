import os
from pathlib import Path
import sys
import tempfile

import yaml

from .models import CommandCatalog, CommandDefinition

ALLOWED_TOP_LEVEL_FIELDS = {"shell", "commands"}
ALLOWED_ENTRY_FIELDS = {"title", "description", "command", "confirm", "background"}
BUNDLED_CONFIG_PATH = Path(__file__).with_name("commands.yaml")


class ConfigurationError(ValueError):
    """The command catalog cannot be used."""


def default_config_path() -> Path:
    configured_path = os.environ.get("TERMINALRUNNER_CONFIG")
    if configured_path:
        return Path(configured_path)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "commands.yaml"
    current_directory_config = Path.cwd() / "commands.yaml"
    if current_directory_config.is_file():
        return current_directory_config
    return BUNDLED_CONFIG_PATH


def example_config_text() -> str:
    return BUNDLED_CONFIG_PATH.read_text(encoding="utf-8")


def load_catalog(path: Path) -> CommandCatalog:
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ConfigurationError(
            f"Unable to read configuration {path}: {error}"
        ) from error
    except UnicodeError as error:
        raise ConfigurationError(f"Invalid YAML in {path}: {error}") from error
    return parse_catalog_text(content, source=path)


def parse_catalog_text(
    content: str, source: Path | str = "<config>"
) -> CommandCatalog:
    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as error:
        raise ConfigurationError(f"Invalid YAML in {source}: {error}") from error

    if not isinstance(data, dict):
        raise ConfigurationError(
            "Configuration must contain a non-empty commands list."
        )
    _reject_unknown_fields(data, ALLOWED_TOP_LEVEL_FIELDS, "Configuration")
    shell = _parse_shell(data)
    entries = _parse_command_entries(data)
    commands = tuple(
        _parse_entry(entry, index) for index, entry in enumerate(entries, start=1)
    )
    return CommandCatalog(commands=commands, shell=shell)


def save_config_text(path: Path, content: str) -> None:
    temporary_path: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as config_file:
            temporary_path = Path(config_file.name)
            config_file.write(content)
        os.replace(temporary_path, path)
    except OSError as error:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise ConfigurationError(
            f"Unable to save configuration {path}: {error}"
        ) from error


def _reject_unknown_fields(
    mapping: dict[object, object],
    allowed_fields: set[str],
    context: str,
) -> None:
    unknown_fields = mapping.keys() - allowed_fields
    if unknown_fields:
        names = ", ".join(str(field) for field in sorted(unknown_fields, key=str))
        raise ConfigurationError(f"{context} has unknown fields: {names}")


def _parse_shell(data: dict[object, object]) -> str:
    if "shell" not in data:
        return "auto"
    shell = data["shell"]
    if not isinstance(shell, str) or not shell.strip():
        raise ConfigurationError("shell must be a non-empty string.")
    return shell.strip()


def _parse_command_entries(data: dict[object, object]) -> list[object]:
    entries = data.get("commands")
    if not isinstance(entries, list) or not entries:
        raise ConfigurationError(
            "Configuration must contain a non-empty commands list."
        )
    return entries


def _parse_entry(entry: object, index: int) -> CommandDefinition:
    if not isinstance(entry, dict):
        raise ConfigurationError(f"Command #{index} must be a YAML object.")
    _reject_unknown_fields(entry, ALLOWED_ENTRY_FIELDS, f"Command #{index}")

    title = entry.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ConfigurationError(f"Command #{index} is missing fields: title")

    if "command" not in entry:
        if set(entry) != {"title"}:
            raise ConfigurationError(
                f"Separator '{title}' must contain only a title."
            )
        return CommandDefinition(title=title, is_separator=True)

    description = _parse_description(entry.get("description", ""), title)
    command = entry.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ConfigurationError(
            f"command for '{title}' must be a non-empty string."
        )
    confirm = _parse_bool_field(entry.get("confirm", False), "confirm", title)
    background = _parse_bool_field(
        entry.get("background", False), "background", title
    )
    return CommandDefinition(
        title=title,
        description=description,
        command=command,
        confirm=confirm,
        background=background,
    )


def _parse_description(description: object, title: str) -> str:
    if description is None:
        return ""
    if not isinstance(description, str):
        raise ConfigurationError(
            f"description for command '{title}' must be a string."
        )
    return description


def _parse_bool_field(value: object, field_name: str, title: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigurationError(
            f"{field_name} for command '{title}' must be a boolean."
        )
    return value
