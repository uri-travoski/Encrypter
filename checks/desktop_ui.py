"""Optional GTK smoke test: xvfb-run -a /usr/bin/python3 checks/desktop_ui.py."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop"))
from encrypter import Encrypter, Gio, GLib, Gtk, Pango
from vault_backend import Vault


def wait_for(condition, description):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if context.pending():
            context.iteration(False)
        elif condition():
            return
        else:
            time.sleep(0.01)
    raise AssertionError(description)


def descendants(widget):
    yield widget
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            yield from descendants(child)


def exercise(app, backend, browser, vaults):
    first, second = vaults.values()
    wait_for(lambda: not app.running and app.selected() == first, "Saved vaults did not load")
    rows = app.list.get_children()
    assert len(rows) == 2
    labels = [next(widget for widget in descendants(row)
                   if widget.get_style_context().has_class("row-title")) for row in rows]
    assert [label.get_text() for label in labels] == [vault.path.name for vault in vaults.values()]
    assert labels[1].get_ellipsize() == Pango.EllipsizeMode.END
    assert labels[1].get_tooltip_text() == second.path.name

    assert app.sidebar.get_reveal_child()
    app.sidebar_toggle.clicked()
    assert not app.sidebar.get_reveal_child()
    app.sidebar_toggle.clicked()
    assert app.sidebar.get_reveal_child()

    previous_entry = app.inline_password
    previous_entry.set_text("synthetic unsent password")
    previous_entry.set_visibility(True)
    app.list.select_row(rows[1])
    assert app.selected() == second
    assert previous_entry.get_text() == ""
    assert not previous_entry.get_visibility()
    assert app.inline_password.get_text() == ""
    assert not app.inline_password.get_visibility()

    app.search.set_text("ALICE")
    wait_for(lambda: app.selected() == first and not rows[1].get_child_visible(),
             "Case-insensitive search did not filter the sidebar")
    app.inline_password.set_text("synthetic keyboard password")
    app.inline_password.emit("activate")  # The entry's Enter-key signal
    wait_for(lambda: not app.running and str(first.path) in app.mounts,
             "The entry did not unlock the selected vault")
    backend.unlock.assert_called_once_with(first, "synthetic keyboard password")
    assert app.inline_password is None

    wait_for(lambda: app.update_banner.get_reveal_child(), "The update banner did not appear")
    assert app.banner_label.get_text() == "Encrypter 999.0.0 is available."
    browser.assert_not_called()
    download = next(widget for widget in descendants(app.update_banner)
                    if isinstance(widget, Gtk.Button) and widget.get_label() == "Download page")
    download.clicked()
    browser.assert_called_once()
    assert browser.call_args.args[1] == "https://github.com/uri-travoski/Encrypter/releases/tag/v999.0.0"


def main():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        vaults = {str(root / name): Vault(root / name, f"{index:032x}", False)
                  for index, name in enumerate(("alice", "archive-for-alexandria-montgomery-example"))}
        registry = root / "state" / "encrypter" / "vaults.json"
        registry.parent.mkdir(parents=True, mode=0o700)
        registry.write_text(json.dumps(list(vaults)), encoding="utf-8")
        backend = Mock()
        backend.open.side_effect = vaults.__getitem__
        backend.unlock.return_value = SimpleNamespace(active=True)
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")}), \
                patch("encrypter.VaultBackend", return_value=backend), \
                patch("release_updates.check_for_update", return_value="v999.0.0"), \
                patch.object(Gtk, "show_uri_on_window") as browser:
            app = Encrypter()
            app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
            assert app.register()
            app.activate()
            try:
                exercise(app, backend, browser, vaults)
            finally:
                app.pool.shutdown(wait=True)
                app.window.destroy()
                app.quit()
    print("GTK smoke test passed.")


if __name__ == "__main__":
    main()
