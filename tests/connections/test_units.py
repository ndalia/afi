import json
import unittest

from gateway.connections.adapters import HTTP_V1
from gateway.connections.checks import configuration
from gateway.connlab.report import redact


class RedactTest(unittest.TestCase):
    def test_secrets_with_json_escaped_characters_are_redacted(self):
        secret = 'tok"with\\slash'
        out = redact({"note": f"leaked {secret} here", "nested": [secret]}, [secret])
        self.assertNotIn(secret, json.dumps(out))
        self.assertNotIn(secret, out["note"])
        self.assertEqual(out["redactions"], 2)


class ConfigurationTest(unittest.TestCase):
    def test_malformed_base_url_fails_configuration_instead_of_raising(self):
        for url in ("http://[bad", "http://127.0.0.1:99999", "http://127.0.0.1:port"):
            doc = {"environment": "fixture", "settings": {"base_url": url}}
            out = configuration(doc, HTTP_V1)
            self.assertEqual((out["status"], out["code"]), ("failed", "invalid_base_url"), url)


if __name__ == "__main__":
    unittest.main()
