from pathlib import Path
import unittest
from unittest.mock import patch

from typer.testing import CliRunner

from engineering_preferences.cli import app


class CliHelpTests(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()

    def test_help_groups_the_basic_workflow_first(self):
        result = self.runner.invoke(app, ["--help"], terminal_width=100)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("engineering principles", result.output)
        basic, advanced = result.output.split("Basic commands")[1].split("Advanced commands")
        commands = ("setup", "collect", "analyze", "dashboard")
        self.assertEqual(sorted(commands, key=basic.index), list(commands))
        for command in ("annotate", "scan-review", "semantic", "generate", "export", "import",
                        "inspect", "refresh", "universe"):
            self.assertIn(command, advanced)

    def test_nested_commands_have_help(self):
        result = self.runner.invoke(app, ["semantic", "-h"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Evaluate category ranking on held-out changes.", result.output)

    def test_report_config_can_follow_the_command(self):
        with patch("engineering_preferences.cli.dashboard.run") as render:
            result = self.runner.invoke(app, [
                "--config", "base.yml", "dashboard", "--folder", "report", "--config", "override.yml",
            ])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(render.call_args.args[0].config, Path("override.yml"))

    def test_invalid_options_are_rejected_before_running(self):
        with patch("engineering_preferences.cli.run") as run:
            result = self.runner.invoke(app, ["collect", "--max-prs", "0"])
            self.assertEqual(result.exit_code, 2, result.output)
            result = self.runner.invoke(app, ["refresh", "engineer", "--avatar", "a.png", "--photo", "p.jpg"])
            self.assertEqual(result.exit_code, 2, result.output)
        run.assert_not_called()
