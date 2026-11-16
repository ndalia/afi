"""Keep the documented environment template in step with the settings the code reads."""
import os
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

from gateway.config import Settings


ENV_EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"


def read_env_example() -> dict[str, str]:
    values = {}
    for line in ENV_EXAMPLE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name, _, value = line.partition("=")
            values[name.strip()] = value.strip()
    return values


class EnvExampleTests(TestCase):
    def test_lists_every_variable_settings_reads(self):
        read = []
        real_getenv = os.getenv

        def recording_getenv(name, default=None):
            read.append(name)
            return real_getenv(name, default)

        with patch("gateway.config.os.getenv", recording_getenv):
            Settings.from_env()
        self.assertEqual(sorted(read_env_example()), sorted(read))

    def test_values_reproduce_the_default_settings(self):
        with patch.dict(os.environ, read_env_example(), clear=True):
            self.assertEqual(Settings.from_env(), Settings())


if __name__ == "__main__":
    main()
