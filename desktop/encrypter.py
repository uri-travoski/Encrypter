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
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango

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
        self.available_release = None
        self.inline_password = None
        self.password_eye = None
        self.sidebar_override = None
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
        self.window.set_name("encrypter-window")
        self.window.set_role("encrypter-vaults")
        self.window.set_default_size(1120, 720)
        self.window.connect("delete-event", self.close_requested)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.window.add(outer)
        self.pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=140)
        self.pages.set_hhomogeneous(False)
        self.pages.set_vhomogeneous(False)
        self.make_header()
        self.make_update_banner(outer)
        outer.pack_start(self.pages, True, True, 0)
        self.pages.add_named(self.make_vault_page(), "vaults")
        self.pages.add_named(self.make_backups_page(), "backups")
        self.pages.add_named(self.make_settings_page(), "settings")
        self.pages.set_visible_child_name("vaults")
        self.make_footer(outer)
        self.install_css()
        self.window.show_all()
        self.refresh()
        self.run_task("Loading vaults…", self.load_registry, self.show_registry)
        self.check_updates()

    def make_header(self):
        self.header = Gtk.HeaderBar(title="Encrypter", show_close_button=True, has_subtitle=False)
        self.header.set_name("encrypter-header")
        self.window.set_titlebar(self.header)
        self.sidebar_toggle = self.icon_button("sidebar-show-symbolic", "Hide vault sidebar")
        self.sidebar_toggle.set_no_show_all(True)
        self.sidebar_toggle.show()
        self.sidebar_toggle.connect("clicked", self.toggle_sidebar)
        self.header.pack_start(self.sidebar_toggle)
        brand = Gtk.Label(label="Encrypter")
        brand.get_style_context().add_class("app-brand")
        self.header.pack_start(brand)
        nav = Gtk.Box()
        nav.get_style_context().add_class("segmented")
        self.nav_buttons = {}
        group = None
        for key, title in (("vaults", "Vaults"), ("backups", "Backups & Restore"), ("settings", "Settings")):
            button = Gtk.RadioButton.new_with_label_from_widget(group, title)
            button.set_mode(False)
            button.connect("toggled", self.navigate, key)
            nav.pack_start(button, False, False, 0)
            self.nav_buttons[key] = button
            group = button
        self.header.set_custom_title(nav)

    def navigate(self, button, page):
        if not button.get_active():
            return
        self.clear_inline_password()
        self.pages.set_visible_child_name(page)
        if page == "vaults":
            self.sidebar_toggle.show()
        else:
            self.sidebar_toggle.hide()

    def make_vault_page(self):
        body = Gtk.Box()
        self.sidebar = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_RIGHT, reveal_child=True)
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        panel.set_name("vault-sidebar")
        panel.set_size_request(250, -1)
        self.sidebar.add(panel)
        body.pack_start(self.sidebar, False, False, 0)
        heading = self.section_title("Vaults", small=True)
        heading.set_margin_top(2)
        heading.set_margin_bottom(4)
        panel.pack_start(heading, False, False, 0)
        actions = Gtk.Box(spacing=6)
        actions.pack_start(self.action_button("New Vault", self.new_vault, "list-add-symbolic"), True, True, 0)
        actions.pack_start(self.action_button("Open Vault", self.open_vault, "folder-open-symbolic"), True, True, 0)
        panel.pack_start(actions, False, False, 0)
        self.search = Gtk.SearchEntry(placeholder_text="Search vaults")
        self.search.get_accessible().set_name("Search vaults")
        self.search.connect("search-changed", self.filter_vaults)
        panel.pack_start(self.search, False, False, 0)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.set_name("vault-list")
        self.list.set_filter_func(self.vault_matches)
        self.list.connect("row-selected", lambda *_: self.refresh())
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.list)
        panel.pack_start(scroll, True, True, 0)

        workspace, content = self.workspace()
        align = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        align.set_margin_top(28)
        align.set_margin_bottom(28)
        content.pack_start(align, True, True, 0)
        self.detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.detail.get_style_context().add_class("surface-card")
        self.detail.set_name("vault-card")
        align.pack_start(self.detail, True, True, 0)
        workspace.connect("size-allocate", self.resize_card, self.detail, 504)
        self.window.connect("size-allocate", self.resize_sidebar)
        body.pack_start(workspace, True, True, 0)
        return body

    @staticmethod
    def resize_card(_workspace, allocation, card, maximum_width):
        width = min(maximum_width, max(0, allocation.width - 42))
        if card.get_size_request()[0] != width:
            card.set_size_request(width, -1)

    def resize_sidebar(self, _window, allocation):
        if self.sidebar_override is None:
            self.set_sidebar_visible(allocation.width >= 745)

    def set_sidebar_visible(self, visible):
        if self.sidebar.get_reveal_child() != visible:
            self.sidebar.set_reveal_child(visible)
        self.sidebar_toggle.set_tooltip_text("Hide vault sidebar" if visible else "Show vault sidebar")
        self.sidebar_toggle.get_accessible().set_name(self.sidebar_toggle.get_tooltip_text())

    def toggle_sidebar(self, *_):
        self.sidebar_override = not self.sidebar.get_reveal_child()
        self.set_sidebar_visible(self.sidebar_override)

    def vault_matches(self, row):
        text = self.search.get_text().strip().casefold()
        return not text or text in row.vault_path.casefold()

    def filter_vaults(self, *_):
        self.list.invalidate_filter()
        row = self.list.get_selected_row()
        if row is not None and not self.vault_matches(row):
            self.list.unselect_all()
        if self.list.get_selected_row() is None:
            for candidate in self.list.get_children():
                if self.vault_matches(candidate):
                    self.list.select_row(candidate)
                    break
        self.refresh()

    @staticmethod
    def workspace():
        workspace = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.EXTERNAL, vscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        canvas = Gtk.Viewport()
        canvas.set_name("workspace")
        workspace.add(canvas)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        canvas.add(content)
        return workspace, content

    def page_card(self):
        workspace, content = self.workspace()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, halign=Gtk.Align.CENTER, valign=Gtk.Align.START)
        card.set_margin_top(44)
        card.set_margin_bottom(32)
        card.get_style_context().add_class("surface-card")
        content.pack_start(card, True, True, 0)
        workspace.connect("size-allocate", self.resize_card, card, 630)
        return workspace, card

    def make_backups_page(self):
        workspace, card = self.page_card()
        card.pack_start(self.section_title("Backups & Restore"), False, False, 0)
        sections = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        sections.set_vhomogeneous(False)
        switcher = Gtk.StackSwitcher(stack=sections, halign=Gtk.Align.START)
        switcher.get_style_context().add_class("segmented")
        card.pack_start(switcher, False, False, 0)
        card.pack_start(sections, False, False, 0)
        local = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        local.pack_start(self.section_title("Local snapshots", small=True), False, False, 0)
        self.hint(local, "Verify or restore an existing Encrypter snapshot with its password or recovery kit.")
        local.pack_start(self.action_button("Open snapshot tools", self.legacy, "document-open-symbolic",
                                            align=Gtk.Align.START), False, False, 0)
        sync = Gtk.Expander(label="Using an external sync folder?")
        self.hint_box(sync, "Sync the entire encrypted vault folder. Keep the vault locked while sync completes "
                            "and use one device at a time. Keep a separate backup.")
        local.pack_start(sync, False, False, 6)
        sections.add_titled(local, "local", "Local")

        cloud = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        cloud.pack_start(self.section_title("Cloud backups", small=True), False, False, 0)
        self.hint(cloud, "Save or restore a verified encrypted copy using a Google Drive or OneDrive remote configured in rclone.")
        self.backup_vaults = Gtk.ComboBoxText()
        for cell in self.backup_vaults.get_cells():
            cell.set_property("ellipsize", Pango.EllipsizeMode.MIDDLE)
            cell.set_property("max-width-chars", 36)
        self.backup_vaults.get_accessible().set_name("Vault to back up")
        self.backup_vaults.connect("changed", self.cloud_vault_changed)
        cloud.pack_start(self.backup_vaults, False, False, 0)
        buttons = Gtk.Box(spacing=8)
        self.cloud_backup_action = self.action_button("Back up selected vault…", self.backup_selected, "document-save-symbolic")
        buttons.pack_start(self.cloud_backup_action, False, False, 0)
        buttons.pack_start(self.action_button("Restore backup…", self.restore_cloud_backup, "document-revert-symbolic"), False, False, 0)
        cloud.pack_start(buttons, False, False, 0)
        self.cloud_vault_status = Gtk.Label(xalign=0, wrap=True)
        self.cloud_vault_status.get_style_context().add_class("muted")
        cloud.pack_start(self.cloud_vault_status, False, False, 0)
        sections.add_titled(cloud, "cloud", "Cloud")
        self.backup_sections = sections
        return workspace

    def cloud_vault_changed(self, *_):
        if not hasattr(self, "cloud_backup_action"):
            return
        path = self.backup_vaults.get_active_id()
        locked = path is not None and path not in self.mounts
        self.cloud_backup_action.set_sensitive(locked)
        if path is None:
            message = "Add a vault to create a backup."
        elif not locked:
            message = "Lock this vault before backing it up."
        else:
            message = ""
        self.cloud_vault_status.set_text(message)
        self.cloud_vault_status.set_visible(bool(message))

    def backup_selected(self, *_):
        vault = self.vaults.get(self.backup_vaults.get_active_id())
        if vault is not None:
            self.backup_to_cloud(vault)

    def make_settings_page(self):
        workspace, card = self.page_card()
        card.pack_start(self.section_title("Settings"), False, False, 0)
        card.pack_start(Gtk.Separator(), False, False, 0)
        card.pack_start(self.section_title("Updates", small=True), False, False, 0)
        self.update_status = Gtk.Label(label=f"Encrypter {release_updates.APP_VERSION}", xalign=0, wrap=True)
        self.update_status.get_style_context().add_class("muted")
        card.pack_start(self.update_status, False, False, 0)
        controls = Gtk.Box(spacing=8)
        self.update_button = self.action_button("Check for updates", lambda *_: self.check_updates(manual=True), "view-refresh-symbolic")
        self.token_button = self.action_button("GitHub update token…", lambda *_: self.configure_update_token())
        controls.pack_start(self.update_button, False, False, 0)
        controls.pack_start(self.token_button, False, False, 0)
        card.pack_start(controls, False, False, 0)
        details = Gtk.Box(spacing=8)
        self.release_action = self.action_button("Open download page", lambda *_: self.open_available_release())
        self.release_action.set_no_show_all(True)
        self.update_access = self.action_button("GitHub release access…", lambda *_: self.show_update_access())
        self.update_access.set_no_show_all(True)
        details.pack_start(self.release_action, False, False, 0)
        details.pack_start(self.update_access, False, False, 0)
        card.pack_start(details, False, False, 0)
        return workspace

    def make_update_banner(self, outer):
        self.update_banner = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        banner = Gtk.Box(spacing=10)
        banner.set_name("update-banner")
        self.update_banner.add(banner)
        banner.pack_start(Gtk.Image.new_from_icon_name("software-update-available-symbolic", Gtk.IconSize.BUTTON), False, False, 0)
        self.banner_label = Gtk.Label(xalign=0, wrap=True)
        banner.pack_start(self.banner_label, True, True, 0)
        banner.pack_start(self.action_button("Download page", lambda *_: self.open_available_release()), False, False, 0)
        dismiss = self.icon_button("window-close-symbolic", "Dismiss update notice")
        dismiss.connect("clicked", lambda *_: self.update_banner.set_reveal_child(False))
        banner.pack_end(dismiss, False, False, 0)
        outer.pack_start(self.update_banner, False, False, 0)

    def make_footer(self, outer):
        self.status = Gtk.Label(xalign=0, wrap=True, selectable=True, hexpand=True)
        self.spinner = Gtk.Spinner()
        footer = Gtk.Box(spacing=9)
        footer.set_name("operation-footer")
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
        outer.pack_end(footer, False, False, 0)

    @staticmethod
    def section_title(text, small=False):
        label = Gtk.Label(label=text, xalign=0)
        label.get_style_context().add_class("section-label" if small else "page-title")
        return label

    @staticmethod
    def action_button(text, callback, icon=None, align=Gtk.Align.FILL):
        button = Gtk.Button(label=text, halign=align)
        if icon:
            button.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
            button.set_always_show_image(True)
        button.connect("clicked", callback)
        return button

    @staticmethod
    def icon_button(icon, description):
        button = Gtk.Button(image=Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON), tooltip_text=description)
        button.get_accessible().set_name(description)
        button.get_style_context().add_class("flat")
        return button

    @staticmethod
    def hint_box(parent, text):
        label = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=55)
        label.set_margin_top(8)
        parent.add(label)

    def update_task(self, work, done):
        self.update_busy = True
        self.update_button.set_label("Checking for updates…")
        self.update_button.set_sensitive(False)
        self.token_button.set_sensitive(False)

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
            self.update_button.set_label("Check for updates")
            self.update_button.set_sensitive(True)
            self.token_button.set_sensitive(True)
            done(success, result)

        Thread(target=worker, name="encrypter-updates", daemon=True).start()

    def check_updates(self, manual=False):
        if self.update_busy:
            return
        self.update_task(lambda: release_updates.check_for_update(self.update_state, manual),
                         lambda success, tag: self.show_update_result(success, tag, manual))

    def show_update_result(self, success, tag, manual):
        if tag:
            self.available_release = tag
            message = f"Encrypter {tag[1:]} is available."
            self.banner_label.set_text(message)
            self.update_status.set_text(message)
            self.update_access.hide()
            self.release_action.show()
            self.update_banner.set_reveal_child(True)
        elif manual:
            if success:
                self.available_release = None
                self.update_banner.set_reveal_child(False)
                self.release_action.hide()
                self.update_access.hide()
                self.update_status.set_text(f"Encrypter {release_updates.APP_VERSION} is up to date.")
            else:
                self.update_status.set_text("Could not check GitHub Releases. Check your connection or release access.")
                self.update_access.show()

    def open_available_release(self):
        if self.available_release:
            self.open_releases(release_updates.release_url(self.available_release))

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
        self.update_task(work, lambda success, _: self.update_status.set_text(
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
            #encrypter-window {
                background: #f5f7fa;
                color: #192231;
            }
            #encrypter-header {
                background: #ffffff;
                border: 0;
                border-bottom: 1px solid #e2e7ee;
                color: #192231;
                min-height: 60px;
                padding: 0 14px;
                box-shadow: none;
            }
            #encrypter-window label { color: #243247; }
            #encrypter-window .app-brand { font-size: 15px; font-weight: 700; }
            #encrypter-window button {
                background: #ffffff;
                border: 1px solid #d9e2ec;
                color: #26374c;
                text-shadow: none;
                box-shadow: none;
                border-radius: 8px;
                min-height: 28px;
                padding: 4px 11px;
            }
            #encrypter-window button:hover { background: #edf3f9; }
            #encrypter-window button:disabled { background: #f1f3f6; color: #59677a; }
            #encrypter-window button:focus, #encrypter-window entry:focus {
                outline-color: #2864c8;
                outline-width: 2px;
                outline-style: solid;
                outline-offset: -2px;
            }
            #encrypter-window button.flat, #encrypter-window button.quiet-link {
                background: transparent;
                border-color: transparent;
            }
            #encrypter-window button.quiet-link label { color: #315b93; }
            #encrypter-window button.quiet-link:hover, #encrypter-window button.flat:hover {
                background: #eaf1fa;
            }
            #encrypter-window headerbar button.titlebutton {
                background: transparent;
                border-color: transparent;
                padding: 2px 5px;
            }
            #encrypter-window .segmented {
                background: #eef2f7;
                border: 1px solid #e5eaf1;
                padding: 3px;
                border-radius: 10px;
            }
            #encrypter-window .segmented button {
                background: transparent;
                border-color: transparent;
                border-radius: 7px;
                min-height: 27px;
                padding: 4px 13px;
            }
            #encrypter-window .segmented button:hover { background: #e0e8f3; }
            #encrypter-window .segmented button:checked {
                background: #ffffff;
                border-color: #dee7f2;
                box-shadow: 0 1px 2px rgba(30, 53, 88, .11);
            }
            #encrypter-window .segmented button:checked label {
                color: #1454ae;
                font-weight: 700;
            }
            #vault-sidebar {
                background: #ffffff;
                border-right: 1px solid #e0e6ee;
                padding: 15px 12px;
            }
            #vault-sidebar button { padding: 3px 7px; }
            #encrypter-window entry {
                background: #ffffff;
                color: #25344a;
                caret-color: #25344a;
                border: 1px solid #d3dce7;
                border-radius: 8px;
                box-shadow: none;
                min-height: 34px;
                padding: 3px 9px;
            }
            #encrypter-window .password-control {
                background: #ffffff;
                border: 1px solid #d3dce7;
                border-radius: 8px;
            }
            #encrypter-window .password-control entry {
                border: 0;
                border-radius: 7px 0 0 7px;
            }
            #encrypter-window .password-control button {
                border: 0;
                border-radius: 0 7px 7px 0;
                color: #526980;
            }
            #encrypter-window .password-control button:checked { background: #e7effa; color: #245a9d; }
            #encrypter-window entry image { color: #526980; }
            #encrypter-window entry:disabled { background: #f3f5f8; }
            #vault-list { background: #ffffff; }
            #vault-list row { border-radius: 8px; padding: 10px 9px; margin-bottom: 3px; }
            #vault-list row:hover { background: #f1f5fa; }
            #vault-list row:selected { background: #e7f0ff; }
            #vault-list .row-title { font-weight: 700; }
            #vault-list .row-lock { color: #526982; }
            #vault-list .row-caption, #encrypter-window .muted { color: #526477; }
            #vault-list row:selected .row-title, #vault-list row:selected .row-lock { color: #134f9e; }
            #workspace { background: #f5f7fa; border: 0; }
            #encrypter-window .surface-card {
                background: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: 19px;
                box-shadow: 0 6px 22px rgba(29, 54, 88, .08);
                padding: 26px;
            }
            #encrypter-window .page-title { font-size: 24px; font-weight: 700; }
            #encrypter-window .section-label { font-size: 16px; font-weight: 700; }
            #encrypter-window #vault-title { font-size: 30px; font-weight: 700; color: #15243a; }
            #vault-icon { background: #e9f2ff; border-radius: 48px; color: #2664be; }
            #encrypter-window .vault-status {
                background: #eef2f6;
                color: #425971;
                border-radius: 12px;
                padding: 3px 10px;
                font-size: 12px;
                font-weight: 700;
            }
            #encrypter-window .vault-status.is-unlocked { background: #e4f4eb; color: #226448; }
            #encrypter-window button.unlock-primary {
                background: #217a53;
                border-color: #1d714b;
                color: #ffffff;
                min-height: 35px;
            }
            #encrypter-window button.unlock-primary label { color: #ffffff; font-weight: 700; }
            #encrypter-window button.unlock-primary:hover { background: #176643; }
            #encrypter-window button.unlock-primary:disabled { background: #447f67; }
            #encrypter-window .location-row {
                color: #53677c;
                border-top: 1px solid #e7edf4;
                padding-top: 8px;
            }
            #update-banner {
                background: #edf5ff;
                border-bottom: 1px solid #d9e9ff;
                color: #225a9c;
                padding: 5px 14px;
            }
            #operation-footer { border-top: 1px solid #e4eaf1; padding: 6px 14px; }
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
        row = next((item for item in self.list.get_children() if item.vault_path == key), None)
        if row is None:
            row = Gtk.ListBoxRow(tooltip_text=key)
            row.vault_path = key
            item = Gtk.Box(spacing=10)
            row.vault_icon = Gtk.Image.new_from_icon_name("changes-prevent-symbolic", Gtk.IconSize.BUTTON)
            row.vault_icon.set_pixel_size(20)
            row.vault_icon.get_style_context().add_class("row-lock")
            item.pack_start(row.vault_icon, False, False, 0)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            label = Gtk.Label(label=vault.path.name, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                              width_chars=1, max_width_chars=18, tooltip_text=vault.path.name)
            label.get_style_context().add_class("row-title")
            row.vault_status = Gtk.Label(xalign=0)
            row.vault_status.get_style_context().add_class("row-caption")
            text.pack_start(label, False, False, 0)
            text.pack_start(row.vault_status, False, False, 0)
            item.pack_start(text, True, True, 0)
            row.add(item)
            self.list.add(row)
            row.show_all()
        if select:
            self.nav_buttons["vaults"].set_active(True)
            if not self.vault_matches(row):
                self.search.set_text("")
                self.list.invalidate_filter()
            self.list.select_row(row)
        self.refresh()

    def selected(self):
        row = self.list.get_selected_row()
        return self.vaults.get(row.vault_path) if row else None

    def refresh(self):
        previous_backup = self.backup_vaults.get_active_id()
        self.backup_vaults.remove_all()
        for row in self.list.get_children():
            mount = self.mounts.get(row.vault_path)
            state = self.mount_state(mount)
            row.vault_status.set_text(state)
            row.vault_icon.set_from_icon_name(
                "changes-allow-symbolic" if state == "Unlocked" else "changes-prevent-symbolic",
                Gtk.IconSize.BUTTON,
            )
        for path, vault in self.vaults.items():
            self.backup_vaults.append(path, self.short_path(vault.path))
        vault = self.selected()
        preferred_backup = previous_backup if self.pages.get_visible_child_name() == "backups" else None
        if not preferred_backup:
            preferred_backup = str(vault.path) if vault else None
        if preferred_backup not in self.vaults or not self.backup_vaults.set_active_id(preferred_backup):
            self.backup_vaults.set_active(0)
        self.cloud_vault_changed()

        self.clear_inline_password()
        self.inline_password = None
        self.password_eye = None
        for child in self.detail.get_children():
            self.detail.remove(child)
        if vault is None:
            self.render_empty_vaults()
        else:
            self.render_vault(vault, self.mounts.get(str(vault.path)))
        self.detail.show_all()

    @staticmethod
    def mount_state(mount):
        if mount is None:
            return "Locked"
        return "Unlocked" if mount.active else "Mount unavailable"

    def render_empty_vaults(self):
        filtering = bool(self.search.get_text().strip())
        empty = not self.vaults
        self.detail.pack_start(self.vault_badge("folder-symbolic"), False, False, 0)
        self.detail.pack_start(self.card_title("No matching vaults" if filtering else
                                              "Add your first vault" if empty else "Select a vault"), False, False, 0)
        if filtering:
            actions = self.action_button("Clear search", lambda *_: self.search.set_text(""), align=Gtk.Align.CENTER)
        else:
            description = "Create an encrypted folder or open an existing vault." if empty else "Choose a vault in the sidebar."
            self.detail.pack_start(self.card_hint(description), False, False, 0)
            actions = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            if empty:
                actions.pack_start(self.action_button("New Vault", self.new_vault, "list-add-symbolic"), False, False, 0)
                actions.pack_start(self.action_button("Open Vault", self.open_vault, "folder-open-symbolic"), False, False, 0)
            elif not self.sidebar.get_reveal_child():
                actions.pack_start(self.action_button("Show vaults", lambda *_: self.toggle_sidebar()), False, False, 0)
        self.detail.pack_start(actions, False, False, 0)

    def render_vault(self, vault, mount):
        state = self.mount_state(mount)
        unlocked = state == "Unlocked"
        self.detail.pack_start(self.vault_badge("changes-allow-symbolic" if unlocked else "changes-prevent-symbolic"), False, False, 0)
        self.detail.pack_start(self.card_title(vault.path.name), False, False, 0)
        status = Gtk.Label(label=state, halign=Gtk.Align.CENTER)
        status.get_style_context().add_class("vault-status")
        if unlocked:
            status.get_style_context().add_class("is-unlocked")
        self.detail.pack_start(status, False, False, 0)

        if mount is None:
            self.render_unlock(vault)
        elif unlocked:
            self.detail.pack_start(self.card_hint("Copy files in your file manager or import a file with verification."), False, False, 0)
            actions = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            actions.pack_start(self.action_button("Reveal in Files", lambda *_: self.reveal(vault), "folder-open-symbolic"), False, False, 0)
            actions.pack_start(self.action_button("Import file…", lambda *_: self.import_file(vault), "document-open-symbolic"), False, False, 0)
            actions.pack_start(self.action_button("Lock Vault", lambda *_: self.lock_vault(vault), "changes-prevent-symbolic"), False, False, 0)
            self.detail.pack_start(actions, False, False, 0)
        else:
            self.detail.pack_start(self.card_hint("Clear the unavailable mount before unlocking again."), False, False, 0)
            self.detail.pack_start(self.action_button("Clear Mount", lambda *_: self.lock_vault(vault), align=Gtk.Align.CENTER),
                                   False, False, 0)

        row = Gtk.Box(spacing=8)
        if mount is None and vault.device_recovery:
            forgot = self.action_button("Forgot password?", lambda *_: self.reset_password(vault))
            forgot.get_style_context().add_class("quiet-link")
            row.pack_start(forgot, False, False, 0)
        row.pack_end(self.vault_menu(vault, unlocked), False, False, 0)
        self.detail.pack_start(row, False, False, 0)

        location = Gtk.Box(spacing=8)
        location.get_style_context().add_class("location-row")
        path = Gtk.Label(label=self.short_path(vault.path), xalign=0, hexpand=True,
                         ellipsize=Pango.EllipsizeMode.MIDDLE, width_chars=1)
        path.set_tooltip_text(str(vault.path))
        path.get_style_context().add_class("muted")
        location.pack_start(Gtk.Image.new_from_icon_name("folder-symbolic", Gtk.IconSize.BUTTON), False, False, 0)
        location.pack_start(path, True, True, 0)
        show = self.action_button("Show folder", lambda *_: self.show_vault_folder(vault))
        show.get_style_context().add_class("quiet-link")
        location.pack_end(show, False, False, 0)
        self.detail.pack_start(location, False, False, 0)

    def render_unlock(self, vault):
        entry = Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD,
                          placeholder_text="Enter vault password", hexpand=True, width_chars=12)
        entry.get_accessible().set_name("Vault password")
        entry.connect("activate", lambda *_: self.unlock(vault))
        self.inline_password = entry
        eye = Gtk.ToggleButton()
        eye.set_image(Gtk.Image.new_from_icon_name("view-reveal-symbolic", Gtk.IconSize.BUTTON))
        eye.get_accessible().set_name("Show password")
        eye.set_tooltip_text("Show password")
        eye.connect("toggled", self.toggle_password, entry)
        self.password_eye = eye
        password = Gtk.Box()
        password.get_style_context().add_class("password-control")
        password.pack_start(entry, True, True, 0)
        password.pack_end(eye, False, False, 0)
        fields = Gtk.Box(spacing=8)
        fields.set_margin_top(5)
        fields.pack_start(password, True, True, 0)
        unlock = self.action_button("Unlock Vault", lambda *_: self.unlock(vault), "changes-allow-symbolic")
        unlock.get_style_context().add_class("unlock-primary")
        fields.pack_start(unlock, False, False, 0)
        self.detail.pack_start(fields, False, False, 0)

    def clear_inline_password(self):
        if self.inline_password is not None:
            self.inline_password.set_text("")
            self.inline_password.set_visibility(False)
            self.password_eye.set_active(False)

    @staticmethod
    def toggle_password(eye, entry):
        visible = eye.get_active()
        entry.set_visibility(visible)
        eye.get_image().set_from_icon_name("view-conceal-symbolic" if visible else "view-reveal-symbolic", Gtk.IconSize.BUTTON)
        description = "Hide password" if visible else "Show password"
        eye.set_tooltip_text(description)
        eye.get_accessible().set_name(description)

    def vault_menu(self, vault, unlocked):
        button = Gtk.MenuButton(label="More")
        button.set_image(Gtk.Image.new_from_icon_name("pan-down-symbolic", Gtk.IconSize.BUTTON))
        button.set_image_position(Gtk.PositionType.RIGHT)
        button.set_always_show_image(True)
        button.set_direction(Gtk.ArrowType.DOWN)
        button.get_style_context().add_class("quiet-link")
        menu = Gtk.Menu()
        actions = [("Change password…", self.change_password), ("Back up to cloud…", self.backup_to_cloud)]
        if unlocked:
            actions += [("Verify imported files", self.verify_imported),
                        ("Review import cleanup…", self.review_import_cleanup)]
        for name, callback in actions:
            item = Gtk.MenuItem(label=name)
            if callback == self.backup_to_cloud and str(vault.path) in self.mounts:
                item.set_sensitive(False)
                item.set_tooltip_text("Lock the vault before backing it up.")
            item.connect("activate", lambda _item, action=callback: action(vault))
            menu.append(item)
        menu.show_all()
        button.set_popup(menu)
        return button

    @staticmethod
    def card_title(text):
        title = Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, lines=2,
                          ellipsize=Pango.EllipsizeMode.END, width_chars=1, max_width_chars=28,
                          justify=Gtk.Justification.CENTER, tooltip_text=text)
        title.set_name("vault-title")
        return title

    @staticmethod
    def card_hint(text):
        label = Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=44)
        label.get_style_context().add_class("muted")
        return label

    @staticmethod
    def vault_badge(icon):
        frame = Gtk.Box(halign=Gtk.Align.CENTER)
        frame.set_name("vault-icon")
        image = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DIALOG)
        image.set_pixel_size(52)
        frame.set_size_request(96, 96)
        image.set_halign(Gtk.Align.CENTER)
        image.set_valign(Gtk.Align.CENTER)
        frame.pack_start(image, True, True, 0)
        return frame

    @staticmethod
    def short_path(path):
        try:
            return str(Path("~") / path.relative_to(Path.home()))
        except ValueError:
            return str(path)

    def show_vault_folder(self, vault):
        try:
            Gio.AppInfo.launch_default_for_uri(vault.path.as_uri(), None)
        except GLib.Error:
            self.status.set_text("The encrypted folder could not be opened.")

    def run_task(self, status, work, done=None):
        if self.running:
            return
        self.running = True
        self.clear_inline_password()
        for widget in (self.header, self.pages):
            widget.set_sensitive(False)
        self.spinner.start()
        self.status.set_text(status)
        future = self.pool.submit(work)
        future.add_done_callback(lambda result: GLib.idle_add(self.task_finished, result, done))

    def task_finished(self, future, done):
        self.running = False
        for widget in (self.header, self.pages):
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
        self.clear_inline_password()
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
        if self.running or self.selected() != vault or self.inline_password is None:
            return
        password = self.inline_password.get_text()
        self.clear_inline_password()
        if not password:
            self.status.set_text("Enter the vault password.")
            self.inline_password.grab_focus()
            return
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
        self.clear_inline_password()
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
