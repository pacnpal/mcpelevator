import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import plugin
from fake_cloud import APP, CONFIG, DNS, HOST, POLICY, TOKEN, FakeCloud


class Reconciliation(unittest.TestCase):
    def setUp(self):
        self.cloud = FakeCloud()
        self.state = {}
        self.config = dict(CONFIG)
        self.registry = {
            "id1": {"path": "/s/example/mcp"},
            "group:lab:1": {"path": "/g/lab/mcp"},
        }
        self.targets = {"id1": "both", "group:lab:1": "oauth"}

    def step(self, action="sync", approval=""):
        with patch.object(plugin, "Cloudflare", return_value=self.cloud):
            outcome = plugin.reconcile(
                action,
                HOST,
                self.config,
                self.targets,
                self.registry,
                self.state,
                approval,
                {"apiToken": "fixture-api-token"},
            )
        self.state = json.loads(json.dumps(outcome["state"]))
        return outcome

    def converge(self):
        approval = ""
        for _ in range(35):
            result = self.step(approval=approval)
            if result["status"] == "ready":
                return result
            self.assertIn(result["status"], ("review", "progress"), result["message"])
            approval = result.get("review", "")
        self.fail("Reconciliation did not converge")

    def test_install_modes_drift_rename_delete(self):
        planned = self.step("preview")
        self.assertEqual(self.state, {})
        self.assertFalse(self.cloud.writes)
        self.assertEqual(self.step(approval="0" * 64)["review"], planned["review"])
        ready = self.converge()
        self.assertEqual(
            {r["path"] for r in ready["endpoints"]},
            {"/s/example/mcp", "/access/s/example/mcp", "/access/g/lab/mcp"},
        )
        writes = len(self.cloud.writes)
        self.assertEqual(self.step()["status"], "ready")
        self.assertEqual(len(self.cloud.writes), writes)
        app = next(
            a
            for a in self.cloud.collections[APP].values()
            if "/s/example" in a["domain"]
        )
        app["app_launcher_visible"] = False
        app["oauth_configuration"]["enabled"] = False
        self.converge()
        self.assertFalse(self.cloud.collections[APP][app["id"]]["app_launcher_visible"])
        self.registry["id1"]["path"] = "/s/new-name/mcp"
        self.targets.pop("group:lab:1")
        ready = self.converge()
        self.assertEqual(
            {r["path"] for r in ready["endpoints"]},
            {"/s/new-name/mcp", "/access/s/new-name/mcp"},
        )
        self.assertEqual(set(self.cloud.collections[APP]), {app["id"]})
        self.assertEqual(
            self.cloud.config["config"]["ingress"][0]["hostname"],
            "unrelated.example.test",
        )
        self.assertEqual(
            self.cloud.config["config"]["originRequest"], {"connectTimeout": 10}
        )
        self.targets = {}
        self.assertEqual(self.converge()["endpoints"], [])

    def test_existing_app_requires_fresh_approval_and_survives_removal(self):
        url = HOST + "/access/s/example/mcp"
        existing = self.cloud.call(
            "POST",
            APP,
            {
                "name": "existing",
                "type": "self_hosted",
                "domain": url,
                "policies": [],
                "session_duration": "4h",
            },
        )
        self.targets = {"id1": "oauth"}
        while True:
            result = self.step()
            if result["status"] == "review":
                if existing["id"] in result["message"]:
                    break
                self.step(approval=result["review"])
            else:
                self.assertEqual(result["status"], "progress")
        self.cloud.collections[APP][existing["id"]]["session_duration"] = "2h"
        changed = self.step(approval=result["review"])
        self.assertNotEqual(changed["review"], result["review"])
        self.converge()
        self.assertEqual(
            self.cloud.collections[APP][existing["id"]]["session_duration"], "2h"
        )
        self.targets.clear()
        self.converge()
        self.assertIn(existing["id"], self.cloud.collections[APP])

    def test_conflicting_native_app_and_dns_block_without_replacing(self):
        self.cloud.call(
            "POST",
            DNS,
            {"name": HOST, "type": "A", "content": "192.0.2.1", "proxied": True},
        )
        for _ in range(5):
            result = self.step()
            if result["status"] == "review":
                self.step(approval=result["review"])
            if result["status"] == "blocked":
                break
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(len(self.cloud.collections[DNS]), 1)
        self.cloud.collections[DNS].clear()
        self.cloud.call(
            "POST",
            APP,
            {"name": "global", "domain": HOST, "type": "self_hosted", "policies": []},
        )
        for _ in range(6):
            result = self.step()
            if result["status"] == "blocked":
                break
        self.assertIn("native bearer path", result["message"])

    def test_service_credential_and_one_time_output(self):
        self.config.update(newToken="batch", singleHeader="X-Machine-Credentials")
        approval = ""
        issued = []
        for _ in range(35):
            result = self.step(approval=approval)
            approval = result.get("review", "")
            if result.get("outputs"):
                issued.extend(result["outputs"].values())
            if result["status"] == "ready":
                break
        self.assertEqual(result["status"], "ready")
        self.assertEqual(len(issued), 1)
        self.assertNotIn("fixture-secret", json.dumps(result))
        self.assertTrue(any("single header" in k for k in result["recipes"]))
        token = next(iter(self.cloud.collections[TOKEN].values()))
        self.assertTrue(
            any(
                token["client_id"]
                in e.get("assertion", {}).get("identities", {}).get("common_name", [])
                for e in result["endpoints"]
            )
        )
        self.config.update(newToken="", revokeToken=token["id"])
        self.converge()
        self.assertFalse(self.cloud.collections[TOKEN])

    def test_retry_after_remote_create_before_checkpoint_needs_adoption(self):
        self.targets = {"id1": "oauth"}
        original = self.cloud.call

        def interrupt(method, path, body=None):
            result = original(method, path, body)
            if method == "POST" and path == APP:
                raise plugin.Stop(
                    "retry", "Connection interrupted after application creation"
                )
            return result

        with patch.object(self.cloud, "call", side_effect=interrupt):
            approval = ""
            for _ in range(15):
                step = self.step(approval=approval)
                approval = step.get("review", "")
                if step["status"] == "retry":
                    break
            self.assertEqual(step["status"], "retry")
        self.assertEqual(len(self.cloud.collections[APP]), 1)
        resumed = self.step()
        self.assertEqual(resumed["status"], "review")
        self.assertIn("Adopt application", resumed["message"])
        self.converge()
        self.assertEqual(len(self.cloud.collections[APP]), 1)

    def test_shared_policy_is_preserved(self):
        self.converge()
        policy = next(iter(self.cloud.collections[POLICY].values()))
        policy["require"] = [{"group": {"id": "admin-maintained"}}]
        self.cloud.call(
            "POST",
            APP,
            {
                "name": "unrelated",
                "domain": "another.example.test",
                "type": "self_hosted",
                "policies": [policy["id"]],
            },
        )
        self.config["emails"] = "different@example.test"
        result = self.step()
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(policy["require"], [{"group": {"id": "admin-maintained"}}])
