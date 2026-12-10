import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from portablemc import fabric

from stodo_launcher import backend, gui
from stodo_launcher.fabric_installer import (
    find_recommended_fabric_profile,
    install_recommended_fabric,
    is_fabric_profile_id,
    parse_recommended_fabric_version,
)


class FabricInstallerTests(unittest.TestCase):
    def test_parse_recommended_fabric_version(self):
        self.assertEqual(
            parse_recommended_fabric_version("26.3:0.20.1"),
            ("26.3", "0.20.1"),
        )

    def test_rejects_malformed_recommended_fabric_version(self):
        for value in (None, "", "26.3", ":0.20.1", "26.3:"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_recommended_fabric_version(value)

    def test_reads_recommendation_from_server_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            Path(temp_dir, "server.json").write_text(
                json.dumps({"fabricLoader": "26.3:0.20.1"}),
                encoding="utf-8",
            )
            with patch.object(gui, "ROOT_DIR", Path(temp_dir)), patch.object(
                gui.sys, "frozen", False, create=True,
            ):
                self.assertEqual(
                    gui.load_recommended_fabric_version(),
                    ("26.3", "0.20.1"),
                )

    def test_existing_recommendation_only_updates_status_and_keeps_button_enabled(self):
        launcher = object.__new__(gui.StodoLauncher)
        profile_id = "fabric-26.3-0.20.1"
        launcher.events = queue.Queue()
        launcher.events.put(("fabric_install_complete", (profile_id, False)))
        launcher.fabric_installing = True
        launcher.recommended_fabric_installed = False
        launcher.fabric_versions = [profile_id]
        launcher.game_running = False
        launcher.game_status_error = False
        launcher.launching = False
        launcher.process = None
        launcher.update_checking = False
        launcher.pending_update = None
        launcher.server_online = True
        launcher.play_button = Mock()
        launcher.fabric_picker = Mock()
        launcher.fabric_version = Mock()
        launcher.install_recommended_button = Mock()
        launcher.status_label = Mock()
        launcher.status_dot = Mock()
        launcher.root = Mock()
        launcher._refresh_fabric_versions = Mock()
        launcher._read_backend_status = Mock()
        launcher._refresh_game_state = Mock()
        launcher._apply_pending_update = Mock()

        launcher._poll()

        self.assertEqual(
            launcher.state,
            "Empfohlene Fabric-Version ist bereits installiert.",
        )
        self.assertFalse(launcher.fabric_installing)
        self.assertFalse(launcher.recommended_fabric_installed)
        launcher._refresh_fabric_versions.assert_not_called()
        self.assertEqual(
            launcher.install_recommended_button.configure.call_args_list,
            [
                call(text="EMPFEHLUNG INSTALLIEREN"),
                call(state="normal"),
            ],
        )

    def test_existing_standard_fabric_profile_skips_portablemc(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            game_dir = Path(temp_dir)
            version_id = "fabric-loader-0.20.1-26.3"
            version_json = game_dir / "versions" / version_id / f"{version_id}.json"
            version_json.parent.mkdir(parents=True)
            version_json.write_text("{}", encoding="utf-8")

            with patch(
                "stodo_launcher.fabric_installer.portablemc_fabric.Installer",
            ) as installer:
                result = install_recommended_fabric(game_dir, "26.3", "0.20.1")

            self.assertEqual(result, (version_id, False))
            installer.assert_not_called()
            self.assertEqual(
                find_recommended_fabric_profile(game_dir, "26.3", "0.20.1"),
                version_id,
            )

    def test_installs_exact_version_into_requested_game_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            game_dir = Path(temp_dir)
            installer = Mock()
            version_id = "fabric-26.3-0.20.1"

            def create_profile(handler):
                self.assertIsNone(handler)
                version_json = game_dir / "versions" / version_id / f"{version_id}.json"
                version_json.parent.mkdir(parents=True)
                version_json.write_text("{}", encoding="utf-8")

            installer.install.side_effect = create_profile
            with patch(
                "stodo_launcher.fabric_installer.portablemc_fabric.Installer",
                return_value=installer,
            ) as installer_factory:
                result = install_recommended_fabric(game_dir, "26.3", "0.20.1")

            self.assertEqual(result, (version_id, True))
            installer_factory.assert_called_once_with(
                fabric.Loader.Fabric, "26.3", "0.20.1",
            )
            installer.set_main_dir.assert_called_once_with(game_dir)
            installer.install.assert_called_once_with(None)

    def test_portablemc_profile_is_selectable_and_launchable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            game_dir = Path(temp_dir)
            version_id = "fabric-26.3-0.20.1"
            version_json = game_dir / "versions" / version_id / f"{version_id}.json"
            version_json.parent.mkdir(parents=True)
            version_json.write_text(json.dumps({
                "id": version_id,
                "type": "release",
                "releaseTime": "2026-12-09T10:29:11+00:00",
                "inheritsFrom": "26.3",
            }), encoding="utf-8")

            with patch.object(
                gui.mll.utils,
                "get_installed_versions",
                return_value=[{"id": version_id}],
            ):
                self.assertEqual(
                    gui.get_installed_fabric_versions(game_dir),
                    [version_id],
                )

            with patch.object(backend, "MC_DIR", game_dir), patch.object(
                backend.mll.utils,
                "get_installed_versions",
                return_value=[{"id": version_id}],
            ):
                self.assertEqual(
                    backend.find_newest_fabric(version_id),
                    version_id,
                )
                self.assertEqual(
                    backend.get_game_version(version_id),
                    "26.3",
                )
            self.assertTrue(is_fabric_profile_id(version_id))


if __name__ == "__main__":
    unittest.main()
