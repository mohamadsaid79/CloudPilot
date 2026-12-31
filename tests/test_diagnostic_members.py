import unittest
from unittest.mock import Mock

from backend.traffic import Listeners


class DiagnosticMembersTest(unittest.TestCase):
    def test_member_ids_are_scoped_and_not_cached(self):
        listeners = Listeners(Mock(load=Mock(return_value={})))
        listeners.configure({
            "host": "localhost",
            "original": {"id": "original", "name": "lab", "company": "demo", "port": 8080,
                         "members": [{"id": "one", "ip": "192.0.2.1"}]},
            "groups": [{"id": "other", "name": "test", "company": "demo", "port": 9000,
                        "members": [{"id": "b", "ip": "192.0.2.2"}]}],
        })
        inventory = [
            {"id": "a", "name": "same", "ipv4": ["192.0.2.1"]},
            {"id": "b", "name": "same", "ipv4": ["192.0.2.2"]},
        ]
        self.assertEqual(listeners.report("original", inventory)["member_ids"], {"one": "a"})
        self.assertEqual(listeners.report("other", inventory)["member_ids"], {"b": "b"})
        self.assertEqual(listeners.report("original", [])["member_ids"], {})
        inventory[1]["ipv4"].append("192.0.2.1")
        self.assertEqual(listeners.report("original", inventory)["member_ids"], {})
        self.assertEqual(listeners.report("other", inventory)["member_ids"], {"b": "b"})
