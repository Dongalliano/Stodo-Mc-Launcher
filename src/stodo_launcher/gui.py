import ctypes
import json
import math
import os
import queue
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk

from PIL import Image, ImageDraw, ImageEnhance, ImageOps, ImageTk
import minecraft_launcher_lib as mll
from portablemc import base as portablemc_base
from portablemc import fabric as portablemc_fabric

from . import mod_installer, shortcuts, updater
from .fabric_installer import (
    install_recommended_fabric,
    is_fabric_profile_id,
    parse_recommended_fabric_version,
)


ROOT_DIR = (
    Path(getattr(sys, "_MEIPASS"))
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[2]
)

COLORS = {
    "background": "#11161d",
    "panel": "#191f27",
    "panel_light": "#242c36",
    "overlay": "#19212a",
    "accent": "#128a59",
    "accent_hover": "#18a66c",
    "accent_light": "#75c994",
    "text": "#f7f8fa",
    "muted": "#a9b0bd",
    "line": "#293142",
    "warning": "#f3ce68",
    "success": "#7abf54",
    "danger": "#e36c61",
    "danger_hover": "#c65349",
    "disabled": "#777d77",
}

MOD_DROPDOWN_VISIBLE_ROWS = 7

STATUS_FILE_ENV = "STODO_LAUNCHER_STATUS_FILE"
GAME_MUTEX_NAME = "Local\\StodoMcLauncherGame"


def minecraft_directory():
    return Path(mll.utils.get_minecraft_directory())


def get_installed_fabric_versions(game_dir=None):
    game_dir = game_dir or minecraft_directory()
    versions = []
    for version in mll.utils.get_installed_versions(game_dir):
        version_id = version["id"]
        if not is_fabric_profile_id(version_id):
            continue
        version_json = game_dir / "versions" / version_id / (version_id + ".json")
        if version_json.exists():
            versions.append((version_json.stat().st_mtime, version_id))
    return [version for _, version in sorted(versions, reverse=True)]


