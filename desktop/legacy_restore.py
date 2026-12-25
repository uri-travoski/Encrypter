#!/usr/bin/python3
import os
import shutil
from pathlib import Path
import subprocess
from concurrent.futures import ThreadPoolExecutor

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk

MODES = {
    "Verify": ("Verify vault integrity", "Check the vault for missing or damaged files.",
               [("Vault folder", "folder")]),
    "Restore": ("Restore with password", "Export decrypted files into a new folder.",
                [("Vault folder", "folder"), ("New output folder", "save")]),
    "Recover": ("Restore with recovery kit", "Export your files using the kit saved when you created the vault.",
                [("Vault folder", "folder"), ("New output folder", "save"), ("Recovery kit file", "file")]),
}
def snapshot_cli():
    # Installed packages and extracted AppImages have the same usr layout.
    lib = Path(__file__).resolve().parent.parent
    if lib.name == "lib":
        bundled = lib.parent / "bin" / "encrypter"
        if bundled.is_file() and os.access(bundled, os.X_OK):
            return bundled
    found = shutil.which("encrypter")
    return Path(found) if found else Path.home() / ".local/bin/encrypter"


def run_operation(args, data):
    return subprocess.run(args, input=data, capture_output=True)


class Encrypter(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="local.Encrypter.Legacy", flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.fields = {}
        self.running = False

    def do_activate(self):
        if self.get_active_window():
            self.get_active_window().present()
            return
        icon_name = "local.Encrypter.Vaults"
        Gdk.set_program_class(icon_name)
        try:
            Gtk.Window.set_default_icon_from_file(str(Path(__file__).with_name(f"{icon_name}.svg")))
        except GLib.Error:
            Gtk.Window.set_default_icon_name(icon_name)
        self.window = Gtk.ApplicationWindow(application=self, title="Encrypter Snapshot Restore")
        self.window.set_role("encrypter-legacy-restore")
        self.window.set_default_size(720, 660)
        self.window.connect("delete-event", lambda *_: self.running)
        css = Gtk.CssProvider()
        css.load_from_data(b"""
            #intro { font-size: 11pt; }
            #title { font-size: 22pt; font-weight: 700; }
            #card { background-color: alpha(@theme_fg_color, .05); border-radius: 14px; padding: 22px; }
            entry, button { min-height: 30px; }
        """)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        header = Gtk.HeaderBar(title="Encrypter Snapshot Restore", subtitle="Legacy encrypted snapshots", show_close_button=True)
        self.window.set_titlebar(header)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin=24)
        tabs = Gtk.StackSwitcher(halign=Gtk.Align.CENTER)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        tabs.set_stack(self.stack)
        root.pack_start(tabs, False, False, 0)
        root.pack_start(self.stack, True, True, 0)
        for mode, (title, description, fields) in MODES.items():
            self.stack.add_titled(self.make_page(mode, title, description, fields), mode, mode)
        self.window.add(root)
        self.window.show_all()

    def make_page(self, mode, title, description, fields):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=4)
        page.set_name("card")
        scroll.add(page)
        for text, name in [(title, "title"), (description, "intro")]:
            label = Gtk.Label(label=text, xalign=0, wrap=True)
            label.set_name(name)
            page.pack_start(label, False, False, 0)
        entries = []
        for label, kind in fields:
            entry = Gtk.Entry(hexpand=True, placeholder_text="Choose a location or enter a path")
            box = Gtk.Box(spacing=8)
            box.pack_start(entry, True, True, 0)
            browse = Gtk.Button(label="Browse…")
            browse.connect("clicked", self.choose, entry, label, kind)
            box.pack_start(browse, False, False, 0)
            self.add_field(page, label, entry, box)
            entries.append(entry)
        passwords = []
        if mode != "Recover":
            for label in ["Password"]:
                entry = Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD)
                self.add_field(page, label, entry, entry)
                passwords.append(entry)
        action = Gtk.Button(label={"Verify": "Verify vault",
                                   "Restore": "Restore files", "Recover": "Recover files"}[mode])
        action.get_style_context().add_class("suggested-action")
        action.set_halign(Gtk.Align.END)
        status = Gtk.Label(xalign=0, wrap=True, selectable=True)
        spinner = Gtk.Spinner()
        footer = Gtk.Box(spacing=10)
        footer.pack_start(status, True, True, 0)
        footer.pack_start(spinner, False, False, 0)
        footer.pack_end(action, False, False, 0)
        page.pack_start(footer, False, False, 4)
        self.fields[mode] = (entries, passwords, status, spinner, action)
        action.connect("clicked", lambda *_: self.submit(mode))
        for entry in passwords:
            entry.connect("activate", lambda *_: self.submit(mode))
        return scroll

    @staticmethod
    def add_field(page, title, entry, widget):
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        label = Gtk.Label(label=title, xalign=0)
        label.set_mnemonic_widget(entry)
        entry.get_accessible().set_name(title)
        group.pack_start(label, False, False, 0)
        group.pack_start(widget, False, False, 0)
        page.pack_start(group, False, False, 0)

    def choose(self, _button, entry, label, kind):
        action = {"folder": Gtk.FileChooserAction.SELECT_FOLDER,
                  "file": Gtk.FileChooserAction.OPEN,
                  "save": Gtk.FileChooserAction.SELECT_FOLDER}[kind]
        dialog = Gtk.FileChooserDialog(title="Choose parent folder" if kind == "save" else label, transient_for=self.window, action=action)
        dialog.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Choose", Gtk.ResponseType.ACCEPT)
        if dialog.run() == Gtk.ResponseType.ACCEPT:
            selected = dialog.get_filename()
        else:
            selected = None
        dialog.destroy()
        if selected is None:
            return
        if kind != "save":
            entry.set_text(selected)
            return
        prompt = Gtk.Dialog(title=label, transient_for=self.window, modal=True)
        prompt.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Use name", Gtk.ResponseType.OK)
        prompt.set_default_response(Gtk.ResponseType.OK)
        name = Gtk.Entry(margin=12, activates_default=True, placeholder_text="New name")
        name.set_text("Restored")
        prompt.get_content_area().add(name)
        prompt.show_all()
        if prompt.run() == Gtk.ResponseType.OK:
            value = name.get_text().strip()
            if value and value not in (".", "..") and "/" not in value:
                entry.set_text(os.path.join(selected, value))
        prompt.destroy()

    def submit(self, mode):
        if self.running:
            return
        entries, passwords, status, spinner, action = self.fields[mode]
        paths = [entry.get_text() for entry in entries]
        secrets = [entry.get_text() for entry in passwords]
        if not all(paths) or (passwords and not all(secrets)):
            status.set_text("Fill in every field to continue.")
            return
        paths = [os.path.abspath(os.path.expanduser(p)) for p in paths]
        destinations = {"Verify": (), "Restore": (1,), "Recover": (1,)}
        for index in destinations[mode]:
            if os.path.lexists(paths[index]):
                field = MODES[mode][2][index][0]
                status.set_text(f"{field} already exists. Choose a different name or location.")
                entries[index].grab_focus()
                return
        args = [str(snapshot_cli()), mode.lower(), *paths]
        data = (secrets[0] + "\n").encode() if secrets else b""
        for entry in passwords:
            entry.set_text("")
        self.running = True
        self.window.get_titlebar().set_show_close_button(False)
        action.set_sensitive(False)
        status.set_text("Working…")
        spinner.start()
        future = self.pool.submit(run_operation, args, data)
        future.add_done_callback(lambda result: GLib.idle_add(self.finished, mode, result, paths))

    def finished(self, mode, future, paths):
        _, _, status, spinner, action = self.fields[mode]
        self.running = False
        self.window.get_titlebar().set_show_close_button(True)
        self.stack.set_visible_child_name(mode)
        spinner.stop()
        action.set_sensitive(True)
        try:
            result = future.result()
            if result.returncode:
                details = result.stderr.decode(errors="replace").strip()
                if len(details) > 1800:
                    details = details[:1800] + "…"
                status.set_text("Operation failed.\n" + details)
            else:
                status.set_text({"Verify": "Verification passed.",
                                 "Restore": "Files restored.",
                                 "Recover": "Files recovered."}[mode])
        except OSError as error:
            status.set_text(f"Operation failed. {error}")
        return GLib.SOURCE_REMOVE


if __name__ == "__main__":
    Encrypter().run()
