"""Hosted staging generation keeps deployed authority separate from public fixtures."""
import json
import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from gateway.company import load_profiles
from scripts.hosted_setup import domain, prepare


class HostedSetupTests(TestCase):
    @skipUnless(importlib.util.find_spec("authlib"), "install the identity extra")
    def test_generation_loads_production_config_and_keeps_secrets_private(self):
        from gateway.identity.runtime import IdentitySettings
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'generated'
            prepare(output, 'afi.company.com', 'login.company.com')
            settings = IdentitySettings.load(output / 'identity.json')
            self.assertEqual(settings.issuer, 'https://login.company.com/realms/afi')
            profile = load_profiles(output / 'companies')['maison_demo']
            self.assertEqual(profile.environment, 'sandbox')
            self.assertEqual({c.kind for c in profile.connectors}, {'http'})
            realm = json.loads((output / 'realm.json').read_text())
            client = realm['clients'][0]
            self.assertFalse(client['publicClient'])
            self.assertEqual(client['redirectUris'], ['https://afi.company.com/auth/callback'])
            self.assertEqual(client['attributes']['pkce.code.challenge.method'], 'S256')
            accounts = json.loads((output / 'credentials.json').read_text())
            self.assertNotEqual(accounts['operator']['password'], accounts['customer']['password'])
            self.assertNotIn('test-only', (output / 'realm.json').read_text())
            if os.name != 'nt':
                self.assertEqual(output.stat().st_mode & 0o777, 0o700)
                for name in ('.env', 'credentials.json'):
                    self.assertEqual((output / name).stat().st_mode & 0o777, 0o600)

    def test_existing_configuration_is_never_replaced(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'generated'
            prepare(output, 'afi.company.com', 'login.company.com')
            before = (output / '.env').read_bytes()
            with self.assertRaisesRegex(ValueError, 'already exists'):
                prepare(output, 'afi.company.com', 'login.company.com')
            self.assertEqual((output / '.env').read_bytes(), before)

    def test_non_hostnames_and_shared_origin_are_rejected(self):
        for value in ('localhost', '127.0.0.1', 'https://afi.company.com', 'afi.company.com:443',
                      'afi.company.com\nEVIL=yes', '-afi.company.com', 'afi.localhost'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                domain(value)
        with TemporaryDirectory() as directory, self.assertRaises(ValueError):
            prepare(Path(directory) / 'generated', 'afi.company.com', 'afi.company.com')


@skipUnless(all(importlib.util.find_spec(name) for name in ("mcp", "httpx2")), "install the mcp extra")
class HostedMCPClientTests(TestCase):
    def test_remote_credentials_require_https_without_embedded_secrets(self):
        import argparse
        from examples.clients.mcp_client import gateway_endpoint
        self.assertEqual(gateway_endpoint('https://afi.company.com/mcp/'), 'https://afi.company.com/mcp/')
        self.assertEqual(gateway_endpoint('http://localhost:8040/mcp/'), 'http://localhost:8040/mcp/')
        for value in ('http://afi.company.com/mcp/', 'https://user:secret@afi.company.com/mcp/',
                      'https://afi.company.com/mcp/?token=secret', 'https://afi.company.com/mcp/#secret'):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                gateway_endpoint(value)
