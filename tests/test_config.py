from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from terminalrunner.config import (
    ConfigurationError,
    default_config_path,
    load_catalog,
    parse_catalog_text,
    save_config_text,
)


class CommandConfigurationTests(unittest.TestCase):
    def test_frozen_application_uses_config_next_to_executable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "TerminalRunner.exe"
            with (
                patch.dict("os.environ", {}, clear=True),
                patch("terminalrunner.config.sys.frozen", True, create=True),
                patch("terminalrunner.config.sys.executable", str(executable)),
            ):
                path = default_config_path()

            self.assertEqual(path, Path(directory).resolve() / "commands.yaml")

    def test_environment_config_has_priority(self) -> None:
        with patch.dict(
            "os.environ", {"TERMINALRUNNER_CONFIG": "custom.yaml"}, clear=True
        ):
            self.assertEqual(default_config_path(), Path("custom.yaml"))

    def test_current_directory_config_overrides_packaged_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.touch()
            with (
                patch.dict("os.environ", {}, clear=True),
                patch("terminalrunner.config.Path.cwd", return_value=Path(directory)),
            ):
                self.assertEqual(default_config_path(), path)

    def test_uses_packaged_catalog_when_no_external_config_exists(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.dict("os.environ", {}, clear=True),
                patch("terminalrunner.config.Path.cwd", return_value=Path(directory)),
            ):
                path = default_config_path()

        self.assertEqual(
            path, Path(__file__).parents[1] / "terminalrunner" / "commands.yaml"
        )

    def test_loads_catalog_with_default_auto_shell(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - title: Hello
    description: Print a greeting
    command: echo hello
""",
                encoding="utf-8",
            )

            catalog = load_catalog(path)

        self.assertEqual(catalog.shell, "auto")
        self.assertEqual(len(catalog.commands), 1)
        self.assertEqual(catalog.commands[0].title, "Hello")
        self.assertEqual(catalog.commands[0].description, "Print a greeting")
        self.assertEqual(catalog.commands[0].command, "echo hello")
        self.assertFalse(catalog.commands[0].is_separator)

    def test_loads_custom_shell_setting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """shell: pwsh
commands:
  - title: Hello
    command: Write-Host hello
""",
                encoding="utf-8",
            )

            catalog = load_catalog(path)

        self.assertEqual(catalog.shell, "pwsh")

    def test_rejects_empty_or_non_string_shell(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """shell: "   "
commands:
  - title: Hello
    command: echo hello
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                ConfigurationError, "shell must be a non-empty string"
            ):
                load_catalog(path)

    def test_rejects_unknown_top_level_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """shel: pwsh
commands:
  - title: Hello
    command: echo hello
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                ConfigurationError, "Configuration has unknown fields: shel"
            ):
                load_catalog(path)

    def test_preserves_quotes_and_special_characters_in_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - title: Search
    command: 'py -c "print(''Status: ok #1'')"'
""",
                encoding="utf-8",
            )

            catalog = load_catalog(path)

        self.assertEqual(
            catalog.commands[0].command,
            'py -c "print(\'Status: ok #1\')"',
        )

    def test_allows_missing_and_empty_description(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - title: Missing description
    command: echo 1
  - title: Empty description
    description:
    command: echo 2
""",
                encoding="utf-8",
            )

            catalog = load_catalog(path)

        self.assertEqual(catalog.commands[0].description, "")
        self.assertEqual(catalog.commands[1].description, "")

    def test_loads_title_only_entry_as_separator(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - title: Build tools
""",
                encoding="utf-8",
            )

            catalog = load_catalog(path)

        self.assertTrue(catalog.commands[0].is_separator)
        self.assertEqual(catalog.commands[0].command, "")

    def test_rejects_command_without_title(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - command: echo hello
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                ConfigurationError, "Command #1 is missing fields: title"
            ):
                load_catalog(path)

    def test_rejects_non_string_or_empty_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - title: Invalid
    command: "   "
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                ConfigurationError, "command for 'Invalid' must be a non-empty string"
            ):
                load_catalog(path)

    def test_rejects_unknown_entry_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - title: Legacy
    ignore_errors: true
    command: echo hello
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                ConfigurationError, "unknown fields: ignore_errors"
            ):
                load_catalog(path)

    def test_rejects_non_string_unknown_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - title: Invalid command
    1: value
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                ConfigurationError, "unknown fields: 1"
            ):
                load_catalog(path)

    def test_rejects_separator_with_extra_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.yaml"
            path.write_text(
                """commands:
  - title: Invalid separator
    description: Not allowed
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                ConfigurationError, "Separator 'Invalid separator'"
            ):
                load_catalog(path)

    def test_rejects_directory_as_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(
                ConfigurationError, "Unable to read configuration"
            ):
                load_catalog(Path(directory))

    def test_parses_catalog_text_and_reports_invalid_yaml(self) -> None:
        catalog = parse_catalog_text(
            "shell: pwsh\ncommands:\n  - title: Greet\n    command: echo hi\n"
        )
        self.assertEqual(catalog.shell, "pwsh")
        self.assertEqual(len(catalog.commands), 1)
        self.assertEqual(catalog.commands[0].title, "Greet")

        with self.assertRaisesRegex(ConfigurationError, "Invalid YAML"):
            parse_catalog_text("commands: [unclosed", source="commands.yaml")

    def test_save_config_text_writes_atomically_without_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "commands.yaml"
            content = "commands:\n  - title: Hello\n    command: echo hi\n"
            save_config_text(path, content)

            self.assertEqual(path.read_text(encoding="utf-8"), content)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_parses_confirm_flag_and_validates_boolean(self) -> None:
        catalog = parse_catalog_text(
            """commands:
  - title: Safe
    command: echo ok
  - title: Dangerous
    command: rm -rf tmp
    confirm: true
"""
        )
        self.assertFalse(catalog.commands[0].confirm)
        self.assertTrue(catalog.commands[1].confirm)

        with self.assertRaisesRegex(ConfigurationError, "must be a boolean"):
            parse_catalog_text(
                "commands:\n  - title: Bad\n    command: echo\n    confirm: 'yes'\n"
            )

        with self.assertRaisesRegex(ConfigurationError, "Separator 'Section'"):
            parse_catalog_text(
                "commands:\n  - title: Section\n    confirm: true\n"
            )

    def test_parses_background_flag_and_validates_boolean(self) -> None:
        catalog = parse_catalog_text(
            """commands:
  - title: Foreground
    command: echo fg
  - title: Background
    command: echo bg
    background: true
"""
        )
        self.assertFalse(catalog.commands[0].background)
        self.assertTrue(catalog.commands[1].background)

        with self.assertRaisesRegex(ConfigurationError, "must be a boolean"):
            parse_catalog_text(
                "commands:\n  - title: Bad\n    command: echo\n    background: 'yes'\n"
            )

        with self.assertRaisesRegex(ConfigurationError, "Separator 'Section'"):
            parse_catalog_text(
                "commands:\n  - title: Section\n    background: true\n"
            )
