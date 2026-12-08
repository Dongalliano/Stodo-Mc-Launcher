import io
import json
import os
import queue
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from stodo_launcher import backend, gui, mod_installer, updater


class LauncherTests(unittest.TestCase):
    def test_server_status_uses_https_api_and_formats_online_count(self):
        response = io.BytesIO(json.dumps({
            "online": True,
            "players": {"online": 27162, "max": 200000},
        }).encode("utf-8"))
        with patch.object(gui.urllib.request, "urlopen", return_value=response) as urlopen:
            status = gui.query_server_status("hypixel.net")

        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://api.mcstatus.io/v2/status/java/hypixel.net",
        )
        self.assertEqual(status["players"]["online"], 27162)

        launcher = object.__new__(gui.StodoLauncher)
        launcher.server_address = "hypixel.net"
        launcher.events = queue.Queue()
        with patch.object(gui, "query_server_status", return_value=status):
            launcher._check_server_status()

        self.assertEqual(
            launcher.events.get_nowait(),
            ("server_status", "27.162 Spieler online / 200.000"),
        )

    def test_server_status_falls_back_when_primary_api_reports_offline(self):
        primary = io.BytesIO(json.dumps({"online": False}).encode("utf-8"))
        fallback = io.BytesIO(json.dumps({
            "online": True,
            "players": {"online": 42, "max": 100},
        }).encode("utf-8"))
        with patch.object(
            gui.urllib.request,
            "urlopen",
            side_effect=[primary, fallback],
        ) as urlopen:
            status = gui.query_server_status("hypixel.net")

        self.assertTrue(status["online"])
        self.assertEqual(status["players"]["online"], 42)
        self.assertEqual(
            [call.args[0].full_url for call in urlopen.call_args_list],
            [
                "https://api.mcstatus.io/v2/status/java/hypixel.net",
                "https://api.mcsrvstat.us/3/hypixel.net",
            ],
        )

    def test_server_status_includes_online_count_with_player_names(self):
        launcher = object.__new__(gui.StodoLauncher)
        launcher.server_address = "hypixel.net"
        launcher.events = queue.Queue()
        status = {
            "online": True,
            "players": {"online": 42, "max": 100, "list": [{"name": "Alex"}]},
        }
        with patch.object(gui, "query_server_status", return_value=status):
            launcher._check_server_status()

        self.assertEqual(
            launcher.events.get_nowait(),
            ("server_status", "42 Spieler online: Alex"),
        )

    def test_server_offline_status_disables_play_button(self):
        launcher = object.__new__(gui.StodoLauncher)
        launcher.server_address = "hypixel.net"
        launcher.events = queue.Queue()
        with patch.object(gui, "query_server_status", return_value={"online": False}):
            launcher._check_server_status()

        self.assertEqual(
            launcher.events.get_nowait(),
            ("server_status", "Server derzeit offline"),
        )
        self.assertEqual(
            launcher.events.get_nowait(),
            ("server_availability", False),
        )

        launcher.events = queue.Queue()
        launcher.events.put(("server_availability", False))
        launcher.root = Mock()
        launcher._set_server_status = Mock()
        launcher._sync_play_button = Mock()
        launcher._read_backend_status = Mock()
        launcher._refresh_game_state = Mock()
        launcher._apply_pending_update = Mock()
        launcher._poll()
        self.assertFalse(launcher.server_online)
        launcher._sync_play_button.assert_called_once_with()
        launcher.root.after.assert_any_call(5000, launcher._start_server_status_check)

        launcher.game_running = False
        launcher.launching = False
        launcher.process = None
        launcher.update_checking = False
        launcher.pending_update = None
        launcher.game_status_error = False
        launcher.fabric_versions = ["fabric-loader-1.21.1"]
        launcher.server_online = False
        launcher.play_button = Mock()
        gui.StodoLauncher._sync_play_button(launcher)

        options = launcher.play_button.configure.call_args.kwargs
        self.assertEqual(options["state"], "disabled")
        self.assertEqual(options["text"], "SERVER OFFLINE")

        launcher.server_online = True
        gui.StodoLauncher._sync_play_button(launcher)
        self.assertEqual(
            launcher.play_button.configure.call_args.kwargs["state"],
            "normal",
        )

    def test_play_button_is_disabled_until_server_status_is_online(self):
        launcher = object.__new__(gui.StodoLauncher)
        launcher.game_running = False
        launcher.launching = False
        launcher.process = None
        launcher.update_checking = False
        launcher.pending_update = None
        launcher.game_status_error = False
        launcher.fabric_versions = ["fabric-loader-1.21.1"]
        launcher.server_online = None
        launcher.play_button = Mock()

        gui.StodoLauncher._sync_play_button(launcher)

        options = launcher.play_button.configure.call_args.kwargs
        self.assertEqual(options["state"], "disabled")
        self.assertEqual(options["text"], "SERVER WIRD GEPRÜFT ...")
        self.assertEqual(options["bg"], gui.COLORS["disabled"])

        launcher.server_online = True
        gui.StodoLauncher._sync_play_button(launcher)

        self.assertEqual(
            launcher.play_button.configure.call_args.kwargs["state"],
            "normal",
        )

    def test_online_status_updates_player_count_and_checks_every_30_seconds(self):
        launcher = object.__new__(gui.StodoLauncher)
        launcher.server_address = "hypixel.net"
        launcher.events = queue.Queue()
        launcher.server_status_label = Mock()
        launcher.root = Mock()
        launcher._sync_play_button = Mock()
        launcher._read_backend_status = Mock()
        launcher._refresh_game_state = Mock()
        launcher._apply_pending_update = Mock()

        with patch.object(
            gui, "query_server_status", return_value={
                "online": True,
                "players": {"online": 42, "max": 100},
            },
        ):
            launcher._check_server_status()

        launcher._poll()

        self.assertTrue(launcher.server_online)
        launcher.server_status_label.configure.assert_called_once_with(text="42 / 100")
        launcher.root.after.assert_any_call(30000, launcher._start_server_status_check)

    def test_launch_is_blocked_until_server_is_confirmed_online(self):
        launcher = object.__new__(gui.StodoLauncher)
        launcher.process = None
        launcher.launching = False
        launcher.game_running = False
        launcher.game_status_error = False
        launcher.update_checking = False
        launcher.pending_update = None
        with patch.object(gui, "launch_command") as launch_command:
            for server_online in (None, False):
                launcher.server_online = server_online
                launcher._launch()

        launch_command.assert_not_called()

    def test_frozen_backend_uses_a_separate_pyinstaller_extraction(self):
        status_file = Path("launcher.status")
        with patch.object(gui.sys, "frozen", True, create=True):
            environment = gui._backend_process_environment(status_file)

        self.assertEqual(environment["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertEqual(
            environment[gui.STATUS_FILE_ENV],
            str(status_file),
        )

        with patch.object(gui.sys, "frozen", False, create=True):
            environment = gui._backend_process_environment(status_file)

        self.assertNotIn("PYINSTALLER_RESET_ENVIRONMENT", environment)
        self.assertEqual(environment[gui.STATUS_FILE_ENV], str(status_file))

    def test_frozen_backend_uses_a_stable_working_directory(self):
        extraction_dir = Path("temporary-extraction")
        with patch.object(gui.sys, "frozen", True, create=True), patch.object(
            gui, "ROOT_DIR", extraction_dir,
        ):
            working_directory = gui._backend_working_directory()

        self.assertEqual(working_directory, Path.home())
        self.assertNotEqual(working_directory, extraction_dir)

        with patch.object(gui.sys, "frozen", False, create=True), patch.object(
            gui, "ROOT_DIR", extraction_dir,
        ):
            self.assertEqual(gui._backend_working_directory(), extraction_dir)

    def test_updater_compares_numeric_versions_and_skips_equal_versions(self):
        self.assertTrue(updater.is_newer_version("1.10.0", "1.9.9"))
        self.assertFalse(updater.is_newer_version("1.0.0", "1.0"))
        self.assertFalse(updater.is_newer_version("1.0.0", "1.0.1"))
        with self.assertRaises(updater.UpdateError):
            updater.is_newer_version("latest", "1.0.0")

        with patch.object(updater, "get_latest_version", return_value="1.0.0"), patch.object(
            updater, "download_update",
        ) as download:
            self.assertIsNone(updater.prepare_update("1.0", Path("StodoMcLauncher.exe"), Mock()))

        download.assert_not_called()
        status_updates = []
        staged_path = Path("StodoMcLauncher.update.exe")
        with patch.object(updater, "get_latest_version", return_value="1.0.1"), patch.object(
            updater, "download_update", return_value=staged_path,
        ) as download:
            result = updater.prepare_update(
                "1.0.0",
                Path("StodoMcLauncher.exe"),
                status_updates.append,
            )

        self.assertEqual(result, ("1.0.1", staged_path))
        download.assert_called_once_with(Path("StodoMcLauncher.exe"))
        self.assertEqual(status_updates, ["Lade Launcher-Version 1.0.1 herunter ..."])

    def test_updater_downloads_and_validates_a_windows_executable(self):
        executable = bytearray(128)
        executable[:2] = b"MZ"
        executable[0x3C:0x40] = (64).to_bytes(4, "little")
        executable[64:68] = b"PE\0\0"

        class FakeResponse(io.BytesIO):
            @property
            def headers(self):
                return {"Content-Length": str(len(executable))}

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        response = FakeResponse(executable)
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "StodoMcLauncher.exe"
            with patch.object(updater.urllib.request, "urlopen", return_value=response):
                staged = updater.download_update(target)
            try:
                self.assertTrue(updater._is_windows_executable(staged))
                self.assertEqual(staged.read_bytes(), executable)
                self.assertEqual(staged.parent, target.parent)
            finally:
                staged.unlink()

    def test_updater_removes_an_invalid_download(self):
        class FakeResponse(io.BytesIO):
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "StodoMcLauncher.exe"
            with patch.object(
                updater.urllib.request,
                "urlopen",
                return_value=FakeResponse(b"<html>not an executable</html>"),
            ):
                with self.assertRaises(updater.UpdateError):
                    updater.download_update(target)

            self.assertEqual(list(Path(temp_dir).iterdir()), [])

    def test_updater_environment_clears_stale_pyinstaller_state(self):
        with patch.dict(
            os.environ,
            {
                "_PYI_APPLICATION_HOME_DIR": "C:\\old-extraction",
                "PYINSTALLER_STRICT_UNPACK_MODE": "1",
            },
        ):
            environment = updater._replacement_environment()

        self.assertNotIn("_PYI_APPLICATION_HOME_DIR", environment)
        self.assertNotIn("PYINSTALLER_STRICT_UNPACK_MODE", environment)
        self.assertEqual(environment["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    def test_updater_schedules_a_unicode_powershell_helper(self):
        command = []
        launch_options = {}

        def capture_command(arguments, **kwargs):
            command.extend(arguments)
            launch_options.update(kwargs)

        with patch.object(updater.shutil, "which", return_value="powershell.exe"), patch.object(
            updater.subprocess, "Popen", side_effect=capture_command,
        ):
            updater.schedule_replacement(
                Path("StodoMcLauncher.update.exe"),
                Path("StodoMcLauncher.exe"),
            )

        script_path = Path(command[command.index("-File") + 1])
        try:
            script = script_path.read_text(encoding="utf-8-sig")
            self.assertIn("Move-Item -LiteralPath", script)
            self.assertIn("-Verb RunAs", script)
            self.assertIn("$env:PYINSTALLER_RESET_ENVIRONMENT = '1'", script)
            self.assertIn("Schreibrechte", script)
            self.assertEqual(
                launch_options["env"]["PYINSTALLER_RESET_ENVIRONMENT"],
                "1",
            )
        finally:
            script_path.unlink()

    @unittest.skipUnless(os.name == "nt", "Windows-only updater process behavior")
    def test_frozen_updater_clears_the_pyinstaller_dll_directory(self):
        command = []
        launch_options = {}

        def capture_command(arguments, **kwargs):
            command.extend(arguments)
            launch_options.update(kwargs)

        kernel32 = Mock()
        with patch.object(updater.sys, "frozen", True, create=True), patch.object(
            updater.sys, "_MEIPASS", "C:\\old-extraction", create=True,
        ), patch.object(
            updater.ctypes, "WinDLL", return_value=kernel32,
        ), patch.object(
            updater.shutil, "which", return_value="powershell.exe",
        ), patch.object(
            updater.subprocess, "Popen", side_effect=capture_command,
        ):
            updater.schedule_replacement(
                Path("StodoMcLauncher.update.exe"),
                Path("StodoMcLauncher.exe"),
            )

        kernel32.SetDllDirectoryW.assert_called_once_with(None)
        self.assertEqual(
            launch_options["env"]["PYINSTALLER_RESET_ENVIRONMENT"],
            "1",
        )
        Path(command[command.index("-File") + 1]).unlink()

    def test_backend_status_updates_the_temporary_status_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            status_file = Path(temp_dir) / "launcher.status"
            status_file.touch()
            with patch.dict(
                backend.os.environ,
                {backend.STATUS_FILE_ENV: str(status_file)},
            ):
                backend.notify_status("Node.js ist installiert")

            self.assertEqual(status_file.read_text(encoding="utf-8"), "Node.js ist installiert")

    def test_backend_uses_a_distinct_single_instance_mutex(self):
        with patch.object(backend, "_acquire_named_mutex", return_value=123) as acquire:
            self.assertTrue(backend.acquire_single_instance())

        acquire.assert_called_once_with(backend.BACKEND_MUTEX_NAME)

    def test_update_check_keeps_running_game_status_visible(self):
        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.events = queue.Queue()
        launcher.events.put(("update_current", None))
        launcher.game_running = True
        launcher.update_checking = True
        launcher._sync_play_button = Mock()
        launcher._set_status = Mock()
        launcher._read_backend_status = Mock()
        launcher._refresh_game_state = Mock()
        launcher._apply_pending_update = Mock()
        launcher.root = Mock()

        launcher._poll()

        launcher._set_status.assert_any_call("Minecraft läuft")

    def test_play_button_is_gray_and_disabled_while_game_is_running(self):
        launcher = object.__new__(gui.StodoLauncher)
        launcher.game_running = True
        launcher.launching = False
        launcher.process = None
        launcher.game_status_error = False
        launcher.fabric_versions = ["fabric-loader-1.21.1"]
        launcher.server_online = True
        launcher.play_button = Mock()

        launcher._sync_play_button()

        options = launcher.play_button.configure.call_args.kwargs
        self.assertEqual(options["state"], "disabled")
        self.assertEqual(options["text"], "SPIEL LÄUFT")
        self.assertEqual(options["bg"], gui.COLORS["disabled"])

    def test_footer_displays_launcher_version_in_the_bottom_right(self):
        launcher = object.__new__(gui.StodoLauncher)
        launcher.content = Mock()
        launcher.current_version = "1.0.2"
        launcher.state = "Bereit zum Spielen"
        status_label = Mock()
        version_label = Mock()
        with patch.object(gui.tk, "Frame", return_value=Mock()), patch.object(
            gui.tk, "Canvas", return_value=Mock(),
        ), patch.object(
            gui, "RoundedButton", return_value=Mock(),
        ), patch.object(
            gui.tk, "Label", side_effect=[status_label, version_label],
        ) as labels:
            launcher._make_footer()

        self.assertEqual(labels.call_args_list[1].kwargs["text"], "Version 1.0.2")
        version_label.pack.assert_called_once_with(
            side="right",
            padx=(7, 25),
            pady=12,
        )

    def test_background_image_fills_canvas_and_stays_behind_copy(self):
        launcher = object.__new__(gui.StodoLauncher)
        launcher.root = Mock()
        launcher._background_image = gui.Image.new("RGB", (117, 50))
        canvas = Mock()
        event = Mock(widget=canvas, width=200, height=100)
        photo = Mock()

        with patch.object(gui.ImageTk, "PhotoImage", return_value=photo) as photo_image:
            launcher._draw_background(event)

        self.assertEqual(photo_image.call_args.args[0].size, (200, 100))
        canvas.delete.assert_called_once_with("background")
        canvas.create_image.assert_called_once_with(
            0, 0, image=photo, anchor="nw", tags="background",
        )
        canvas.tag_lower.assert_called_once_with("background")
        canvas.tag_raise.assert_called_once_with("copy")

    @unittest.skipUnless(os.name == "nt", "Windows mutex behavior")
    def test_game_mutex_is_detected_and_prevents_a_second_launch(self):
        mutex_name = "Local\\StodoMcLauncherTest_" + uuid.uuid4().hex
        with patch.object(backend, "GAME_MUTEX_NAME", mutex_name), patch.object(
            gui, "GAME_MUTEX_NAME", mutex_name,
        ):
            handle = backend._create_game_mutex()
            try:
                self.assertTrue(gui._minecraft_is_running())
                with self.assertRaises(SystemExit):
                    backend._create_game_mutex()
            finally:
                backend._close_game_mutex(handle)

            self.assertFalse(gui._minecraft_is_running())

    def test_parse_entries_normalizes_slugs_and_removes_duplicates(self):
        entries = mod_installer.parse_entries([
            "https://modrinth.com/mod/Sodium/version/mc26.3-0.9.2-fabric",
            "sodium",
            "Lithium 0.14.3",
            "https://modrinth.com/mod/Iris/version/1.11.7%2B26.3-fabric",
            "V https://modrinth.com/mod/voxy",
            "V1 https://modrinth.com/mod/voxy-worldgen",
            "-P https://modrinth.com/mod/purescale/versions",
        ])

        self.assertEqual(entries, [
            mod_installer.ModEntry("sodium", "mc26.3-0.9.2-fabric", None, None),
            mod_installer.ModEntry("lithium", "0.14.3", None, None),
            mod_installer.ModEntry("iris", "1.11.7+26.3-fabric", None, None),
            mod_installer.ModEntry("voxy", None, "V", None),
            mod_installer.ModEntry("voxy-worldgen", None, "V1", "V"),
            mod_installer.ModEntry("purescale", None, "P", None, False),
        ])

    def test_source_gui_and_backend_use_local_server_mod_tags(self):
        config = {
            "ip": "example.org",
            "mods": [
                "V https://modrinth.com/mod/voxy",
                "V1 https://modrinth.com/mod/voxy-worldgen",
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "server.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            with patch.object(gui.sys, "frozen", False, create=True), patch.object(
                gui, "ROOT_DIR", Path(temp_dir),
            ), patch.object(
                backend, "FROZEN", False,
            ), patch.object(
                backend, "RES_DIR", Path(temp_dir),
            ):
                entries = gui.load_server_mod_entries()
                loaded_config = backend.load_config()

        self.assertEqual(
            [(entry.project, entry.optional_group, entry.addon_for) for entry in entries],
            [("voxy", "V", None), ("voxy-worldgen", "V1", "V")],
        )
        self.assertEqual(loaded_config, config)

    def test_disabling_optional_mod_also_filters_its_addons(self):
        entries = mod_installer.parse_entries([
            "V https://modrinth.com/mod/voxy",
            "V1 https://modrinth.com/mod/voxy-worldgen",
            "https://modrinth.com/mod/lithium",
        ])

        filtered = mod_installer.filter_mod_entries(entries, {"V"})

        self.assertEqual([entry.project for entry in filtered], ["lithium"])
        self.assertEqual(
            [entry.project for entry in mod_installer.filter_mod_entries(entries)],
            ["voxy", "voxy-worldgen", "lithium"],
        )
        self.assertEqual(
            [entry.project for entry in mod_installer.filter_mod_entries(entries, {"V1"})],
            ["voxy", "lithium"],
        )
        default_off = mod_installer.parse_entries([
            "-P https://modrinth.com/mod/purescale/versions",
        ])
        self.assertEqual(mod_installer.filter_mod_entries(default_off), [])
        self.assertEqual(
            [entry.project for entry in mod_installer.filter_mod_entries(
                default_off, enabled_groups={"P"},
            )],
            ["purescale"],
        )
        default_off_parent = mod_installer.parse_entries([
            "-V https://modrinth.com/mod/voxy",
            "V1 https://modrinth.com/mod/voxy-worldgen",
        ])
        self.assertEqual(mod_installer.filter_mod_entries(default_off_parent), [])
        self.assertEqual(
            [entry.project for entry in mod_installer.filter_mod_entries(
                default_off_parent, enabled_groups={"V"},
            )],
            ["voxy", "voxy-worldgen"],
        )

    def test_launch_command_passes_disabled_mod_groups_to_backend(self):
        with patch.object(gui.sys, "frozen", False, create=True), patch.object(
            gui, "ROOT_DIR", Path.cwd(),
        ):
            command = gui.launch_command("fabric-loader-26.3", {"V"})

        self.assertEqual(
            command[-2:],
            ["--disabled-mod-groups", "V"],
        )

    def test_launch_command_passes_enabled_default_off_groups(self):
        with patch.object(gui.sys, "frozen", False, create=True), patch.object(
            gui, "ROOT_DIR", Path.cwd(),
        ):
            command = gui.launch_command("fabric-loader-26.3", set(), {"P"})

        self.assertEqual(
            command[-2:],
            ["--enabled-mod-groups", "P"],
        )

    def test_mod_dropdown_shows_addons_as_independent_tree_items(self):
        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.root = Mock()
        launcher.mod_config_error = None
        launcher.mod_entries = mod_installer.parse_entries([
            "V https://modrinth.com/mod/voxy",
            "V1 https://modrinth.com/mod/voxy-worldgen",
            "https://modrinth.com/mod/lithium",
        ])
        launcher.mod_group_vars = {}
        launcher._modrinth_link_photo = object()

        with patch.object(gui.tk, "Label", return_value=Mock()) as label, patch.object(
            gui.tk, "Frame", return_value=Mock(),
        ), patch.object(
            gui.tk, "Checkbutton", return_value=Mock(),
        ) as checkbutton, patch.object(
            gui.tk, "Button", return_value=Mock(),
        ), patch.object(
            gui.tk, "BooleanVar", return_value=Mock(),
        ):
            launcher._populate_mod_dropdown(Mock())

        self.assertEqual(
            [call.kwargs["text"] for call in checkbutton.call_args_list],
            ["Voxy", "└─ Voxy Worldgen"],
        )
        self.assertIn("Lithium", [call.kwargs["text"] for call in label.call_args_list])

    def test_disabling_parent_unchecks_and_disables_addon_checkbox(self):
        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.root = Mock()
        launcher.mod_entries = mod_installer.parse_entries([
            "V https://modrinth.com/mod/voxy",
            "V1 https://modrinth.com/mod/voxy-worldgen",
        ])
        parent_variable = Mock()
        parent_variable.get.return_value = False
        child_variable = Mock()
        child_variable.get.return_value = True
        child_variable.set.side_effect = lambda value: setattr(
            child_variable.get, "return_value", value,
        )
        launcher.mod_group_vars = {"V": parent_variable, "V1": child_variable}
        launcher.disabled_mods = set()
        child_checkbox = Mock()
        launcher.mod_addon_checkbuttons = [("V", "V1", child_checkbox)]

        with patch.object(gui, "save_disabled_mods"):
            launcher._save_mod_preferences()

        self.assertFalse(child_variable.get())
        child_checkbox.configure.assert_called_once_with(state="disabled")
        self.assertEqual(launcher.disabled_mods, {"voxy"})

        parent_variable.get.return_value = True
        with patch.object(gui, "save_disabled_mods"):
            launcher._save_mod_preferences()

        self.assertTrue(child_variable.get())
        child_checkbox.configure.assert_called_with(state="normal")

        child_variable.set(False)
        with patch.object(gui, "save_disabled_mods"):
            launcher._save_mod_preferences()
        self.assertEqual(launcher.disabled_mods, {"voxy-worldgen"})

        parent_variable.get.return_value = False
        with patch.object(gui, "save_disabled_mods"):
            launcher._save_mod_preferences()
        parent_variable.get.return_value = True
        with patch.object(gui, "save_disabled_mods"):
            launcher._save_mod_preferences()
        self.assertFalse(child_variable.get())

    def test_mod_dropdown_scrolls_when_more_than_seven_mods_are_visible(self):
        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.root = Mock()
        launcher.mod_config_error = None
        launcher.mod_entries = mod_installer.parse_entries([
            f"https://modrinth.com/mod/mod-{index}"
            for index in range(8)
        ])
        launcher.mod_group_vars = {}
        launcher._modrinth_link_photo = object()

        canvas = Mock()
        canvas.create_window.return_value = "mod-list-window"
        list_frame = Mock()
        list_frame.winfo_reqheight.return_value = 300
        list_frame.winfo_reqwidth.return_value = 480
        rows = []
        mod_label = Mock()
        mod_button = Mock()
        scrollbar = Mock()

        def create_frame(parent, **_kwargs):
            if parent is canvas:
                return list_frame
            if parent is list_frame:
                row = Mock()
                row.winfo_reqheight.return_value = 30
                rows.append(row)
                return row
            return Mock()

        with patch.object(gui.tk, "Label", return_value=mod_label), patch.object(
            gui.tk, "Frame", side_effect=create_frame,
        ), patch.object(
            gui.tk, "Canvas", return_value=canvas,
        ), patch.object(
            gui.ttk, "Scrollbar", return_value=scrollbar,
        ) as create_scrollbar, patch.object(
            gui.tk, "Button", return_value=mod_button,
        ):
            launcher._populate_mod_dropdown(Mock())

        self.assertEqual(len(rows), 8)
        canvas.configure.assert_any_call(width=480, height=210)
        canvas.itemconfigure.assert_called_with(
            "mod-list-window",
            width=480,
        )
        create_scrollbar.assert_called_once()
        self.assertEqual(
            create_scrollbar.call_args.kwargs,
            {
                "orient": "vertical",
                "command": canvas.yview,
                "style": "Mods.Vertical.TScrollbar",
            },
        )
        scroll_handler = rows[0].bind.call_args.args[1]
        self.assertIs(mod_label.bind.call_args.args[1], scroll_handler)
        self.assertIs(mod_button.bind.call_args.args[1], scroll_handler)
        scroll_handler(Mock(delta=-120))
        canvas.yview_scroll.assert_called_once_with(3, "units")

    def test_mod_dropdown_links_visible_mods_to_their_modrinth_pages(self):
        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.root = Mock()
        launcher.mod_config_error = None
        launcher.mod_entries = mod_installer.parse_entries([
            "V https://modrinth.com/mod/voxy",
            "V1 https://modrinth.com/mod/voxy-worldgen",
            "https://modrinth.com/mod/lithium",
        ])
        launcher.mod_group_vars = {}
        launcher._modrinth_link_photo = object()

        with patch.object(gui.tk, "Label", return_value=Mock()), patch.object(
            gui.tk, "Frame", return_value=Mock(),
        ), patch.object(
            gui.tk, "Checkbutton", return_value=Mock(),
        ), patch.object(
            gui.tk, "Button", return_value=Mock(),
        ) as button, patch.object(
            gui.tk, "BooleanVar", return_value=Mock(),
        ), patch.object(gui.webbrowser, "open", return_value=True) as open_url:
            launcher._populate_mod_dropdown(Mock())

            self.assertEqual(button.call_count, 3)
            for call in button.call_args_list:
                self.assertIs(call.kwargs["image"], launcher._modrinth_link_photo)
                call.kwargs["command"]()

        self.assertEqual(
            [call.args[0] for call in open_url.call_args_list],
            [
                "https://modrinth.com/mod/voxy",
                "https://modrinth.com/mod/voxy-worldgen",
                "https://modrinth.com/mod/lithium",
            ],
        )

    def test_mod_checkbox_does_not_close_dropdown(self):
        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.root = Mock()
        launcher.mod_config_error = None
        launcher.mod_entries = mod_installer.parse_entries([
            "V https://modrinth.com/mod/voxy",
        ])
        launcher.mod_group_vars = {}
        launcher._modrinth_link_photo = object()
        popup = Mock()

        with patch.object(gui.tk, "Label", return_value=Mock()), patch.object(
            gui.tk, "Frame", return_value=Mock(),
        ), patch.object(
            gui.tk, "Checkbutton", return_value=Mock(),
        ) as checkbutton, patch.object(
            gui.tk, "Button", return_value=Mock(),
        ), patch.object(
            gui.tk, "BooleanVar", return_value=Mock(),
        ):
            launcher._populate_mod_dropdown(Mock())

        checkbutton.assert_called_once()
        self.assertEqual(
            checkbutton.call_args.kwargs["command"],
            launcher._save_mod_preferences,
        )
        launcher.mods_popup = popup
        launcher._toggle_mod_dropdown()
        popup.destroy.assert_called_once_with()
        self.assertIsNone(launcher.mods_popup)

    def test_disabled_mod_preferences_restore_and_save_optional_selection(self):
        entries = mod_installer.parse_entries([
            "V https://modrinth.com/mod/voxy",
            "V1 https://modrinth.com/mod/voxy-worldgen",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "disabled_mods.json"
            with patch.dict(os.environ, {"LOCALAPPDATA": temp_dir}):
                self.assertEqual(
                    gui.mod_preferences_path(),
                    Path(temp_dir) / "StodoMcLauncher" / "disabled_mods.json",
                )
            gui.save_disabled_mods({"voxy"}, path)
            disabled_mods = gui.load_disabled_mods(path)

        self.assertEqual(disabled_mods, {"voxy"})

        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.root = Mock()
        launcher.mod_entries = entries
        launcher.disabled_mods = disabled_mods
        parent_variable = Mock()
        parent_variable.get.return_value = False
        child_variable = Mock()
        child_variable.get.return_value = True
        with patch.object(
            gui.tk, "BooleanVar", side_effect=[parent_variable, child_variable],
        ) as boolean_var:
            launcher._initialize_mod_group_vars()

        self.assertEqual(
            [call.kwargs["value"] for call in boolean_var.call_args_list],
            [False, True],
        )
        with patch.object(gui, "save_disabled_mods") as save_preferences:
            launcher._save_mod_preferences()

        save_preferences.assert_called_once_with(
            {"voxy"}, enabled_groups=set(),
        )

    def test_default_disabled_mod_can_be_enabled_and_persisted(self):
        entries = mod_installer.parse_entries([
            "-P https://modrinth.com/mod/purescale/versions",
        ])
        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.root = Mock()
        launcher.mod_entries = entries
        launcher.disabled_mods = set()
        launcher.enabled_mod_groups = set()
        variable = Mock()
        variable.get.return_value = True
        with patch.object(gui.tk, "BooleanVar", return_value=variable) as boolean_var:
            launcher._initialize_mod_group_vars()

        boolean_var.assert_called_once_with(master=launcher.root, value=False)
        self.assertEqual(
            launcher.mod_group_vars["P"].get(),
            True,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "disabled_mods.json"
            with patch.object(gui, "mod_preferences_path", return_value=path):
                launcher._save_mod_preferences()
            self.assertEqual(gui.load_mod_preferences(path), (set(), {"P"}))

    def test_open_mod_dropdown_tracks_button_position(self):
        launcher = gui.StodoLauncher.__new__(gui.StodoLauncher)
        launcher.mods_header = Mock()
        launcher.mods_header.after_idle.side_effect = lambda callback: callback()
        launcher.mods_button = Mock()
        launcher.mods_button.winfo_x.return_value = 300
        launcher.mods_button.winfo_y.return_value = 50
        launcher.mods_button.winfo_width.return_value = 100
        launcher.mods_button.winfo_height.return_value = 30
        launcher.mods_popup = Mock()
        launcher.mods_popup.winfo_reqwidth.return_value = 200

        launcher._reposition_mod_dropdown()
        launcher.mods_button.winfo_x.return_value = 600
        launcher.mods_button.winfo_y.return_value = 250
        launcher._reposition_mod_dropdown(Mock(widget=launcher.mods_header))

        self.assertEqual(
            [call.kwargs for call in launcher.mods_popup.place.call_args_list],
            [
                {"in_": launcher.mods_header, "x": 200, "y": 80},
                {"in_": launcher.mods_header, "x": 500, "y": 280},
            ],
        )
        launcher.mods_header.after_idle.assert_called_once_with(
            launcher._reposition_mod_dropdown,
        )

    def test_invalid_entry_is_reported_as_an_error(self):
        with self.assertRaisesRegex(ValueError, "Ungültiger Mod-Eintrag"):
            mod_installer.parse_entries(["bad/mod/path"])

    def test_failed_mods_are_returned_without_console_output(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as output_dir:
            with patch.object(mod_installer, "find_version", return_value=None):
                with redirect_stdout(output):
                    failed = mod_installer.install_mods(
                        ["clientsort"],
                        "1.21.1",
                        Path(output_dir),
                    )

        self.assertEqual(failed, ["clientsort"])
        self.assertEqual(output.getvalue(), "")

    def test_find_version_matches_exact_version_number_or_id(self):
        versions = [
            {"id": "version-id-1", "version_number": "1.0.0"},
            {"id": "version-id-2", "version_number": "2.0.0"},
        ]
        with patch.object(mod_installer, "api_get", return_value=versions):
            self.assertEqual(
                mod_installer.find_version("project", "1.21.1", "2.0.0"),
                versions[1],
            )
            self.assertEqual(
                mod_installer.find_version("project", "1.21.1", "version-id-1"),
                versions[0],
            )

    def test_listed_dependency_is_not_installed_automatically(self):
        versions = {
            "parent": {
                "project_id": "parent-id",
                "dependencies": [
                    {"dependency_type": "required", "project_id": "listed-id"},
                    {"dependency_type": "required", "project_id": "automatic-id"},
                ],
            },
            "listed-dependency": {"project_id": "listed-id", "dependencies": []},
            "automatic-id": {"project_id": "automatic-id", "dependencies": []},
        }

        with tempfile.TemporaryDirectory() as output_dir, patch.object(
            mod_installer,
            "find_version",
            side_effect=lambda project, _mc_version, _pin=None: versions[project],
        ) as find_version, patch.object(mod_installer, "download"):
            failed = mod_installer.install_mods(
                [
                    "parent",
                    "https://modrinth.com/mod/listed-dependency/version/2.0",
                ],
                "1.21.1",
                Path(output_dir),
            )

        self.assertEqual(failed, [])
        self.assertEqual(
            [call.args for call in find_version.call_args_list],
            [
                ("parent", "1.21.1", None),
                ("listed-dependency", "1.21.1", "2.0"),
                ("automatic-id", "1.21.1"),
            ],
        )

    def test_listed_dependency_is_not_queued_when_its_pin_is_unavailable(self):
        versions = {
            "parent": {
                "project_id": "parent-id",
                "dependencies": [
                    {"dependency_type": "required", "project_id": "listed-id"},
                ],
            },
        }

        with tempfile.TemporaryDirectory() as output_dir, patch.object(
            mod_installer,
            "find_version",
            side_effect=lambda project, _mc_version, _pin=None: versions.get(project),
        ) as find_version, patch.object(
            mod_installer,
            "api_get",
            return_value={"id": "listed-id"},
        ), patch.object(mod_installer, "download"):
            failed = mod_installer.install_mods(
                [
                    "parent",
                    "https://modrinth.com/mod/listed-dependency/version/missing",
                ],
                "1.21.1",
                Path(output_dir),
            )

        self.assertEqual(failed, ["listed-dependency"])
        self.assertEqual(
            [call.args[0] for call in find_version.call_args_list],
            ["parent", "listed-dependency"],
        )


if __name__ == "__main__":
    unittest.main()
