from dataclasses import dataclass


@dataclass(frozen=True)
class CommandDefinition:
    """A command or separator entry in the launcher catalog."""

    title: str
    description: str = ""
    command: str = ""
    is_separator: bool = False
    confirm: bool = False
    background: bool = False


@dataclass(frozen=True)
class CommandCatalog:
    """Loaded launcher configuration."""

    commands: tuple[CommandDefinition, ...]
    shell: str = "auto"