def _load_server_config(local_error, remote_error):
    local_config = ROOT_DIR / "server.json"
    if not getattr(sys, "frozen", False) and local_config.is_file():
        try:
            return json.loads(local_config.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RuntimeError(local_error) from error
    else:
        request = urllib.request.Request(
            updater.SERVER_JSON_URL,
            headers={"User-Agent": "StodoMcLauncher"},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.load(response)
        except (OSError, TimeoutError, ValueError) as error:
            raise RuntimeError(remote_error) from error


def load_server_mod_entries():
    config = _load_server_config(
        "Die lokale Server-Modliste konnte nicht geladen werden.",
        "Die Server-Modliste konnte nicht geladen werden.",
    )

    if not isinstance(config, dict) or not isinstance(config.get("mods"), list):
        raise ValueError("Die Serverkonfiguration enthält keine gültige Mod-Liste.")

    mods = [mod for mod in config["mods"] if isinstance(mod, str)]
    return mod_installer.parse_entries(mods)


def mod_display_name(entry):
    return entry.project.replace("-", " ").replace("_", " ").title()


def load_server_address():
    try:
        config = _load_server_config(
            "Die lokale Serverkonfiguration konnte nicht geladen werden.",
            "Die Serverkonfiguration konnte nicht geladen werden.",
        )
    except RuntimeError:
        return None

    address = config.get("ip") if isinstance(config, dict) else None
    return address if isinstance(address, str) and address.strip() else None


def load_recommended_fabric_version():
    config = _load_server_config(
        "Die lokale Serverkonfiguration konnte nicht geladen werden.",
        "Die Serverkonfiguration konnte nicht geladen werden.",
    )
    if not isinstance(config, dict):
        raise ValueError("Die Serverkonfiguration enthält keine gültige Fabric-Version.")
    return parse_recommended_fabric_version(config.get("fabricLoader"))


class FabricInstallProgressHandler(portablemc_fabric.Handler):
    def __init__(self, events):
        self.events = events
        self.last_progress = None

    def loaded_hierarchy(self, hierarchy):
        self.events.put((
            "fabric_install_progress",
            f"Minecraft- und Fabric-Metadaten für {len(hierarchy)} Versionen werden geladen ...",
        ))

    def download_progress(self, count, total_count, size, total_size):
        if total_size > 0:
            percent = min(100, size * 100 // total_size)
            status = f"Fabric wird installiert ... {percent}%"
        elif total_count > 0:
            percent = min(100, count * 100 // total_count)
            status = f"Fabric wird installiert ... {percent}%"
        else:
            status = "Fabric wird installiert ..."
        if status != self.last_progress:
            self.last_progress = status
            self.events.put(("fabric_install_progress", status))


def query_server_status(address):
    encoded_address = urllib.parse.quote(address.strip(), safe="")
    status_urls = (
        f"https://api.mcstatus.io/v2/status/java/{encoded_address}",
        f"https://api.mcsrvstat.us/3/{encoded_address}",
    )
    errors = []
    online_without_players = None
    offline_status = None

    for url in status_urls:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "StodoMcLauncher", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                payload = response.read(512 * 1024 + 1)
            if len(payload) > 512 * 1024:
                raise ValueError("Die Serverstatus-Antwort ist zu groß.")
            data = json.loads(payload)
        except (OSError, TimeoutError, ValueError) as error:
            errors.append(error)
            continue

        if not isinstance(data, dict):
            continue
        players = data.get("players")
        if data.get("online") is True:
            if isinstance(players, dict) and isinstance(players.get("online"), int):
                return data
            online_without_players = online_without_players or data
        else:
            offline_status = data

    if online_without_players is not None:
        return online_without_players
    if offline_status is not None:
        return offline_status
    if errors:
        raise errors[-1]
    return None


def mod_preferences_path():
    local_app_data = os.environ.get("LOCALAPPDATA")
    base_dir = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return base_dir / "StodoMcLauncher" / "disabled_mods.json"


def load_disabled_mods(path=None):
    return load_mod_preferences(path)[0]


def load_mod_preferences(path=None):
    path = Path(path) if path is not None else mod_preferences_path()
    if not path.exists():
        return set(), set()

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeError("Die gespeicherten Mod-Einstellungen konnten nicht geladen werden.") from error

    disabled_mods = data.get("disabled_mods") if isinstance(data, dict) else None
    if not isinstance(disabled_mods, list) or any(
        not isinstance(project, str) for project in disabled_mods
    ):
        raise RuntimeError("Die gespeicherten Mod-Einstellungen sind ungültig.")
    enabled_groups = data.get("enabled_groups", [])
    if not isinstance(enabled_groups, list) or any(
        not isinstance(group, str) for group in enabled_groups
    ):
        raise RuntimeError("Die gespeicherten Mod-Einstellungen sind ungültig.")
    return (
        {project.lower() for project in disabled_mods},
        {group.upper() for group in enabled_groups},
    )


def save_disabled_mods(disabled_mods, path=None, enabled_groups=None):
    path = Path(path) if path is not None else mod_preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    preferences = {"disabled_mods": sorted(disabled_mods)}
    if enabled_groups is not None:
        preferences["enabled_groups"] = sorted(enabled_groups)
    path.write_text(
        json.dumps(preferences, indent=2) + "\n",
        encoding="utf-8",
    )


def launch_command(fabric_version, disabled_mod_groups=None, enabled_mod_groups=None):
    if getattr(sys, "frozen", False):
        command = [sys.executable, "--backend", "--fabric-version", fabric_version]
    else:
        launcher_script = ROOT_DIR / "main.py"
        if not launcher_script.exists():
            raise FileNotFoundError("Die Startdatei main.py wurde nicht gefunden.")
        command = [
            sys.executable,
            str(launcher_script),
            "--backend",
            "--fabric-version",
            fabric_version,
        ]

    if disabled_mod_groups:
        command.extend(["--disabled-mod-groups", *sorted(disabled_mod_groups)])
    if enabled_mod_groups:
        command.extend(["--enabled-mod-groups", *sorted(enabled_mod_groups)])
    return command


def _backend_process_environment(status_file):
    environment = os.environ.copy()
    environment[STATUS_FILE_ENV] = str(status_file)
    if getattr(sys, "frozen", False):
        environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return environment


def _backend_working_directory():
    if getattr(sys, "frozen", False):
        return Path.home()
    return ROOT_DIR


def _minecraft_is_running():
    if os.name != "nt":
        return False

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    kernel32.OpenMutexW.argtypes = [
        ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p,
    ]
    handle = kernel32.OpenMutexW(0x00100000, False, GAME_MUTEX_NAME)
    if not handle:
        error = ctypes.get_last_error()
        if error == 2:
            return False
        raise ctypes.WinError(error)

    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.CloseHandle(handle)
    return True


def _rounded_rectangle_points(width, height, radius, rounded_corners):
    left = top = 0.75
    right, bottom = width - 0.75, height - 0.75
    radius = min(radius, (right - left) / 2, (bottom - top) / 2)
    points = []
    corners = (
        ("top_left", left + radius, top + radius, 180, (left, top)),
        ("top_right", right - radius, top + radius, 270, (right, top)),
        ("bottom_right", right - radius, bottom - radius, 0, (right, bottom)),
        ("bottom_left", left + radius, bottom - radius, 90, (left, bottom)),
    )
    for name, center_x, center_y, start_angle, square_point in corners:
        if name in rounded_corners:
            for step in range(7):
                angle = math.radians(start_angle + step * 15)
                points.extend((
                    center_x + radius * math.cos(angle),
                    center_y + radius * math.sin(angle),
                ))
        else:
            points.extend(square_point)
    return points


class RoundedButton(tk.Canvas):
    def __init__(
        self,
        master,
        text,
        command=None,
        bg=COLORS["panel"],
        hover=COLORS["panel_light"],
        fg=COLORS["text"],
        height=40,
        width=None,
        font=("Segoe UI", 9, "bold"),
        padx=14,
        outline=COLORS["line"],
        radius=8,
    ):
        font_size = font[1] if isinstance(font, tuple) else 9
        character_width = font_size * 1.333 * 0.54
        text_width = len(text) * character_width
        if width is not None:
            text_width = max(text_width, width * character_width)
        self._requested_width = round(text_width + padx * 2)
        self._requested_height = height
        self._button_text = text
        self._command = command
        self._button_bg = bg
        self._hover_bg = hover
        self._foreground = fg
        self._disabled_foreground = COLORS["muted"]
        self._outline = outline
        self._radius = radius
        self._font = font
        self._state = "normal"
        self._hovered = False
        self._pressed = False
        self._cursor = "hand2" if command is not None else "arrow"
        super().__init__(
            master,
            width=self._requested_width,
            height=height,
            bg=master.cget("bg"),
            highlightthickness=0,
            bd=0,
            cursor=self._cursor,
            takefocus=command is not None,
        )
        self.bind("<Configure>", self._draw)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<space>", self._on_key_press)
        self.bind("<Return>", self._on_key_press)
        self._draw()

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        elif cnf is not None:
            return super().configure(cnf, **kwargs)
        if not kwargs:
            return super().configure()

        canvas_options = {}
        redraw = False
        for option, value in kwargs.items():
            if option == "text":
                self._button_text = value
                redraw = True
            elif option in ("bg", "background"):
                self._button_bg = value
                redraw = True
            elif option in ("activebackground", "hover"):
                self._hover_bg = value
                redraw = True
            elif option in ("fg", "foreground"):
                self._foreground = value
                redraw = True
            elif option == "disabledforeground":
                self._disabled_foreground = value
                redraw = True
            elif option == "outline":
                self._outline = value
                redraw = True
            elif option == "state":
                self._state = value
                redraw = True
                canvas_options["cursor"] = (
                    self._cursor if value != "disabled" else "arrow"
                )
            elif option == "cursor":
                self._cursor = value
                canvas_options["cursor"] = (
                    value if self._state != "disabled" else "arrow"
                )
            else:
                canvas_options[option] = value

        result = super().configure(**canvas_options) if canvas_options else None
        if redraw:
            self._draw()
        return result

    config = configure

    def _draw(self, _event=None):
        width = max(self.winfo_width(), self._requested_width)
        height = max(self.winfo_height(), self._requested_height)
        self.delete("all")
        disabled = self._state == "disabled"
        fill = self._button_bg
        if self._hovered and not disabled:
            fill = self._hover_bg
        outline = "#59616d" if disabled else self._outline
        foreground = self._disabled_foreground if disabled else self._foreground
        self.create_polygon(
            *_rounded_rectangle_points(
                width,
                height,
                self._radius,
                {"top_left", "top_right", "bottom_right", "bottom_left"},
            ),
            fill=fill,
            outline=outline,
            width=1,
            tags="button",
        )
        self.create_text(
            width / 2,
            height / 2,
            text=self._button_text,
            fill=foreground,
            font=self._font,
            tags="label",
        )

    def _on_enter(self, _event):
        self._hovered = True
        self._draw()

    def _on_leave(self, _event):
        self._hovered = False
        self._pressed = False
        self._draw()

    def _on_press(self, _event):
        if self._state != "disabled" and self._command is not None:
            self._pressed = True
            self.focus_set()
            self._draw()

    def _on_release(self, event):
        should_invoke = (
            self._pressed
            and self._state != "disabled"
            and self._command is not None
            and 0 <= event.x < self.winfo_width()
            and 0 <= event.y < self.winfo_height()
        )
        self._pressed = False
        self._draw()
        if should_invoke:
            self._command()

    def _on_key_press(self, _event):
        if self._state != "disabled" and self._command is not None:
            self._command()


class StodoLauncher:
    def __init__(self, root, current_version):
        self.root = root
        self.current_version = current_version
        with Image.open(ROOT_DIR / "assets" / "background.jpg") as background:
            self._background_image = ImageEnhance.Brightness(
                background.convert("RGB"),
            ).enhance(0.78)
        self._background_photo = None
        with Image.open(ROOT_DIR / "assets" / "link.ico") as link_icon:
            link_image = link_icon.convert("RGBA")
            link_image.thumbnail((18, 18), Image.Resampling.LANCZOS)
            self._modrinth_link_photo = ImageTk.PhotoImage(link_image, master=self.root)
        self.events = queue.Queue()
        self.process = None
        self.launching = False
        self.update_checking = getattr(sys, "frozen", False)
        self.pending_update = None
        self.update_replacement_scheduled = False
        self.last_backend_status = ""
        self.server_address = load_server_address()
        self.server_online = None
        self.server_status_label = None
        self.status_file = self._create_status_file()
        try:
            self.mod_entries = load_server_mod_entries()
            self.mod_config_error = None
        except (RuntimeError, ValueError) as error:
            self.mod_entries = []
            self.mod_config_error = str(error)
        try:
            self.disabled_mods, self.enabled_mod_groups = load_mod_preferences()
            self.mod_preferences_error = None
        except RuntimeError as error:
            self.disabled_mods = set()
            self.enabled_mod_groups = set()
            self.mod_preferences_error = str(error)
        self._initialize_mod_group_vars()
        self.game_status_error = False
        self.fabric_installing = False
        self.recommended_fabric_installed = False
        try:
            self.game_running = _minecraft_is_running()
        except OSError:
            self.game_running = False
            self.game_status_error = True
        self.state = "Bereit zum Spielen"
        try:
            self.fabric_versions = get_installed_fabric_versions()
            self.fabric_versions_error = False
        except Exception:
            self.fabric_versions = []
            self.fabric_versions_error = True
        self.fabric_version = tk.StringVar()
        self._make_window()
        self._make_layout()
        self.root.after_idle(self._start_server_status_check)
        self._sync_play_button()
        if self.game_running:
            self._set_status("Minecraft läuft")
        elif self.update_checking:
            self._set_status("Prüfe auf Launcher-Updates ...", COLORS["warning"])
        elif self.game_status_error:
            self._set_status("Spielstatus konnte nicht geprüft werden.", COLORS["danger"])
            self.root.after_idle(lambda: messagebox.showerror(
                "Status konnte nicht geprüft werden",
                "Der Minecraft-Status konnte nicht ermittelt werden. Der Start bleibt "
                "zur Sicherheit deaktiviert.",
                parent=self.root,
            ))
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        if self.fabric_versions_error:
            self.root.after_idle(lambda: messagebox.showerror(
                "Fehler beim Laden",
                "Die installierten Fabric-Versionen konnten nicht ermittelt werden.",
                parent=self.root,
            ))
        if self.mod_config_error:
            self.root.after_idle(lambda: messagebox.showerror(
                "Modliste konnte nicht geladen werden",
                self.mod_config_error,
                parent=self.root,
            ))
        if self.mod_preferences_error:
            self.root.after_idle(lambda: messagebox.showerror(
                "Mod-Einstellungen konnten nicht geladen werden",
                self.mod_preferences_error,
                parent=self.root,
            ))
        if self.update_checking:
            self.root.after_idle(self._start_update_check)
        self.root.after(350, self._poll)

    def _create_status_file(self):
        descriptor, path = tempfile.mkstemp(prefix="stodo-launcher-", suffix=".status")
        os.close(descriptor)
        return Path(path)

    def _make_window(self):
        self.root.title("Stodo Mc Launcher")
        self.root.geometry("1280x720")
        self.root.minsize(960, 620)
        self.root.configure(bg=COLORS["background"])
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Fabric.TCombobox", fieldbackground=COLORS["panel_light"],
            background=COLORS["panel_light"], foreground=COLORS["text"],
            arrowcolor=COLORS["accent_light"], bordercolor=COLORS["accent"],
            lightcolor=COLORS["accent"], darkcolor=COLORS["accent"],
            padding=(12, 9), arrowsize=14, relief="flat",
        )
        style.configure(
            "Mods.Vertical.TScrollbar",
            background=COLORS["panel_light"],
            darkcolor=COLORS["panel_light"],
            lightcolor=COLORS["panel_light"],
            troughcolor=COLORS["panel"],
            bordercolor=COLORS["line"],
            arrowcolor=COLORS["muted"],
            arrowsize=8,
            width=12,
            relief="flat",
        )
        style.map(
            "Mods.Vertical.TScrollbar",
            background=[
                ("pressed", COLORS["accent"]),
                ("active", COLORS["accent_light"]),
            ],
            arrowcolor=[("active", COLORS["text"])],
        )
        style.map(
            "Fabric.TCombobox",
            fieldbackground=[("readonly", COLORS["panel_light"])],
            foreground=[("readonly", COLORS["text"])],
            bordercolor=[("focus", COLORS["accent"])],
            lightcolor=[("focus", COLORS["accent"])],
            darkcolor=[("focus", COLORS["accent"])],
            arrowcolor=[("active", COLORS["accent_light"])],
        )
        self.root.option_add("*TCombobox*Listbox.background", COLORS["panel"])
        self.root.option_add("*TCombobox*Listbox.foreground", COLORS["text"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", COLORS["accent"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", COLORS["text"])
        self.root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 10))
        icon = ROOT_DIR / "assets" / "launcher_icon.ico"
        if icon.exists():
            try:
                self.root.iconbitmap(str(icon))
            except tk.TclError:
                pass

    def _make_layout(self):
        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(0, weight=1)

        self.content = tk.Frame(self.root, bg=COLORS["background"])
        self.content.grid(row=0, column=0, sticky="nsew")
        self.content.grid_rowconfigure(1, weight=1)
        self.content.grid_columnconfigure(0, weight=1)
        self._make_header()
        self._make_home()
        self._make_footer()

    def _make_header(self):
        header = tk.Frame(self.content, bg=COLORS["background"], height=76)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        tk.Label(
            header, text="STODO LAUNCHER BY DONGI", fg=COLORS["muted"],
            bg=COLORS["background"], font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(28, 0))
        self._make_mod_dropdown(header)
        tk.Frame(header, bg=COLORS["line"], height=1).place(
            relx=0,
            rely=1,
            relwidth=1,
            anchor="sw",
        )

    def _make_mod_dropdown(self, header):
        self.mods_popup = None
        self.mods_header = header
        self.mods_button = RoundedButton(
            header,
            text="MODS  ▾",
            command=self._toggle_mod_dropdown,
            bg=COLORS["panel"],
            hover=COLORS["panel_light"],
            height=40,
            width=11,
            font=("Segoe UI", 9, "bold"),
            outline=COLORS["line"],
        )
        self.mods_button.pack(side="right", padx=(10, 28), pady=18)
        header.bind("<Configure>", self._reposition_mod_dropdown, add="+")

    def _initialize_mod_group_vars(self):
        self.mod_group_vars = {}
        for entry in self.mod_entries:
            group = entry.optional_group
            if group is None or group in self.mod_group_vars:
                continue
            members = [
                candidate for candidate in self.mod_entries
                if candidate.optional_group == group
            ]
            disabled = any(
                candidate.optional_group == group
                and candidate.project in self.disabled_mods
                for candidate in members
            )
            if group in getattr(self, "enabled_mod_groups", set()):
                enabled = True
            else:
                enabled = not disabled and all(
                    candidate.default_enabled for candidate in members
                )
            self.mod_group_vars[group] = tk.BooleanVar(
                master=self.root,
                value=enabled,
            )

    def _save_mod_preferences(self):
        self._sync_mod_addon_controls()
        disabled_mods = {
            entry.project for entry in self.mod_entries
            if entry.optional_group is not None
            and not self.mod_group_vars[entry.optional_group].get()
            and (
                entry.addon_for is None
                or self.mod_group_vars[entry.addon_for].get()
                or entry.project in self.disabled_mods
            )
        }
        enabled_groups = {
            group for group, variable in self.mod_group_vars.items()
            if variable.get()
            and any(
                entry.optional_group == group and not entry.default_enabled
                for entry in self.mod_entries
            )
        }
        self.disabled_mods = disabled_mods
        self.enabled_mod_groups = enabled_groups
        try:
            save_disabled_mods(disabled_mods, enabled_groups=enabled_groups)
        except OSError as error:
            messagebox.showerror(
                "Mod-Einstellungen konnten nicht gespeichert werden",
                str(error),
                parent=self.root,
            )

    def _sync_mod_addon_controls(self):
        parent_states = getattr(self, "mod_addon_parent_enabled", {})
        self.mod_addon_parent_enabled = parent_states
        for parent_group, child_group, checkbox in getattr(
            self, "mod_addon_checkbuttons", [],
        ):
            if parent_group is None or child_group is None:
                continue
            parent_variable = self.mod_group_vars.get(parent_group)
            parent_enabled = parent_variable is None or parent_variable.get()
            child_variable = self.mod_group_vars[child_group]
            if not parent_enabled:
                child_variable.set(False)
            elif parent_states.get(child_group) is False:
                child_is_disabled = any(
                    entry.optional_group == child_group
                    and entry.project in self.disabled_mods
                    for entry in self.mod_entries
                )
                child_variable.set(not child_is_disabled)
            checkbox.configure(state="normal" if parent_enabled else "disabled")
            self.mod_addon_parent_enabled[child_group] = parent_enabled

    def _toggle_mod_dropdown(self):
        if self.mods_popup is not None:
            self.mods_popup.destroy()
            self.mods_popup = None
            return

        popup = tk.Frame(
            self.content,
            bg=COLORS["panel"],
            highlightbackground=COLORS["line"],
            highlightthickness=1,
        )
        self._populate_mod_dropdown(popup)

        popup.update_idletasks()
        self.mods_popup = popup
        self._reposition_mod_dropdown()

    def _reposition_mod_dropdown(self, event=None):
        if event is not None and event.widget is not self.mods_header:
            return
        if event is not None:
            self.mods_header.after_idle(self._reposition_mod_dropdown)
            return
        if self.mods_popup is None:
            return

        x = self.mods_button.winfo_x() + self.mods_button.winfo_width() \
            - self.mods_popup.winfo_reqwidth()
        y = self.mods_button.winfo_y() + self.mods_button.winfo_height()
        self.mods_popup.place(in_=self.mods_header, x=max(0, x), y=y)
        self.mods_popup.lift()

    def _populate_mod_dropdown(self, panel):
        tk.Label(
            panel,
            text="SERVER MODS",
            fg=COLORS["muted"],
            bg=COLORS["panel"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            padx=12,
            pady=8,
        ).pack(fill="x")
        tk.Frame(panel, bg=COLORS["line"], height=1).pack(fill="x")

        if self.mod_config_error:
            tk.Label(
                panel,
                text="Modliste nicht verfügbar",
                fg=COLORS["muted"],
                bg=COLORS["panel"],
                font=("Segoe UI", 10),
                anchor="w",
                padx=12,
                pady=8,
            ).pack(fill="x")
        else:
            visible_entries = self.mod_entries
            self.mod_addon_checkbuttons = []
            self.mod_addon_parent_enabled = {}
            if not visible_entries:
                tk.Label(
                    panel,
                    text="Keine Mods konfiguriert",
                    fg=COLORS["muted"],
                    bg=COLORS["panel"],
                    font=("Segoe UI", 10),
                    anchor="w",
                    padx=12,
                    pady=8,
                ).pack(fill="x")

            rows_parent = panel
            list_frame = None
            canvas = None
            list_window = None
            if len(visible_entries) > MOD_DROPDOWN_VISIBLE_ROWS:
                scroll_container = tk.Frame(panel, bg=COLORS["panel"])
                scroll_container.pack(fill="both", expand=True)
                canvas = tk.Canvas(
                    scroll_container,
                    bg=COLORS["panel"],
                    highlightthickness=0,
                    borderwidth=0,
                )
                scrollbar = ttk.Scrollbar(
                    scroll_container,
                    orient="vertical",
                    command=canvas.yview,
                    style="Mods.Vertical.TScrollbar",
                )
                canvas.configure(yscrollcommand=scrollbar.set)
                scrollbar.pack(side="right", fill="y")
                canvas.pack(side="left", fill="both", expand=True)
                list_frame = tk.Frame(canvas, bg=COLORS["panel"])
                list_window = canvas.create_window(
                    (0, 0), window=list_frame, anchor="nw",
                )
                list_frame.bind(
                    "<Configure>",
                    lambda _event: canvas.configure(
                        scrollregion=canvas.bbox("all"),
                    ),
                )
                canvas.bind(
                    "<Configure>",
                    lambda event: canvas.itemconfigure(
                        list_window, width=event.width,
                    ),
                )
                rows_parent = list_frame

            wheel_delta = 0

            def scroll_mod_list(event):
                nonlocal wheel_delta
                if canvas is None:
                    return "break"
                wheel_delta += event.delta
                steps = int(wheel_delta / 120)
                wheel_delta -= steps * 120
                if steps:
                    canvas.yview_scroll(-steps * 3, "units")
                return "break"

            def bind_mousewheel(widget):
                if canvas is not None:
                    widget.bind("<MouseWheel>", scroll_mod_list)

            rows = []
            for entry in visible_entries:
                display_name = mod_display_name(entry)
                is_addon = entry.addon_for is not None
                row_label = f"└─ {display_name}" if is_addon else display_name
                row = tk.Frame(rows_parent, bg=COLORS["panel"])
                row.pack(fill="x")
                rows.append(row)
                if entry.optional_group is None:
                    selection_widget = tk.Label(
                        row,
                        text=row_label,
                        fg=COLORS["muted"],
                        bg=COLORS["panel"],
                        font=("Segoe UI", 10),
                        anchor="w",
                        padx=24 if is_addon else 12,
                        pady=6,
                    )
                    selection_widget.pack(side="left", fill="x", expand=True)
                else:
                    variable = self.mod_group_vars.get(entry.optional_group)
                    if variable is None:
                        members = [
                            candidate for candidate in self.mod_entries
                            if candidate.optional_group == entry.optional_group
                        ]
                        disabled = any(
                            candidate.project in getattr(self, "disabled_mods", set())
                            for candidate in members
                        )
                        enabled = (
                            entry.optional_group
                            in getattr(self, "enabled_mod_groups", set())
                            or (
                                not disabled
                                and all(candidate.default_enabled for candidate in members)
                            )
                        )
                        variable = tk.BooleanVar(master=self.root, value=enabled)
                        self.mod_group_vars[entry.optional_group] = variable
                    selection_widget = tk.Checkbutton(
                        row,
                        text=row_label,
                        variable=variable,
                        command=self._save_mod_preferences,
                        fg=COLORS["text"],
                        bg=COLORS["panel"],
                        activeforeground=COLORS["text"],
                        activebackground=COLORS["panel_light"],
                        selectcolor=COLORS["panel_light"],
                        relief="flat",
                        anchor="w",
                        cursor="hand2",
                        font=("Segoe UI", 10),
                        padx=24 if is_addon else 12,
                        pady=6,
                    )
                    selection_widget.pack(side="left", fill="x", expand=True)
                    if is_addon:
                        self.mod_addon_checkbuttons.append(
                            (entry.addon_for, entry.optional_group, selection_widget)
                        )

                modrinth_button = tk.Button(
                    row,
                    image=self._modrinth_link_photo,
                    command=lambda project=entry.project: self._open_modrinth_project(project),
                    fg=COLORS["text"],
                    bg=COLORS["panel"],
                    activebackground=COLORS["panel_light"],
                    relief="flat",
                    bd=0,
                    cursor="hand2",
                    padx=8,
                    pady=4,
                )
                modrinth_button.pack(side="right", padx=(4, 8), pady=2)
                bind_mousewheel(row)
                bind_mousewheel(selection_widget)
                bind_mousewheel(modrinth_button)

            self._sync_mod_addon_controls()

            if canvas is not None:
                panel.update_idletasks()
                content_height = list_frame.winfo_reqheight()
                row_height = rows[0].winfo_reqheight()
                canvas.configure(
                    width=list_frame.winfo_reqwidth(),
                    height=min(
                        content_height,
                        row_height * MOD_DROPDOWN_VISIBLE_ROWS,
                    ),
                )
                canvas.itemconfigure(
                    list_window,
                    width=list_frame.winfo_reqwidth(),
                )

    def _open_modrinth_project(self, project):
        url = f"https://modrinth.com/mod/{urllib.parse.quote(project, safe='')}"
        try:
            opened = webbrowser.open(url)
        except OSError as error:
            messagebox.showerror(
                "Modrinth konnte nicht geöffnet werden",
                str(error),
                parent=self.root,
            )
            return
        if not opened:
            messagebox.showerror(
                "Modrinth konnte nicht geöffnet werden",
                "Es wurde kein Browser zum Öffnen des Modrinth-Links gefunden.",
                parent=self.root,
            )

    def _make_home(self):
        home = tk.Frame(self.content, bg=COLORS["background"])
        home.grid(row=1, column=0, sticky="nsew", padx=28, pady=(20, 14))
        home.grid_rowconfigure(1, weight=1)
        home.grid_columnconfigure(0, weight=1)

        intro = tk.Frame(home, bg=COLORS["background"])
        intro.grid(row=0, column=0, sticky="ew", pady=(0, 16))
        tk.Label(
            intro, text="SPIELER ONLINE", fg=COLORS["muted"],
            bg=COLORS["background"], font=("Segoe UI", 10),
        ).pack(anchor="w")
        self.server_status_label = tk.Label(
            intro, text="Spieler werden geladen ...", fg=COLORS["text"],
            bg=COLORS["background"], font=("Segoe UI", 25, "bold"),
        )
        self.server_status_label.pack(anchor="w", pady=(3, 0))

        cards = tk.Frame(home, bg=COLORS["background"])
        cards.grid(row=1, column=0, sticky="nsew")
        cards.grid_rowconfigure(0, weight=1)
        cards.grid_columnconfigure(0, weight=1)

        self.hero = tk.Frame(
            cards,
            bg=COLORS["background"],
        )
        self.hero.grid(row=0, column=0, sticky="nsew")
        self.hero.grid_rowconfigure(0, weight=1)
        self.hero.grid_columnconfigure(0, weight=1)
        self.scene = tk.Canvas(
            self.hero, bg=COLORS["background"], highlightthickness=0, bd=0,
        )
        self.scene.grid(row=0, column=0, sticky="nsew")
        self.scene.bind("<Configure>", self._draw_background)

        self.hero_copy = tk.Frame(
            self.scene, bg=COLORS["overlay"], highlightbackground=COLORS["line"],
            highlightthickness=1,
        )
        self.scene.create_window(28, 27, window=self.hero_copy, anchor="nw", tags="copy")
        copy_header = tk.Frame(self.hero_copy, bg=COLORS["overlay"])
        copy_header.pack(anchor="w", padx=20, pady=(16, 0))
        tk.Frame(
            copy_header, bg=COLORS["accent"], width=3, height=16,
        ).pack(side="left", padx=(0, 8))
        tk.Label(
            copy_header, text="SERVER MODPACK", fg=COLORS["accent_light"],
            bg=COLORS["overlay"], font=("Segoe UI", 9, "bold"),
        ).pack(side="left")
        tk.Label(
            self.hero_copy, text="Die mods sind nicht selber wählbar,\nsondern werden vom Server vorgegeben.",
            fg=COLORS["text"], bg=COLORS["overlay"], justify="left",
            font=("Segoe UI", 18, "bold"),
        ).pack(anchor="w", padx=20, pady=(12, 18))

        controls = tk.Canvas(
            self.hero,
            bg=COLORS["background"],
            height=104,
            highlightthickness=0,
            bd=0,
        )
        controls.grid(row=1, column=0, sticky="ew")
        controls.grid_propagate(False)
        self.controls_content = tk.Frame(controls, bg=COLORS["panel"])
        self.controls_window = controls.create_window(
            10,
            0,
            anchor="nw",
            window=self.controls_content,
            width=1,
            height=104,
        )
        controls.bind("<Configure>", self._draw_controls_background)
        game_info = tk.Frame(self.controls_content, bg=COLORS["panel"])
        game_info.pack(side="left", fill="y", padx=(10, 20), pady=18)
        tk.Label(
            game_info, text="MINECRAFT", fg=COLORS["text"],
            bg=COLORS["panel"], font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w")
        tk.Label(
            game_info, text="Java Edition  ·  Fabric", fg=COLORS["muted"],
            bg=COLORS["panel"], font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(5, 0))
        picker = tk.Frame(self.controls_content, bg=COLORS["panel"])
        picker.pack(side="left", fill="y", pady=17)
        picker_heading = tk.Frame(picker, bg=COLORS["panel"])
        picker_heading.pack(fill="x", pady=(0, 5))
        tk.Label(
            picker_heading, text="FABRIC VERSION", fg=COLORS["muted"],
            bg=COLORS["panel"], font=("Segoe UI", 8, "bold"),
        ).pack(side="left")
        self.install_recommended_button = self._button(
            picker_heading, "EMPFEHLUNG INSTALLIEREN", self._install_recommended_fabric,
            bg=COLORS["panel_light"], hover=COLORS["line"], height=23, width=28,
            padx=8, font=("Segoe UI", 8, "bold"),
        )
        self.install_recommended_button.pack(side="right")
        self.fabric_picker = ttk.Combobox(
            picker, textvariable=self.fabric_version, state="readonly",
            values=self.fabric_versions or ("Keine Fabric-Version gefunden",),
            width=30, style="Fabric.TCombobox",
        )
        self.fabric_picker.pack(side="left")
        self.fabric_picker.bind(
            "<<ComboboxSelected>>",
            lambda _event: self.fabric_picker.selection_clear(),
        )
        if self.fabric_versions:
            self.fabric_picker.current(0)
        else:
            self.fabric_version.set("Keine Fabric-Version gefunden")
            self.fabric_picker.configure(state="disabled")
        self.fabric_refresh_button = self._button(
            picker, "↻", self._refresh_fabric_versions,
            bg=COLORS["panel_light"], hover=COLORS["line"], width=3,
            height=39, padx=8, font=("Segoe UI", 11, "bold"),
        )
        self.fabric_refresh_button.pack(side="left", padx=(8, 0), fill="y")
        self.play_button = self._button(
            self.controls_content,
            "▶   SPIELEN",
            self._launch,
            bg=COLORS["accent"],
            hover=COLORS["accent_hover"],
            height=56,
            width=24,
            padx=18,
            outline="#36b981",
            font=("Segoe UI", 12, "bold"),
        )
        self.play_button.pack(side="right", padx=10, pady=20)
        if not self.fabric_versions:
            self.play_button.configure(state="disabled")
            self.state = "Fabric installieren, um zu spielen"

    def _make_footer(self):
        footer = tk.Frame(self.content, bg=COLORS["background"], height=48)
        footer.grid(row=2, column=0, sticky="ew")
        footer.grid_propagate(False)
        tk.Frame(footer, bg=COLORS["line"], height=1).pack(fill="x")
        self.status_dot = tk.Canvas(
            footer, width=12, height=12, bg=COLORS["background"], highlightthickness=0,
        )
        self.status_dot.pack(side="left", padx=(25, 7), pady=15)
        self.status_dot.create_oval(2, 2, 10, 10, fill=COLORS["success"], outline="")
        self.status_label = tk.Label(
            footer, text=self.state, fg=COLORS["muted"], bg=COLORS["background"],
            font=("Segoe UI", 9),
        )
        self.status_label.pack(side="left", pady=12)
        self.version_label = tk.Label(
            footer, text=f"Version {self.current_version}", fg=COLORS["muted"],
            bg=COLORS["background"], font=("Segoe UI", 9),
        )
        self.uninstall_button = self._button(
            footer, "DEINSTALLIEREN", self._uninstall_launcher,
            bg=COLORS["background"], hover="#251b20", fg=COLORS["danger"],
            height=30, outline=COLORS["danger"],
            font=("Segoe UI", 8, "bold"),
        )
        self.uninstall_button.pack(side="right", padx=(0, 25), pady=5)
        if os.name != "nt" or not getattr(sys, "frozen", False):
            self.uninstall_button.configure(state="disabled", cursor="arrow")
        self.version_label.pack(side="right", padx=(7, 25), pady=12)

    def _button(self, parent, text, command, bg, hover, fg=COLORS["text"], height=40,
                width=None, font=("Segoe UI", 9, "bold"), padx=14,
                outline=COLORS["line"]):
        return RoundedButton(
            parent,
            text=text,
            command=command,
            bg=bg,
            hover=hover,
            fg=fg,
            height=height,
            width=width,
            font=font,
            padx=padx,
            outline=outline,
        )

    def _draw_background(self, event):
        canvas = event.widget
        width, height = event.width, event.height
        if width < 1 or height < 1:
            return
        fitted_image = ImageOps.fit(
            self._background_image,
            (width, height),
            method=Image.Resampling.LANCZOS,
        ).convert("RGBA")
        radius = 12
        mask = Image.new("L", (width, height), 0)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.rounded_rectangle(
            (0, 0, width - 1, height + radius),
            radius=radius,
            fill=255,
        )
        fitted_image.putalpha(mask)
        ImageDraw.Draw(fitted_image).rounded_rectangle(
            (0, 0, width - 1, height + radius),
            radius=radius,
            outline=COLORS["line"],
            width=1,
        )
        self._background_photo = ImageTk.PhotoImage(fitted_image, master=self.root)
        canvas.delete("background")
        canvas.create_image(
            0, 0, image=self._background_photo, anchor="nw", tags="background",
        )
        canvas.tag_lower("background")
        canvas.tag_raise("copy")

    def _draw_controls_background(self, event):
        canvas = event.widget
        canvas.delete("controls-background")
        canvas.create_polygon(
            *_rounded_rectangle_points(
                event.width,
                event.height,
                12,
                {"bottom_left", "bottom_right"},
            ),
            fill=COLORS["panel"],
            outline=COLORS["line"],
            width=1,
            tags="controls-background",
        )
        canvas.tag_lower("controls-background")
        canvas.coords(self.controls_window, 10, 0)
        canvas.itemconfigure(
            self.controls_window,
            width=max(1, event.width - 20),
            height=event.height,
        )

    def _set_status(self, text, color=COLORS["success"]):
        self.state = text
        self.status_label.configure(text=text)
        self.status_dot.delete("all")
        self.status_dot.create_oval(2, 2, 10, 10, fill=color, outline="")

    def _sync_play_button(self):
        can_install_fabric = (
            not getattr(self, "fabric_installing", False)
            and not getattr(self, "recommended_fabric_installed", False)
            and not self.game_running
            and not self.game_status_error
            and not self.launching
            and self.process is None
            and not self.update_checking
            and self.pending_update is None
        )
        if hasattr(self, "install_recommended_button"):
            self.install_recommended_button.configure(
                state="normal" if can_install_fabric else "disabled",
            )
        if hasattr(self, "fabric_refresh_button"):
            self.fabric_refresh_button.configure(
                state="disabled" if getattr(self, "fabric_installing", False) else "normal",
            )

        if hasattr(self, "uninstall_button"):
            can_uninstall = (
                os.name == "nt"
                and getattr(sys, "frozen", False)
                and not self.game_running
                and not self.game_status_error
                and not self.launching
                and self.process is None
                and not getattr(self, "fabric_installing", False)
            )
            self.uninstall_button.configure(
                state="normal" if can_uninstall else "disabled",
                cursor="hand2" if can_uninstall else "arrow",
            )

        if self.game_running:
            self.play_button.configure(
                state="disabled", text="SPIEL LÄUFT",
                bg=COLORS["disabled"], activebackground=COLORS["disabled"],
                disabledforeground=COLORS["text"], cursor="arrow",
            )
        elif self.launching or self.process is not None:
            self.play_button.configure(
                state="disabled", text="WIRD GESTARTET ...",
                bg=COLORS["disabled"], activebackground=COLORS["disabled"],
                disabledforeground=COLORS["text"], cursor="arrow",
            )
        elif getattr(self, "fabric_installing", False):
            self.play_button.configure(
                state="disabled", text="FABRIC WIRD INSTALLIERT ...",
                bg=COLORS["disabled"], activebackground=COLORS["disabled"],
                disabledforeground=COLORS["text"], cursor="arrow",
            )
        elif self.update_checking or self.pending_update is not None:
            self.play_button.configure(
                state="disabled", text="UPDATE WIRD GEPRÜFT ...",
                bg=COLORS["disabled"], activebackground=COLORS["disabled"],
                disabledforeground=COLORS["text"], cursor="arrow",
            )
        elif self.game_status_error or not self.fabric_versions:
            self.play_button.configure(
                state="disabled", text="▶   SPIELEN",
                bg=COLORS["disabled"], activebackground=COLORS["disabled"],
                disabledforeground=COLORS["text"], cursor="arrow",
            )
        elif getattr(self, "server_online", None) is False:
            self.play_button.configure(
                state="disabled", text="SERVER OFFLINE",
                bg=COLORS["disabled"], activebackground=COLORS["disabled"],
                disabledforeground=COLORS["text"], cursor="arrow",
            )
        elif getattr(self, "server_online", None) is not True:
            self.play_button.configure(
                state="disabled", text="SERVER WIRD GEPRÜFT ...",
                bg=COLORS["disabled"], activebackground=COLORS["disabled"],
                disabledforeground=COLORS["text"], cursor="arrow",
            )
        else:
            self.play_button.configure(
                state="normal", text="▶   SPIELEN",
                bg=COLORS["accent"], activebackground=COLORS["accent_hover"],
                disabledforeground=COLORS["text"], cursor="hand2",
            )

    def _read_backend_status(self):
        try:
            status = self.status_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return
        if status and status != self.last_backend_status:
            self.last_backend_status = status
            self._set_status(status, COLORS["warning"])

    def _refresh_game_state(self):
        if os.name != "nt":
            return
        try:
            running = _minecraft_is_running()
        except OSError:
            if not self.game_status_error:
                self.game_status_error = True
                self._sync_play_button()
                self._set_status("Spielstatus konnte nicht geprüft werden.", COLORS["danger"])
                messagebox.showerror(
                    "Status konnte nicht geprüft werden",
                    "Der Minecraft-Status konnte nicht ermittelt werden. Der Start bleibt "
                    "zur Sicherheit deaktiviert.",
                    parent=self.root,
                )
            return

        was_running = self.game_running
        was_error = self.game_status_error
        self.game_status_error = False
        self.game_running = running
        if running != was_running or was_error:
            self._sync_play_button()
            if running:
                self._set_status("Minecraft läuft")
            elif self.process is None and not self.launching:
                self._set_status(
                    "Bereit zum Spielen" if self.fabric_versions
                    else "Fabric installieren, um zu spielen"
                )

    def _close(self):
        try:
            self.status_file.unlink()
        except FileNotFoundError:
            pass
        self.root.destroy()

    def _uninstall_launcher(self):
        if not self._uninstall_is_safe():
            return

        confirmed = messagebox.askyesno(
            "Launcher deinstallieren",
            "Möchtest du Stodo Mc Launcher wirklich deinstallieren?\n\n"
            "Der Launcher, seine lokalen Dateien, der Anmeldedaten-Cache und die "
            "Verknüpfungen werden gelöscht. Minecraft-Dateien, Mods und Welten "
            "bleiben erhalten.",
            parent=self.root,
        )
        if not confirmed or not self._uninstall_is_safe():
            return

        try:
            shortcuts.schedule_uninstall()
        except shortcuts.ShortcutError as error:
            messagebox.showerror(
                "Deinstallation fehlgeschlagen",
                str(error),
                parent=self.root,
            )
            return
        self._close()

    def _uninstall_is_safe(self):
        if self.launching or self.process is not None:
            messagebox.showwarning(
                "Deinstallation nicht möglich",
                "Bitte warte, bis der Launcher Minecraft gestartet hat, und versuche es dann erneut.",
                parent=self.root,
            )
            return False
        if getattr(self, "fabric_installing", False):
            messagebox.showwarning(
                "Deinstallation nicht möglich",
                "Warte, bis die Fabric-Installation abgeschlossen ist.",
                parent=self.root,
            )
            return False

        try:
            running = _minecraft_is_running()
        except OSError:
            self.game_status_error = True
            self._sync_play_button()
            messagebox.showerror(
                "Spielstatus konnte nicht geprüft werden",
                "Minecraft könnte noch laufen. Schließe das Spiel und versuche es erneut.",
                parent=self.root,
            )
            return False

        self.game_running = running
        self.game_status_error = False
        self._sync_play_button()
        if running:
            self._set_status("Minecraft läuft")
            messagebox.showwarning(
                "Deinstallation nicht möglich",
                "Schließe Minecraft, bevor du den Launcher deinstallierst.",
                parent=self.root,
            )
            return False
        return True

    def _start_update_check(self):
        threading.Thread(target=self._check_for_update, daemon=True).start()

    def _start_server_status_check(self):
        if not self.server_address:
            self._set_server_status("Serveradresse nicht verfügbar")
            return
        threading.Thread(target=self._check_server_status, daemon=True).start()

    def _check_server_status(self):
        try:
            status = query_server_status(self.server_address)
        except (OSError, ConnectionError, TimeoutError, ValueError, json.JSONDecodeError):
            status = None

        if not isinstance(status, dict):
            self.events.put(("server_status", "Server aktuell nicht erreichbar"))
            self.events.put(("server_availability", None))
            return

        if status.get("online") is False:
            self.events.put(("server_status", "Server derzeit offline"))
            self.events.put(("server_availability", False))
            return

        server_online = status.get("online")
        if not isinstance(server_online, bool):
            server_online = None
        players = status.get("players")
        if not isinstance(players, dict):
            self.events.put(("server_status", "Spielerstatus nicht verfügbar"))
            self.events.put(("server_availability", server_online))
            return

        online = players.get("online")
        maximum = players.get("max")
        listed_players = players.get("list", players.get("sample", []))
        names = []
        if isinstance(listed_players, list):
            for player in listed_players:
                if isinstance(player, str):
                    names.append(player)
                elif isinstance(player, dict) and isinstance(player.get("name"), str):
                    names.append(player["name"])

        if names:
            count = online if isinstance(online, int) else len(names)
            text = f"{count:,}".replace(",", ".")
            text += ", ".join(names[:6])
            if len(names) > 6:
                text += " ..."
        elif isinstance(online, int):
            text = f"{online:,}".replace(",", ".")
            if isinstance(maximum, int):
                text += f" / {maximum:,}".replace(",", ".")
        else:
            text = "Spielerstatus nicht verfügbar"
        self.events.put(("server_status", text))
        self.events.put(("server_availability", server_online))

    def _set_server_status(self, text):
        if self.server_status_label is not None:
            self.server_status_label.configure(text=text)

    def _check_for_update(self):
        try:
            result = updater.prepare_update(
                self.current_version,
                Path(sys.executable),
                lambda text: self.events.put(("update_status", text)),
            )
        except updater.UpdateError as error:
            self.events.put(("update_error", str(error)))
        except Exception:
            self.events.put((
                "update_error",
                "Beim Prüfen des Launcher-Updates ist ein unerwarteter Fehler aufgetreten.",
            ))
        else:
            if result is None:
                self.events.put(("update_current", None))
            else:
                self.events.put(("update_ready", result))

    def _apply_pending_update(self):
        if (
            self.pending_update is None or self.update_replacement_scheduled
            or self.game_running or self.game_status_error or self.process is not None
            or self.launching
        ):
            return

        version, staged_path = self.pending_update
        try:
            updater.schedule_replacement(staged_path, Path(sys.executable))
        except updater.UpdateError as error:
            self.pending_update = None
            try:
                staged_path.unlink()
            except FileNotFoundError:
                pass
            self._sync_play_button()
            self._set_status(str(error), COLORS["danger"])
            messagebox.showerror("Launcher-Update", str(error), parent=self.root)
            return

        self.update_replacement_scheduled = True
        self._set_status(
            f"Launcher-Version {version} wird installiert. Der Launcher startet neu ...",
            COLORS["warning"],
        )
        self._close()

    def _launch(self):
        if (
            self.process is not None or self.launching or self.game_running
            or getattr(self, "fabric_installing", False)
            or self.game_status_error or self.update_checking
            or self.pending_update is not None
            or getattr(self, "server_online", None) is not True
        ):
            return
        if self.mod_config_error:
            messagebox.showerror(
                "Modliste nicht verfügbar",
                self.mod_config_error,
                parent=self.root,
            )
            return
        try:
            selected_version = self.fabric_version.get()
            if selected_version not in self.fabric_versions:
                raise ValueError("Installiere zuerst ein Fabric-Profil.")
            disabled_groups = {
                group for group, variable in self.mod_group_vars.items()
                if not variable.get()
            }
            enabled_groups = {
                group for group, variable in self.mod_group_vars.items()
                if variable.get()
                and any(
                    entry.optional_group == group and not entry.default_enabled
                    for entry in self.mod_entries
                )
            }
            command = launch_command(
                selected_version, disabled_groups, enabled_groups,
            )
        except (FileNotFoundError, OSError, ValueError) as error:
            message = str(error) if isinstance(error, (FileNotFoundError, ValueError)) else \
                "Der Launcherprozess konnte nicht gestartet werden."
            messagebox.showerror("Startfehler", message, parent=self.root)
            return

        self.launching = True
        self.last_backend_status = ""
        self.status_file.write_text("", encoding="utf-8")
        self._sync_play_button()
        self.fabric_picker.configure(state="disabled")
        self._set_status("Launcher wird vorbereitet ...", COLORS["warning"])
        threading.Thread(target=self._run_launcher, args=(command,), daemon=True).start()

    def _install_recommended_fabric(self):
        if (
            getattr(self, "fabric_installing", False)
            or getattr(self, "recommended_fabric_installed", False)
            or self.game_running or self.launching or self.process is not None
            or self.update_checking or self.pending_update is not None
        ):
            return

        self.fabric_installing = True
        self.install_recommended_button.configure(
            state="disabled", text="PRÜFE ...",
        )
        self.fabric_picker.configure(state="disabled")
        self._sync_play_button()
        self._set_status("Prüfe empfohlene Fabric-Version ...", COLORS["warning"])
        try:
            threading.Thread(
                target=self._run_fabric_installation,
                name="fabric-installer",
                daemon=True,
            ).start()
        except RuntimeError as error:
            self.events.put(("fabric_install_error", str(error)))

    def _run_fabric_installation(self):
        try:
            minecraft_version, loader_version = load_recommended_fabric_version()
            profile_id, installed = install_recommended_fabric(
                minecraft_directory(),
                minecraft_version,
                loader_version,
                FabricInstallProgressHandler(self.events),
            )
        except (
            OSError,
            RuntimeError,
            ValueError,
            portablemc_base.Error,
        ) as error:
            self.events.put(("fabric_install_error", str(error)))
            return

        self.events.put((
            "fabric_install_complete",
            (profile_id, installed),
        ))

    def _restore_fabric_install_controls(self):
        self.fabric_installing = False
        self.install_recommended_button.configure(text="EMPFEHLUNG INSTALLIEREN")
        self.fabric_picker.configure(
            state="readonly" if self.fabric_versions else "disabled",
        )
        self._sync_play_button()

    def _refresh_fabric_versions(self):
        selected = self.fabric_version.get()
        try:
            self.fabric_versions = get_installed_fabric_versions()
        except Exception:
            messagebox.showerror(
                "Fehler beim Aktualisieren",
                "Die installierten Fabric-Versionen konnten nicht geladen werden.",
                parent=self.root,
            )
            return
        self.fabric_picker.configure(
            values=self.fabric_versions or ("Keine Fabric-Version gefunden",),
        )
        if self.fabric_versions:
            self.fabric_picker.configure(state="readonly")
            self.fabric_version.set(
                selected if selected in self.fabric_versions else self.fabric_versions[0]
            )
            self._sync_play_button()
            if not self.game_running and not self.launching and self.process is None:
                self._set_status("Fabric-Versionen aktualisiert")
        else:
            self.fabric_version.set("Keine Fabric-Version gefunden")
            self.fabric_picker.configure(state="disabled")
            self._sync_play_button()
            if not self.game_running and not self.launching and self.process is None:
                self._set_status("Fabric installieren, um zu spielen", COLORS["warning"])

    def _run_launcher(self, command):
        try:
            process = subprocess.Popen(
                command,
                cwd=str(_backend_working_directory()),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=_backend_process_environment(self.status_file),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.events.put(("started", process))
            return_code = process.wait()
            try:
                backend_status = self.status_file.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                backend_status = ""
            self.events.put(("exited", (return_code, backend_status)))
        except OSError:
            self.events.put(("error", "Der Launcherprozess konnte nicht gestartet werden."))

    def _poll(self):
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "started":
                self.process = value
                self.launching = False
                self._sync_play_button()
                self._set_status("Minecraft wird vorbereitet ...", COLORS["warning"])
            elif kind == "exited":
                self.process = None
                self.launching = False
                self._sync_play_button()
                self.fabric_picker.configure(
                    state="readonly" if self.fabric_versions else "disabled",
                )
                if isinstance(value, tuple):
                    return_code, backend_status = value
                else:
                    return_code, backend_status = value, ""
                if return_code == 0:
                    if not self.game_running:
                        self._set_status("Bereit zum Spielen")
                else:
                    self._set_status("Beim Start ist ein Fehler aufgetreten.", COLORS["danger"])
                    detail = backend_status[len("Fehler: "):] if backend_status.startswith("Fehler: ") else ""
                    messagebox.showerror(
                        "Startfehler",
                        detail or "Minecraft konnte nicht gestartet werden. Bitte versuche es erneut.",
                        parent=self.root,
                    )
            elif kind == "error":
                self.process = None
                self.launching = False
                self._sync_play_button()
                self.fabric_picker.configure(
                    state="readonly" if self.fabric_versions else "disabled",
                )
                self._set_status("Launcher konnte nicht gestartet werden.", COLORS["danger"])
                messagebox.showerror("Startfehler", value, parent=self.root)
            elif kind == "update_status":
                self._set_status(value, COLORS["warning"])
            elif kind == "update_current":
                self.update_checking = False
                self._sync_play_button()
                self._set_status(
                    "Minecraft läuft" if self.game_running
                    else "Der Launcher ist auf dem neuesten Stand."
                )
            elif kind == "update_error":
                self.update_checking = False
                self._sync_play_button()
                self._set_status(value, COLORS["warning"])
            elif kind == "update_ready":
                self.update_checking = False
                self.pending_update = value
                self._sync_play_button()
                if self.game_running:
                    self._set_status(
                        "Update bereit. Es wird nach dem Schließen von Minecraft installiert.",
                        COLORS["warning"],
                    )
                else:
                    self._set_status("Update wird vorbereitet ...", COLORS["warning"])
            elif kind == "fabric_install_progress":
                self._set_status(value, COLORS["warning"])
            elif kind == "fabric_install_error":
                self._restore_fabric_install_controls()
                self._set_status(
                    "Fabric-Installation fehlgeschlagen.",
                    COLORS["danger"],
                )
                messagebox.showerror(
                    "Fabric-Installation fehlgeschlagen",
                    value,
                    parent=self.root,
                )
            elif kind == "fabric_install_complete":
                profile_id, installed = value
                self.recommended_fabric_installed = installed
                self._restore_fabric_install_controls()
                if installed:
                    self._refresh_fabric_versions()
                    if profile_id in self.fabric_versions:
                        self.fabric_version.set(profile_id)
                        self.fabric_picker.current(
                            self.fabric_versions.index(profile_id),
                        )
                        self.install_recommended_button.configure(
                            state="disabled", text="INSTALLIERT",
                        )
                        self._set_status(
                            "Empfohlene Fabric-Version wurde installiert."
                        )
                    else:
                        self.recommended_fabric_installed = False
                        self._sync_play_button()
                        self._set_status(
                            "Fabric wurde installiert, konnte aber nicht ausgewählt werden.",
                            COLORS["danger"],
                        )
                else:
                    self._set_status(
                        "Empfohlene Fabric-Version ist bereits installiert."
                    )
            elif kind == "server_status":
                self._set_server_status(value)
            elif kind == "server_availability":
                self.server_online = value
                self._sync_play_button()
                delay = 5000 if value is False else 30000
                self.root.after(delay, self._start_server_status_check)

        self._read_backend_status()
        self._refresh_game_state()
        self._apply_pending_update()
        self.root.after(350, self._poll)

def run(current_version, uninstall=False):
    app_root = tk.Tk()
    app_root.withdraw()
    try:
        installation = shortcuts.prepare_installation(current_version)
    except shortcuts.ShortcutError as error:
        messagebox.showerror("Stodo Mc Launcher", str(error), parent=app_root)
        app_root.destroy()
        return

    if installation:
        executable, _newly_installed = installation
        source_executable = Path(sys.executable)
        try:
            shortcuts.schedule_install_completion(source_executable, executable)
        except shortcuts.ShortcutError as error:
            messagebox.showerror("Stodo Mc Launcher", str(error), parent=app_root)
            try:
                subprocess.Popen([str(executable)], cwd=str(executable.parent))
            except OSError as start_error:
                messagebox.showerror(
                    "Stodo Mc Launcher",
                    f"Der installierte Launcher konnte nicht gestartet werden:\n{start_error}",
                    parent=app_root,
                )
        app_root.destroy()
        return

    launcher = StodoLauncher(app_root, current_version)
    app_root.deiconify()
    if uninstall:
        app_root.after_idle(launcher._uninstall_launcher)
    app_root.mainloop()
