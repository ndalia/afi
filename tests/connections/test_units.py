import json
import unittest

from gateway.connlab.report import redact


class RedactTest(unittest.TestCase):
    def test_secrets_with_json_escaped_characters_are_redacted(self):
        secret = 'tok"with\\slash'
        out = redact({"note": f"leaked {secret} here", "nested": [secret]}, [secret])
        self.assertNotIn(secret, json.dumps(out))
        self.assertNotIn(secret, out["note"])
        self.assertEqual(out["redactions"], 2)


if __name__ == "__main__":
    unittest.main()
