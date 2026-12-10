import contextlib
import io
import json
import os
import plistlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nq_alerts import macos


class MacServiceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)

    def test_install_writes_private_credentials_and_a_secret_free_launch_agent(self):
        project = self.home / "Project With Spaces"
        package = project / "nq_alerts"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        support, plist = macos.paths(self.home)
        label = f"gui/501/{macos.LABEL}"
        credentials = {macos.TOKEN: "123:fictional-token", macos.CHAT: "123456"}
        with patch.object(macos, "__file__", str(package / "macos.py")), \
                patch.dict(os.environ, credentials), \
                patch.object(macos, "is_loaded", return_value=False), \
                patch.object(macos, "launchctl") as launch, \
                contextlib.redirect_stdout(io.StringIO()):
            macos.install(support, plist, "gui/501", label, None)
        self.assertEqual(macos.read_credentials(support / "telegram.json"), credentials)
        self.assertEqual((support / "telegram.json").stat().st_mode & 0o777, 0o600)
        agent = plistlib.loads(plist.read_bytes())
        self.assertTrue(agent["RunAtLoad"])
        self.assertTrue(agent["KeepAlive"])
        self.assertEqual(agent["WorkingDirectory"], str(support / "app"))
        self.assertNotIn(credentials[macos.TOKEN], plist.read_text())
        self.assertNotIn(macos.TOKEN, agent["EnvironmentVariables"])
        self.assertTrue((support / "app/nq_alerts/__init__.py").is_file())
        self.assertEqual([call.args for call in launch.call_args_list],
                         [("enable", label), ("bootstrap", "gui/501", str(plist))])

    def test_serve_reads_private_settings_and_uses_persistent_state(self):
        support, _ = macos.paths(self.home)
        support.mkdir(parents=True)
        config = support / "config.json"
        config.write_text("{}")
        payload = {macos.TOKEN: "123:fictional-token", macos.CHAT: "123456"}
        macos.write_owner_only(support / "telegram.json", json.dumps(payload).encode())
        with patch.dict(os.environ, {}, clear=False), patch.object(macos, "news_main", return_value=0) as news:
            self.assertEqual(macos.serve(support), 0)
            self.assertEqual(os.environ[macos.TOKEN], payload[macos.TOKEN])
        news.assert_called_once_with(["--state-dir", str(support / "state"), "--config", str(config), "run"])

    def test_state_migration_leaves_existing_service_data_intact(self):
        source = self.home / "old.sqlite"
        destination = self.home / "service.sqlite"
        with contextlib.closing(sqlite3.connect(source)) as db, db:
            db.execute("CREATE TABLE alerts (value TEXT)")
            db.execute("INSERT INTO alerts VALUES ('original')")
        macos.copy_existing_state(source, destination)
        with contextlib.closing(sqlite3.connect(destination)) as db, db:
            db.execute("INSERT INTO alerts VALUES ('newest')")
        macos.copy_existing_state(source, destination)
        with contextlib.closing(sqlite3.connect(destination)) as db:
            self.assertEqual(db.execute("SELECT value FROM alerts").fetchall(), [("original",), ("newest",)])


if __name__ == "__main__":
    unittest.main()
