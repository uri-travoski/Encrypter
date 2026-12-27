#!/usr/bin/python3
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import time

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk

from cloud_backup import CloudBackup
import release_updates
from vault_backend import VaultBackend, VaultError, begin_enrollment, _atomic_write, _private_directory, _read


APP_ID = "local.Encrypter.Vaults"


class Encrypter(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self.backend = VaultBackend()
        self.cloud = CloudBackup(self.backend)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="encrypter")
        state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        self.registry = state / "encrypter" / "vaults.json"
        self.update_state = self.registry.with_name("last-update-check")
        self.update_busy = False
        self.vaults = {}
        self.mounts = {}
        self.running = False
        self.closing = False
        self.key_clipboard = None
        self.transfer_cancel = None
        self.connect("shutdown", lambda *_: self.clear_key_clipboard())

    def do_activate(self):
        if self.get_active_window():
            self.get_active_window().present()
            return
        Gdk.set_program_class(APP_ID)
        try:
            Gtk.Window.set_default_icon_from_file(str(Path(__file__).with_name(f"{APP_ID}.svg")))
        except GLib.Error:
            Gtk.Window.set_default_icon_name(APP_ID)
        self.window = Gtk.ApplicationWindow(application=self, title="Encrypter")
        self.window.set_role("encrypter-vaults")
        self.window.set_default_size(860, 520)
        self.window.connect("delete-event", self.close_requested)
        header = Gtk.HeaderBar(title="Encrypter", show_close_button=True)
        self.window.set_titlebar(header)
        for text, icon, callback in [
            ("New vault", "list-add-symbolic", self.new_vault),
            ("Open vault", "folder-open-symbolic", self.open_vault),
        ]:
            button = Gtk.Button(label=text, image=Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
            button.set_always_show_image(True)
            button.connect("clicked", callback)
            header.pack_start(button)
        cloud_restore = Gtk.Button(label="Cloud restore…")
        cloud_restore.connect("clicked", self.restore_cloud_backup)
        header.pack_end(cloud_restore)
        legacy = Gtk.Button(label="Snapshot restore")
        legacy.connect("clicked", self.legacy)
        header.pack_end(legacy)
        self.header = header

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.window.add(outer)
        body = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
        outer.pack_start(body, True, True, 0)
        sidebar = Gtk.ScrolledWindow(min_content_width=242)
        sidebar.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sidebar.get_style_context().add_class("sidebar")
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.connect("row-selected", lambda *_: self.refresh())
        sidebar.add(self.list)
        body.pack1(sidebar, False, False)

        self.detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=30)
        self.detail.set_valign(Gtk.Align.CENTER)
        body.pack2(self.detail, True, False)
        self.status = Gtk.Label(xalign=0, wrap=True, selectable=True, hexpand=True)
        self.spinner = Gtk.Spinner()
        footer = Gtk.Box(spacing=9, margin=10)
        footer.pack_start(self.spinner, False, False, 0)
        footer.pack_start(self.status, True, True, 0)
        self.progress = Gtk.ProgressBar()
        self.progress.set_size_request(130, -1)
        self.progress.set_valign(Gtk.Align.CENTER)
        self.progress.set_show_text(True)
        self.progress.set_no_show_all(True)
        self.cancel_transfer = Gtk.Button(label="Cancel")
        self.cancel_transfer.set_no_show_all(True)
        self.cancel_transfer.connect("clicked", self.cancel_current_transfer)
        footer.pack_start(self.progress, False, False, 0)
        footer.pack_start(self.cancel_transfer, False, False, 0)
        self.update_button = Gtk.MenuButton(label="Updates")
        menu = Gtk.Menu()
        check = Gtk.MenuItem(label="Check for updates")
        check.connect("activate", lambda *_: self.check_updates(manual=True))
        menu.append(check)
        settings = Gtk.MenuItem(label="GitHub update token…")
        settings.connect("activate", lambda *_: self.configure_update_token())
        menu.append(settings)
        menu.show_all()
        self.update_button.set_popup(menu)
        footer.pack_end(self.update_button, False, False, 0)
        outer.pack_end(footer, False, False, 0)
        self.install_css()
        self.window.show_all()
        self.refresh()
        self.run_task("Loading vaults…", self.load_registry, self.show_registry)
        self.check_updates()

    def update_task(self, work, done):
        self.update_busy = True
        self.update_button.set_label("Checking for updates…")
        self.update_button.set_sensitive(False)

        def worker():
            try:
                result = work()
            except Exception:
                GLib.idle_add(finished, False, None)
            else:
                GLib.idle_add(finished, True, result)

        def finished(success, result):
            self.update_busy = False
            if not self.get_active_window() or self.closing:
                return
            self.update_button.set_label("Updates")
            self.update_button.set_sensitive(True)
            done(success, result)

        Thread(target=worker, name="encrypter-updates", daemon=True).start()

    def check_updates(self, manual=False):
        if self.update_busy:
            return
        self.update_task(lambda: release_updates.check_for_update(self.update_state, manual),
                         lambda success, tag: self.show_update_result(success, tag, manual))

    def show_update_result(self, success, tag, manual):
        if tag:
            dialog, content = self.dialog(f"Encrypter {tag[1:]} is available", "_Open download page")
            self.hint(content, "Open GitHub Releases to download the update for your Linux package.")
            dialog.show_all()
            try:
                accepted = dialog.run() == Gtk.ResponseType.OK
            finally:
                dialog.destroy()
            if accepted:
                self.open_releases(release_updates.release_url(tag))
        elif manual:
            if success:
                self.status.set_text(f"Encrypter {release_updates.APP_VERSION} is up to date.")
            else:
                self.show_update_access()

    def show_update_access(self):
        dialog, content = self.dialog("GitHub release access", "_Open GitHub Releases")
        dialog.add_button("Update _token…", Gtk.ResponseType.APPLY)
        self.hint(content, "This release repository is private. Sign in to GitHub in your browser to see "
                           "releases. Automatic checks can use GitHub CLI sign-in or a saved read-only token.")
        dialog.show_all()
        try:
            response = dialog.run()
        finally:
            dialog.destroy()
        if response == Gtk.ResponseType.OK:
            self.open_releases(release_updates.RELEASES_URL)
        elif response == Gtk.ResponseType.APPLY:
            self.configure_update_token()

    def configure_update_token(self):
        dialog, content = self.dialog("GitHub release token", "_Save token")
        dialog.add_button("_Remove saved token", Gtk.ResponseType.APPLY)
        self.hint(content, f"Use a fine-grained token scoped to {release_updates.REPOSITORY} with read-only "
                           "Contents access. Encrypter saves it in the desktop keyring.")
        entry = self.entry(content, "Fine-grained GitHub token", True)
        error = Gtk.Label(xalign=0, wrap=True)
        content.pack_start(error, False, False, 0)
        dialog.show_all()
        try:
            while True:
                response = dialog.run()
                if response == Gtk.ResponseType.APPLY:
                    work = release_updates.clear_token
                    message = "Saved update token removed."
                    break
                if response != Gtk.ResponseType.OK:
                    return
                token = entry.get_text().strip()
                if not release_updates.valid_token(token):
                    error.set_text("Enter a fine-grained GitHub token beginning with github_pat_.")
                    continue
                work = lambda: release_updates.store_token(token)
                message = "Update token saved to the desktop keyring."
                break
        finally:
            entry.set_text("")
            dialog.destroy()
        self.update_task(work, lambda success, _: self.status.set_text(
            message if success else "Encrypter could not update the desktop keyring."
        ))

    def open_releases(self, url):
        try:
            Gtk.show_uri_on_window(self.window, url, Gdk.CURRENT_TIME)
        except GLib.Error:
            self.status.set_text("The GitHub Releases page could not be opened.")

    def install_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(b"""
            #vault-title { font-size: 25px; font-weight: bold; }
            #vault-icon { color: @theme_selected_bg_color; }
            #detail-path { opacity: .75; }
            row { padding: 8px 12px; }
        """)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def load_registry(self):
        try:
            saved = json.loads(_read(self.registry, maximum=1024 * 1024))
        except FileNotFoundError:
            return [], []
        except (ValueError, OSError, VaultError):
            raise VaultError("The saved vault list could not be read.") from None
        vaults, unavailable = [], []
        for location in saved:
            try:
                vaults.append(self.backend.open(location))
            except (OSError, VaultError):
                unavailable.append(location)
        return vaults, unavailable

    def show_registry(self, result):
        vaults, self.unavailable = result
        for vault in vaults:
            self.add_vault(vault, select=False)
        if self.list.get_row_at_index(0):
            self.list.select_row(self.list.get_row_at_index(0))
        if self.unavailable:
            self.status.set_text("Some saved vaults are unavailable. Open their encrypted folders when available.")

    def remember(self, vault):
        _private_directory(self.registry.parent, create=True)
        try:
            paths = json.loads(_read(self.registry, maximum=1024 * 1024))
        except (FileNotFoundError, ValueError, VaultError):
            paths = []
        if str(vault.path) not in paths:
            paths.append(str(vault.path))
            _atomic_write(self.registry, json.dumps(paths).encode())
        return vault

    def add_vault(self, vault, select=True):
        key = str(vault.path)
        self.vaults[key] = vault
        for row in self.list.get_children():
            if row.vault_path == key:
                if select:
                    self.list.select_row(row)
                    self.refresh()
                return
        row = Gtk.ListBoxRow()
        row.vault_path = key
        row.set_tooltip_text(key)
        box = Gtk.Box(spacing=8)
        label = Gtk.Label(label=vault.path.name, xalign=0, hexpand=True)
        label.set_ellipsize(3)
        row.add(box)
        box.pack_start(Gtk.Image.new_from_icon_name("folder-symbolic", Gtk.IconSize.BUTTON), False, False, 0)
        box.pack_start(label, True, True, 0)
        self.list.add(row)
        row.show_all()
        if select:
            self.list.select_row(row)

    def selected(self):
        row = self.list.get_selected_row()
        return self.vaults.get(row.vault_path) if row else None

    def refresh(self):
        for child in self.detail.get_children():
            self.detail.remove(child)
        vault = self.selected()
        mounted = vault is not None and str(vault.path) in self.mounts
        image = Gtk.Image.new_from_icon_name("changes-allow-symbolic" if mounted else "changes-prevent-symbolic",
                                            Gtk.IconSize.DIALOG)
        image.set_name("vault-icon")
        self.detail.pack_start(image, False, False, 0)
        title = Gtk.Label(label=vault.path.name if vault else "Your vaults", wrap=True)
        title.set_name("vault-title")
        self.detail.pack_start(title, False, False, 0)
        if vault is None:
            self.detail.pack_start(Gtk.Label(label="Create a vault or open an encrypted vault folder."), False, False, 0)
        else:
            path = Gtk.Label(label=str(vault.path), wrap=True, selectable=True)
            path.set_name("detail-path")
            self.detail.pack_start(path, False, False, 0)
            self.detail.pack_start(Gtk.Label(label="Unlocked" if mounted else "Locked"), False, False, 0)
            if mounted:
                copy_hint = Gtk.Label(label="Copy files into the unlocked vault in your file manager. "
                                          "Copies leave the originals in place.", wrap=True, max_width_chars=48)
                self.detail.pack_start(copy_hint, False, False, 0)
            actions = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            self.detail.pack_start(actions, False, False, 0)
            primary = "Reveal in Files" if mounted else "Unlock"
            self.add_action(actions, primary, self.reveal if mounted else self.unlock, vault, primary=True)
            if mounted:
                self.add_action(actions, "Lock", self.lock_vault, vault)
                transfer = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
                self.detail.pack_start(transfer, False, False, 0)
                self.add_action(transfer, "Import file…", self.import_file, vault)
                self.add_action(transfer, "Verify imported files", self.verify_imported, vault)
                self.add_action(transfer, "Review import cleanup…", self.review_import_cleanup, vault)
            else:
                self.add_action(actions, "Back up to cloud…", self.backup_to_cloud, vault)
            secondary = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            self.detail.pack_start(secondary, False, False, 0)
            self.add_action(secondary, "Change password", self.change_password, vault)
            if vault.device_recovery and not mounted:
                self.add_action(secondary, "Forgot password", self.reset_password, vault)
        self.detail.show_all()

    @staticmethod
    def add_action(box, text, method, vault, primary=False):
        button = Gtk.Button(label=text)
        if primary:
            button.get_style_context().add_class("suggested-action")
        button.connect("clicked", lambda *_: method(vault))
        box.pack_start(button, False, False, 0)

    def run_task(self, status, work, done=None):
        if self.running:
            return
        self.running = True
        for widget in (self.header, self.list, self.detail):
            widget.set_sensitive(False)
        self.spinner.start()
        self.status.set_text(status)
        future = self.pool.submit(work)
        future.add_done_callback(lambda result: GLib.idle_add(self.task_finished, result, done))

    def task_finished(self, future, done):
        self.running = False
        for widget in (self.header, self.list, self.detail):
            widget.set_sensitive(True)
        self.spinner.stop()
        self.progress.hide()
        self.cancel_transfer.hide()
        self.transfer_cancel = None
        self.status.set_text("")
        try:
            result = future.result()
            if done is not None:
                done(result)
        except (VaultError, OSError) as error:
            self.status.set_text(str(error))
            self.closing = False
        except Exception:
            self.status.set_text("Encrypter could not complete the operation.")
            self.closing = False
        self.refresh()
        return GLib.SOURCE_REMOVE

    def run_transfer(self, status, work, done):
        if self.running:
            return
        cancelled = Event()
        self.transfer_cancel = cancelled
        self.progress.set_fraction(0)
        self.progress.set_text("Starting")
        self.progress.show()
        self.cancel_transfer.set_sensitive(True)
        self.cancel_transfer.show()
        last_update = 0.0
        previous_phase = None

        def report(phase, completed, total):
            nonlocal last_update, previous_phase
            now = time.monotonic()
            if phase != previous_phase or completed == total or now - last_update >= 0.1:
                GLib.idle_add(self.transfer_progress, cancelled, phase, completed, total)
                last_update, previous_phase = now, phase

        self.run_task(status, lambda: work(report, cancelled), done)

    def transfer_progress(self, cancelled, phase, completed, total):
        if self.transfer_cancel is cancelled and not cancelled.is_set():
            fraction = completed / total if total else 1
            self.progress.set_fraction(fraction)
            label = {"copy": "Copying", "readback": "Reading back", "verify": "Verifying"}[phase]
            self.progress.set_text(f"{label} {fraction:.0%}")
        return GLib.SOURCE_REMOVE

    def cancel_current_transfer(self, *_):
        if self.transfer_cancel is not None:
            self.transfer_cancel.set()
            self.cancel_transfer.set_sensitive(False)
            self.status.set_text("Stopping after the current operation…")

    def import_file(self, vault):
        chooser = Gtk.FileChooserNative.new("Import file into the unlocked vault", self.window,
                                            Gtk.FileChooserAction.OPEN, "Import", "Cancel")
        try:
            source = chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()
        if source:
            mount = self.mounts[str(vault.path)]
            self.run_transfer("Importing file…",
                              lambda report, cancelled: mount.import_file(source, progress=report, cancelled=cancelled),
                              lambda path: self.status.set_text(f"Verified \u201c{path.name}\u201d. The original is still in place."))

    def verify_imported(self, vault):
        mount = self.mounts[str(vault.path)]

        def finished(count):
            if count == 0:
                self.status.set_text("There are no verified imports in this vault yet.")
            elif count == 1:
                self.status.set_text("Verified one imported file.")
            else:
                self.status.set_text(f"Verified {count} imported files.")

        self.run_transfer("Verifying imported files…",
                          lambda report, cancelled: mount.verify_imported(progress=report, cancelled=cancelled),
                          finished)

    def review_import_cleanup(self, vault):
        mount = self.mounts[str(vault.path)]

        def review(items):
            if not items:
                self.status.set_text("No interrupted imports or records for missing files were found.")
                return
            dialog, body = self.dialog("Review import cleanup", "_Remove these items")
            partials = sum(item.kind != "missing" for item in items)
            missing = sorted(item.name for item in items if item.kind == "missing")
            if partials:
                self.hint(body, f"Interrupted copies or temporary records to remove: {partials}.")
            if missing:
                self.hint(body, "Remove verification records for these files missing from the vault root:")
                names = Gtk.Label(label="\n".join(missing), xalign=0, selectable=True)
                scroller = Gtk.ScrolledWindow(min_content_height=70, max_content_height=220,
                                              propagate_natural_height=True)
                scroller.add(names)
                body.pack_start(scroller, True, True, 0)
            self.hint(body, "Existing imported files and your originals stay in place.")
            dialog.show_all()
            response = dialog.run()
            dialog.destroy()
            if response == Gtk.ResponseType.OK:
                self.run_task("Removing reviewed import items…", lambda: mount.cleanup_imports(items),
                              lambda count: self.status.set_text(f"Removed {count} reviewed import items."))

        self.run_task("Checking for interrupted imports…", mount.inspect_import_cleanup, review)

    def cloud_choice(self, title, action, options, hint=None):
        dialog, body = self.dialog(title, action)
        if hint:
            self.hint(body, hint)
        choices = Gtk.ComboBoxText()
        for value, label in options:
            choices.append(value, label)
        choices.set_active(0)
        body.pack_start(choices, False, False, 0)
        dialog.show_all()
        try:
            return choices.get_active_id() if dialog.run() == Gtk.ResponseType.OK else None
        finally:
            dialog.destroy()

    def select_cloud_remote(self, title, action, callback, hint=None):
        def show_remotes(remotes):
            if not remotes:
                self.status.set_text("Run rclone config to connect a Google Drive or OneDrive remote.")
                return
            remote = self.cloud_choice(title, action, [(name, f"{name} ({provider})")
                                                       for name, provider in remotes], hint)
            if remote:
                callback(remote)

        self.run_task("Finding configured cloud accounts…", self.cloud.remotes, show_remotes)

    def backup_to_cloud(self, vault):
        if str(vault.path) in self.mounts:
            self.status.set_text("Lock the vault before backing it up.")
            return

        def start(remote):
            self.run_task("Uploading and verifying the encrypted backup…",
                          lambda: self.cloud.backup(remote, vault),
                          lambda snapshot: self.status.set_text(f"Verified cloud backup {snapshot[:12]} in {remote}."))

        self.select_cloud_remote("Back up locked vault", "_Back up", start,
                                 "Save a separate encrypted snapshot to a cloud account configured in rclone.")

    def restore_cloud_backup(self, *_):
        def select_backup(remote):
            self.run_task("Finding verified cloud backups…", lambda: self.cloud.list_snapshots(remote),
                          lambda snapshots: choose_destination(remote, snapshots))

        def choose_destination(remote, snapshots):
            if not snapshots:
                self.status.set_text("There are no verified backups in this remote.")
                return
            snapshot = self.cloud_choice("Choose a cloud backup", "_Continue",
                                         [(name, f"{when} · {name[:12]}") for name, when in snapshots])
            if not snapshot:
                return
            chooser = Gtk.FileChooserNative.new("Name the new restored vault folder", self.window,
                                                Gtk.FileChooserAction.SAVE, "Restore", "Cancel")
            chooser.set_current_name(f"Restored vault {snapshot[:12]}")
            try:
                target = chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
            finally:
                chooser.destroy()
            if target:
                def restore():
                    return self.remember(self.cloud.restore(remote, snapshot, target))

                def finished(vault):
                    self.add_vault(vault)
                    self.status.set_text("The verified encrypted vault was restored. Unlock it with its backup-time password.")

                self.run_task("Downloading and verifying the encrypted backup…", restore, finished)

        self.select_cloud_remote("Restore from cloud backup", "_Continue", select_backup,
                                 "Restore a verified encrypted backup into a new local vault folder.")

    def choose_directory(self, title):
        chooser = Gtk.FileChooserNative.new(title, self.window, Gtk.FileChooserAction.SELECT_FOLDER, "Choose", "Cancel")
        try:
            return chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()

    def open_vault(self, *_):
        selected = self.choose_directory("Open encrypted vault folder")
        if selected:
            self.run_task("Opening vault…", lambda: self.remember(self.backend.open(selected)), self.add_vault)

    def dialog(self, title, action):
        dialog = Gtk.Dialog(title=title, transient_for=self.window, modal=True)
        dialog.set_role("encrypter-dialog")
        dialog.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, action, Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        contents = dialog.get_content_area()
        contents.set_spacing(8)
        contents.set_border_width(16)
        return dialog, contents

    @staticmethod
    def entry(contents, title, secret=False):
        label = Gtk.Label(label=title, xalign=0)
        contents.pack_start(label, False, False, 0)
        entry = Gtk.Entry(visibility=not secret, activates_default=True, width_chars=38)
        if secret:
            entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        label.set_mnemonic_widget(entry)
        entry.get_accessible().set_name(title)
        contents.pack_start(entry, False, False, 0)
        return entry

    @staticmethod
    def hint(contents, value):
        contents.pack_start(Gtk.Label(label=value, xalign=0, wrap=True, max_width_chars=51), False, False, 0)

    def new_vault(self, *_):
        parent = self.choose_directory("Choose where to save the encrypted vault folder")
        if not parent:
            return
        dialog, body = self.dialog("New vault", "_Continue")
        name = self.entry(body, "Vault folder name")
        password = self.entry(body, "Password", True)
        confirmation = self.entry(body, "Confirm password", True)
        recovery_id = self.entry(body, "Recovery ID")
        self.hint(body, "Use any identifier containing @. Case, spaces and Unicode are kept exactly as entered.")
        self.hint(body, "Recovery uses this desktop’s keyring and your authenticator. Keep your password for other devices.")
        self.hint(body, "For cloud sync, use one device at a time. Lock the vault and wait for sync to finish before switching devices.")
        error = Gtk.Label(xalign=0, wrap=True)
        body.pack_start(error, False, False, 0)
        dialog.show_all()
        while dialog.run() == Gtk.ResponseType.OK:
            folder = name.get_text()
            if not folder or folder in (".", "..") or "/" in folder:
                error.set_text("Enter a single folder name.")
                continue
            secret = password.get_text()
            if not secret or secret != confirmation.get_text():
                error.set_text("Enter matching passwords.")
                continue
            try:
                pairing = begin_enrollment(recovery_id.get_text())
            except VaultError as issue:
                error.set_text(str(issue))
                continue
            dialog.destroy()
            self.show_pairing(Path(parent) / folder, secret, pairing)
            return
        dialog.destroy()

    def show_pairing(self, path, password, pairing):
        dialog, body = self.dialog("Pair an authenticator", "_Create vault")
        self.hint(body, "Scan the QR code or enter the setup key in your authenticator app.")
        options = Gtk.Box(spacing=18)
        body.pack_start(options, False, False, 0)
        try:
            import qrcode
            with io.BytesIO() as image:
                qrcode.make(pairing.uri, box_size=5).save(image, format="PNG")
                loader = GdkPixbuf.PixbufLoader.new_with_type("png")
                loader.write(image.getvalue())
                loader.close()
                options.pack_start(Gtk.Image.new_from_pixbuf(loader.get_pixbuf()), False, False, 0)
        except (ImportError, GLib.Error, OSError):
            self.hint(body, "The QR display is unavailable. Use the setup key instead.")
        manual = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER)
        options.pack_start(manual, True, True, 0)
        setup_key = self.entry(manual, "Manual setup key")
        setup_key.set_editable(False)
        setup_key.set_activates_default(False)
        setup_key.set_width_chars(35)
        setup_key.set_text(pairing.setup_key)
        setup_key.get_style_context().add_class("monospace")
        clipboard_status = Gtk.Label(xalign=0, wrap=True)
        copy = Gtk.Button(label="Copy setup key", halign=Gtk.Align.START)
        copy.connect("clicked", lambda *_: self.copy_setup_key(setup_key.get_text(), clipboard_status))
        def copy_key_shortcut(widget):
            GObject.signal_stop_emission_by_name(widget, "copy-clipboard")
            self.copy_setup_key(widget.get_text(), clipboard_status)
        setup_key.connect("copy-clipboard", copy_key_shortcut)
        manual.pack_start(copy, False, False, 0)
        manual.pack_start(clipboard_status, False, False, 0)
        self.hint(manual, "Time-based (TOTP), SHA-1, 6 digits, 30 seconds.")
        self.hint(manual, "Keep the setup key private.")
        code = self.entry(body, "Authenticator code")
        code.set_max_length(6)
        code.set_input_purpose(Gtk.InputPurpose.DIGITS)
        error = Gtk.Label(xalign=0, wrap=True)
        body.pack_start(error, False, False, 0)
        dialog.show_all()
        code.grab_focus()
        while dialog.run() == Gtk.ResponseType.OK:
            value = code.get_text()
            if pairing.check_code(value):
                break
            error.set_text("Enter the current six-digit code from your authenticator.")
            code.select_region(0, -1)
            code.grab_focus()
        else:
            dialog.destroy()
            pairing.cancel()
            return
        dialog.destroy()

        def create():
            try:
                return self.remember(self.backend.create(path, password, pairing, value))
            finally:
                pairing.cancel()
        self.run_task("Creating encrypted vault…", create, self.add_vault)

    def copy_setup_key(self, value, status):
        self.clear_key_clipboard()
        # Use a unique selection owner so expiration cannot clear a newer copy
        # or hand the setup key to desktop clipboard persistence.
        owner = Gtk.Invisible()
        selection = Gdk.SELECTION_CLIPBOARD
        owner.connect("selection-get", lambda _widget, data, *_: data.set_text(value, -1))
        Gtk.selection_add_target(owner, selection, Gdk.Atom.intern("UTF8_STRING", False), 0)
        if not Gtk.selection_owner_set(owner, selection, Gdk.CURRENT_TIME):
            owner.destroy()
            status.set_text("Could not copy the setup key.")
            return
        timeout = GLib.timeout_add_seconds(30, self.expire_key_clipboard, owner)
        self.key_clipboard = owner, timeout
        owner.connect("selection-clear-event", lambda *_: self.release_key_clipboard(owner))
        status.set_text("Copied. Encrypter clears its clipboard copy after 30 seconds.")

    def expire_key_clipboard(self, owner):
        if self.key_clipboard is not None and self.key_clipboard[0] == owner:
            self.key_clipboard = None
            owner.destroy()
        return GLib.SOURCE_REMOVE

    def release_key_clipboard(self, owner):
        if self.key_clipboard is not None and self.key_clipboard[0] == owner:
            self.clear_key_clipboard()
        return False

    def clear_key_clipboard(self):
        if self.key_clipboard is not None:
            owner, timeout = self.key_clipboard
            self.key_clipboard = None
            GLib.source_remove(timeout)
            owner.destroy()

    def unlock(self, vault):
        dialog, body = self.dialog("Unlock vault", "_Unlock")
        entry = self.entry(body, "Password", True)
        dialog.show_all()
        response = dialog.run()
        password = entry.get_text()
        dialog.destroy()
        if response == Gtk.ResponseType.OK:
            path = str(vault.path)
            self.run_task("Unlocking vault…", lambda: self.backend.unlock(vault, password),
                          lambda mount: self.mounts.__setitem__(path, mount))

    def reveal(self, vault):
        mount = self.mounts.get(str(vault.path))
        if mount is None or not mount.active:
            self.status.set_text("The vault is no longer mounted. Lock it, then unlock it again.")
            return
        try:
            Gio.AppInfo.launch_default_for_uri(mount.path.as_uri(), None)
        except GLib.Error:
            self.status.set_text("The file manager could not be opened.")

    def lock_vault(self, vault):
        key = str(vault.path)
        mount = self.mounts[key]
        self.run_task("Locking vault…", mount.lock, lambda _: self.mounts.pop(key))

    def change_password(self, vault):
        self.password_dialog(vault, recovery=False)

    def reset_password(self, vault):
        self.password_dialog(vault, recovery=True)

    def password_dialog(self, vault, recovery):
        dialog, body = self.dialog("Recover on this device" if recovery else "Change password", "_Save password")
        if recovery:
            self.hint(body, "Enter the exact recovery ID and the current authenticator code for this device’s enrollment.")
            identifier = self.entry(body, "Recovery ID")
            code = self.entry(body, "Authenticator code")
            code.set_max_length(6)
            code.set_input_purpose(Gtk.InputPurpose.DIGITS)
        else:
            current = self.entry(body, "Current password", True)
        new = self.entry(body, "New password", True)
        confirmation = self.entry(body, "Confirm new password", True)
        error = Gtk.Label(xalign=0, wrap=True)
        body.pack_start(error, False, False, 0)
        dialog.show_all()
        while dialog.run() == Gtk.ResponseType.OK:
            password = new.get_text()
            if not password or password != confirmation.get_text():
                error.set_text("Enter matching new passwords.")
                continue
            if recovery:
                saved_id, value = identifier.get_text(), code.get_text()
                work = lambda: self.backend.reset_password(vault, saved_id, value, password)
            else:
                old = current.get_text()
                work = lambda: self.backend.change_password(vault, old, password)
            dialog.destroy()
            self.run_task("Updating password…", work, lambda _: self.status.set_text("Password updated."))
            return
        dialog.destroy()

    def close_requested(self, *_):
        if self.running:
            return True
        if not self.mounts:
            self.pool.shutdown(wait=False)
            return False
        self.closing = True
        pending = tuple(self.mounts.items())

        def lock_all():
            errors = []
            completed = []
            for key, mount in pending:
                try:
                    mount.lock()
                except (VaultError, OSError) as error:
                    errors.append(str(error))
                else:
                    completed.append(key)
            return completed, errors

        def finish(result):
            for key in result[0]:
                self.mounts.pop(key)
            if result[1]:
                self.closing = False
                self.status.set_text(result[1][0])
            else:
                self.pool.shutdown(wait=False)
                self.quit()

        self.run_task("Locking open vaults…", lock_all, finish)
        return True

    def legacy(self, *_):
        try:
            subprocess.Popen([sys.executable, str(Path(__file__).with_name("legacy_restore.py"))])
        except OSError:
            self.status.set_text("The snapshot restore window could not be opened.")


if __name__ == "__main__":
    Encrypter().run()
