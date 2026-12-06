import tempfile
import unittest
from pathlib import Path

from benefits_recommender.parsers.pravo.config import (
    ConfigError,
    Settings,
    load_settings,
)


class SettingsTests(unittest.TestCase):
    def test_defaults_are_safe_and_typed(self):
        settings = load_settings(env_file=None, environment={})
        self.assertIsInstance(settings, Settings)
        self.assertEqual(settings.page_size, 200)
        self.assertEqual(settings.storage_path, Path("data/parsers/pravo"))

    def test_environment_overrides_env_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / ".env"
            env_file.write_text(
                "PRAVO_BASE_URL=http://from-file.test\nPRAVO_PAGE_SIZE=30\n",
                encoding="utf-8",
            )
            settings = load_settings(
                env_file=env_file,
                environment={
                    "PRAVO_BASE_URL": "https://from-environment.test/",
                    "PRAVO_HTTP_RETRIES": "2",
                },
            )

        self.assertEqual(settings.base_url, "https://from-environment.test")
        self.assertEqual(settings.page_size, 30)
        self.assertEqual(settings.http_retries, 2)

    def test_invalid_values_are_rejected(self):
        invalid_environments = (
            {"PRAVO_BASE_URL": "not-a-url"},
            {"PRAVO_HTTP_TIMEOUT_SECONDS": "0"},
            {"PRAVO_HTTP_RETRIES": "-1"},
            {"PRAVO_PAGE_SIZE": "25"},
            {"PRAVO_USER_AGENT": " "},
        )
        for environment in invalid_environments:
            with self.subTest(environment=environment):
                with self.assertRaises(ConfigError):
                    load_settings(env_file=None, environment=environment)


if __name__ == "__main__":
    unittest.main()
