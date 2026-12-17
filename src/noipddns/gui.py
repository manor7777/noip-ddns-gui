"""GTK3 front end for the No-IP DDNS updater."""

import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import core  # noqa: E402

CSS = b"""
.error-text { color: #c01c28; }
.ok-text { color: #26a269; }
.big-ip { font-size: 22pt; font-weight: bold; }
.login-box { padding: 24px; }
.card { padding: 12px; border-radius: 8px; border: 1px solid alpha(currentColor, 0.15); }
"""

IP_SOURCES = [
    ("auto", "Public IP as seen by the internet (what remote servers see)"),
    ("interface", "Public IP through a specific network interface"),
    ("manual", "Manual IP address"),
]


def run_bg(fn, done):
    """Run fn() in a thread, deliver (result, error) to done() on the GTK thread."""
    def worker():
        try:
            res, err = fn(), None
        except Exception as e:  # shown to the user
            res, err = None, e
        GLib.idle_add(done, res, err)
    threading.Thread(target=worker, daemon=True).start()


def fmt_time(ts):
    if not ts:
        return "never"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def label(text="", xalign=0.0, css=None, wrap=False, selectable=False):
    lb = Gtk.Label(label=text, xalign=xalign)
    lb.set_line_wrap(wrap)
    lb.set_selectable(selectable)
    if css:
        lb.get_style_context().add_class(css)
    return lb


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="No-IP DDNS")
        self.set_default_size(640, 560)
        self.set_icon_name(core.APP_ID)

        hb = Gtk.HeaderBar(show_close_button=True, title="No-IP DDNS",
                           subtitle="Dynamic DNS updater")
        self.set_titlebar(hb)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._build_login(), "login")
        self.stack.add_named(self._build_main(), "main")
        self.add(self.stack)

        self._log_mtime = 0
        self.show_all()
        cfg = core.load_config()
        if core.is_configured(cfg):
            self.show_main()
        else:
            self.stack.set_visible_child_name("login")
            self.user_entry.set_text(cfg["username"])
            self.host_entry.set_text(", ".join(cfg["hostnames"]))
        GLib.timeout_add_seconds(5, self._tick)

    # ------------------------------------------------------------ login page
    def _build_login(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER,
                        valign=Gtk.Align.CENTER)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, width_request=380)
        box.get_style_context().add_class("login-box")
        outer.add(box)

        img = Gtk.Image.new_from_icon_name(core.APP_ID, Gtk.IconSize.DIALOG)
        img.set_pixel_size(72)
        box.add(img)
        title = label(xalign=0.5)
        title.set_markup("<span size='x-large' weight='bold'>Sign in to No-IP</span>")
        box.add(title)
        box.add(label("Your hostname will be kept pointing at this computer's public IP.",
                      xalign=0.5, wrap=True))

        self.user_entry = Gtk.Entry(placeholder_text="Username or email")
        self.pass_entry = Gtk.Entry(placeholder_text="Password", visibility=False)
        self.pass_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.pass_entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY,
                                                "view-reveal-symbolic")
        self.pass_entry.set_icon_tooltip_text(Gtk.EntryIconPosition.SECONDARY, "Show password")
        self.pass_entry.connect("icon-press", lambda e, *a: e.set_visibility(not e.get_visibility()))
        self.host_entry = Gtk.Entry(placeholder_text="Hostname, e.g. myserver.ddns.net")
        self.host_entry.set_tooltip_text("Several hostnames: separate with commas")
        for w in (self.user_entry, self.pass_entry, self.host_entry):
            w.connect("activate", self.on_login)
            box.add(w)

        hint = label(wrap=True, xalign=0.0)
        hint.set_markup("<small>Sign in to No-IP with Google, or use two-factor login? "
                        "Create a <b>DDNS Key</b> on the No-IP website (Dynamic DNS → DDNS "
                        "Keys) and enter the username and password it generates here.</small>")
        box.add(hint)

        self.login_error = label(css="error-text", wrap=True)
        box.add(self.login_error)

        row = Gtk.Box(spacing=8)
        self.login_spinner = Gtk.Spinner()
        self.login_btn = Gtk.Button(label="Sign in and update")
        self.login_btn.get_style_context().add_class("suggested-action")
        self.login_btn.connect("clicked", self.on_login)
        row.pack_end(self.login_btn, True, True, 0)
        row.pack_start(self.login_spinner, False, False, 0)
        box.add(row)
        return outer

    def on_login(self, *_):
        user = self.user_entry.get_text().strip()
        pw = self.pass_entry.get_text()
        hosts = [h.strip() for h in self.host_entry.get_text().split(",") if h.strip()]
        if not (user and pw and hosts):
            self.login_error.set_text("Fill in username, password and at least one hostname.")
            return
        cfg = core.load_config()
        cfg.update(username=user, password=pw, hostnames=hosts)
        self.login_error.set_text("")
        self.login_btn.set_sensitive(False)
        self.login_spinner.start()

        def work():
            ip, how = core.detect_ip(cfg, 4)
            return ip, how, core.send_update(cfg, ip)

        def done(res, err):
            self.login_btn.set_sensitive(True)
            self.login_spinner.stop()
            if err:
                self.login_error.set_text(str(err))
                return
            ip, how, results = res
            bad = [(h, c) for h, c, _ in results if c not in ("good", "nochg")]
            if bad:
                self.login_error.set_text("\n".join(
                    f"{h}: {core.RESULT_TEXT.get(c, c)}" for h, c in bad))
                return
            core.save_config(cfg)
            st = core.load_state()
            for k in ("halted", "backoff_until"):
                st.pop(k, None)
            st.update(status="ok", last_ip=ip, current_ip=ip, last_update=time.time(),
                      last_check=time.time(), ip_source=how, message=f"Updated: {ip}")
            core.save_state(st)
            core.log(f"[gui] signed in as {user}; " +
                     "; ".join(f"{h}: {c} {i}" for h, c, i in results))
            self.pass_entry.set_text("")
            try:
                core.set_timer(True, cfg["interval_minutes"])
            except core.DDNSError as e:
                core.log(f"[gui] could not enable background timer: {e}")
            self.show_main()
        run_bg(work, done)

    # ------------------------------------------------------------ main page
    def _build_main(self):
        nb = Gtk.Notebook()
        nb.append_page(self._build_status(), Gtk.Label(label="Status"))
        nb.append_page(self._build_settings(), Gtk.Label(label="Settings"))
        nb.append_page(self._build_log(), Gtk.Label(label="Log"))
        return nb

    def _build_status(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=16)

        self.infobar = Gtk.InfoBar(show_close_button=False)
        self.info_label = label(wrap=True)
        self.infobar.get_content_area().add(self.info_label)
        self.infobar.set_no_show_all(True)
        box.add(self.infobar)

        box.add(label("Current public IP"))
        self.ip_label = label("…", css="big-ip", selectable=True)
        box.add(self.ip_label)

        grid = Gtk.Grid(column_spacing=16, row_spacing=6)
        grid.get_style_context().add_class("card")
        self.st = {}
        rows = [("hosts", "Hostname(s)"), ("dns", "DNS record now"), ("sent", "Last IP sent"),
                ("updated", "Last update"), ("checked", "Last check"), ("result", "Result"),
                ("source", "IP detected via"), ("timer", "Background updates")]
        for i, (k, name) in enumerate(rows):
            grid.attach(label(name + ":"), 0, i, 1, 1)
            v = label(selectable=True, wrap=True)
            v.set_hexpand(True)
            grid.attach(v, 1, i, 1, 1)
            self.st[k] = v
        box.add(grid)

        btns = Gtk.Box(spacing=8)
        self.check_btn = Gtk.Button(label="Check now")
        self.check_btn.set_tooltip_text("Detect public IP and update No-IP only if it changed")
        self.check_btn.connect("clicked", lambda *_: self.do_update(False))
        self.force_btn = Gtk.Button(label="Force update")
        self.force_btn.get_style_context().add_class("suggested-action")
        self.force_btn.connect("clicked", lambda *_: self.do_update(True))
        copy_btn = Gtk.Button(label="Copy IP")
        copy_btn.connect("clicked", self.on_copy)
        self.busy = Gtk.Spinner()
        for b in (self.check_btn, self.force_btn, copy_btn, self.busy):
            btns.add(b)
        box.add(btns)

        exp = Gtk.Expander(label="Which IP does each network path show? (VPN / CGNAT check)")
        ebox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6)
        ebox.add(label(
            "Your firewall must allow the IP your connections actually come from. With a "
            "full-tunnel VPN that is the VPN exit IP; with CGNAT, your router's WAN address "
            "is not your public IP. This scan asks an external service through each path.",
            wrap=True))
        scan = Gtk.Button(label="Scan network paths")
        scan.set_halign(Gtk.Align.START)
        scan.connect("clicked", self.on_scan)
        ebox.add(scan)
        self.scan_label = label(selectable=True, wrap=True)
        ebox.add(self.scan_label)
        exp.add(ebox)
        box.add(exp)

        sw = Gtk.ScrolledWindow()
        sw.add(box)
        return sw

    def _build_settings(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=16)
        g = Gtk.Grid(column_spacing=12, row_spacing=10)
        r = 0

        self.account_label = label()
        signout = Gtk.Button(label="Sign out")
        signout.get_style_context().add_class("destructive-action")
        signout.connect("clicked", self.on_signout)
        g.attach(label("Account:"), 0, r, 1, 1)
        g.attach(self.account_label, 1, r, 1, 1)
        g.attach(signout, 2, r, 1, 1)
        r += 1

        self.set_hosts = Gtk.Entry(hexpand=True)
        self.set_hosts.set_tooltip_text("Separate several hostnames with commas")
        g.attach(label("Hostname(s):"), 0, r, 1, 1)
        g.attach(self.set_hosts, 1, r, 2, 1)
        r += 1

        self.timer_switch = Gtk.Switch(halign=Gtk.Align.START)
        g.attach(label("Update in background:"), 0, r, 1, 1)
        g.attach(self.timer_switch, 1, r, 1, 1)
        r += 1

        self.interval = Gtk.SpinButton.new_with_range(1, 1440, 1)
        ib = Gtk.Box(spacing=6)
        ib.add(self.interval)
        ib.add(label("minutes"))
        g.attach(label("Check every:"), 0, r, 1, 1)
        g.attach(ib, 1, r, 2, 1)
        r += 1

        self.source_combo = Gtk.ComboBoxText()
        for k, t in IP_SOURCES:
            self.source_combo.append(k, t)
        self.source_combo.connect("changed", self._source_changed)
        g.attach(label("IP to publish:"), 0, r, 1, 1)
        g.attach(self.source_combo, 1, r, 2, 1)
        r += 1

        self.iface_combo = Gtk.ComboBoxText()
        g.attach(label("Interface:"), 0, r, 1, 1)
        g.attach(self.iface_combo, 1, r, 2, 1)
        r += 1

        self.manual_entry = Gtk.Entry(placeholder_text="e.g. 203.0.113.10")
        g.attach(label("Manual IP:"), 0, r, 1, 1)
        g.attach(self.manual_entry, 1, r, 2, 1)
        r += 1

        self.ipv6_check = Gtk.CheckButton(label="Also publish IPv6 (AAAA record), when available")
        g.attach(self.ipv6_check, 1, r, 2, 1)
        r += 1
        box.add(g)

        note = label(wrap=True)
        note.set_markup(
            "<small>Background updates run as a systemd user timer "
            "(<tt>noip-ddns.timer</tt>) while you are logged in, even with this window "
            "closed. To keep it running when logged out, run "
            "<tt>loginctl enable-linger $USER</tt>.\n"
            "Interface mode may not work while a VPN kill switch blocks other "
            "interfaces.</small>")
        box.add(note)

        self.settings_msg = label(wrap=True)
        box.add(self.settings_msg)
        save = Gtk.Button(label="Save settings")
        save.get_style_context().add_class("suggested-action")
        save.set_halign(Gtk.Align.END)
        save.connect("clicked", self.on_save)
        box.add(save)

        sw = Gtk.ScrolledWindow()
        sw.add(box)
        return sw

    def _build_log(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
        self.log_view = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                     wrap_mode=Gtk.WrapMode.WORD_CHAR)
        sw = Gtk.ScrolledWindow(vexpand=True)
        sw.add(self.log_view)
        box.pack_start(sw, True, True, 0)
        b = Gtk.Button(label="Refresh")
        b.set_halign(Gtk.Align.END)
        b.connect("clicked", lambda *_: self.refresh_log(True))
        box.add(b)
        return box

    # ------------------------------------------------------------ behaviour
    def show_main(self):
        cfg = core.load_config()
        self.account_label.set_text(cfg["username"])
        self.set_hosts.set_text(", ".join(cfg["hostnames"]))
        self.interval.set_value(cfg["interval_minutes"])
        self.timer_switch.set_active(core.timer_enabled())
        self.source_combo.set_active_id(cfg["ip_source"])
        self.iface_combo.remove_all()
        for n in core.list_interfaces():
            self.iface_combo.append(n, n)
        self.iface_combo.set_active_id(cfg["interface"] or core.default_interface())
        self.manual_entry.set_text(cfg["manual_ip"])
        self.ipv6_check.set_active(cfg["ipv6"])
        self._source_changed()
        self.stack.set_visible_child_name("main")
        self.refresh_status()
        self.refresh_log(True)
        self.do_update(False)

    def _source_changed(self, *_):
        src = self.source_combo.get_active_id()
        self.iface_combo.set_sensitive(src == "interface")
        self.manual_entry.set_sensitive(src == "manual")

    def _tick(self):
        if self.stack.get_visible_child_name() == "main":
            self.refresh_status()
            self.refresh_log()
        return True

    def refresh_status(self):
        cfg = core.load_config()
        s = core.load_state()
        self.ip_label.set_text(s.get("current_ip") or "…")
        self.st["hosts"].set_text(", ".join(cfg["hostnames"]))
        self.st["sent"].set_text(s.get("last_ip") or "—")
        self.st["updated"].set_text(fmt_time(s.get("last_update")))
        self.st["checked"].set_text(fmt_time(s.get("last_check")))
        self.st["result"].set_text(s.get("message") or "—")
        self.st["source"].set_text(s.get("ip_source") or "—")
        on = core.timer_enabled()
        self.st["timer"].set_text(
            f"On, every {cfg['interval_minutes']} min" if on else "Off (only when you click)")

        status = s.get("status")
        if status == "halted":
            self._info(Gtk.MessageType.ERROR,
                       f"Automatic updates stopped: {s.get('message')}\n"
                       "Fix it in Settings (or sign out and in again), then Save.")
        elif status == "error":
            self._info(Gtk.MessageType.WARNING, s.get("message", "Error"))
        elif s.get("current_ip") and s.get("last_ip") and s["current_ip"] != s["last_ip"]:
            self._info(Gtk.MessageType.WARNING,
                       "Your public IP changed and No-IP has not been updated yet.")
        else:
            self.infobar.hide()

    def _info(self, kind, text):
        self.infobar.set_message_type(kind)
        self.info_label.set_text(text)
        self.infobar.show()
        self.info_label.show()

    def refresh_dns(self):
        hosts = core.load_config()["hostnames"]

        def done(res, err):
            self.st["dns"].set_text(", ".join(res) if res else "could not resolve")
        if hosts:
            run_bg(lambda: core.resolve(hosts[0]), done)

    def refresh_log(self, force=False):
        import os
        try:
            m = os.path.getmtime(core.LOG_FILE)
        except OSError:
            m = 0
        if not force and m == self._log_mtime:
            return
        self._log_mtime = m
        buf = self.log_view.get_buffer()
        buf.set_text(core.read_log())
        GLib.idle_add(lambda: self.log_view.scroll_to_iter(buf.get_end_iter(), 0, False, 0, 1))

    def do_update(self, force):
        self.check_btn.set_sensitive(False)
        self.force_btn.set_sensitive(False)
        self.busy.start()

        def done(res, err):
            self.check_btn.set_sensitive(True)
            self.force_btn.set_sensitive(True)
            self.busy.stop()
            if err:
                core.log(f"[gui] {err}")
            self.refresh_status()
            self.refresh_dns()
            self.refresh_log()
        run_bg(lambda: core.run_update(force=force, origin="gui"), done)

    def on_copy(self, *_):
        ip = self.ip_label.get_text()
        if ip and ip != "…":
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(ip, -1)

    def on_scan(self, btn):
        btn.set_sensitive(False)
        self.scan_label.set_text("Scanning (up to 30 seconds)…")

        def done(res, err):
            btn.set_sensitive(True)
            if err:
                self.scan_label.set_text(str(err))
                return
            self.scan_label.set_text("\n".join(f"{k}:  {v}" for k, v in res.items()))
        run_bg(lambda: core.scan_interfaces(core.load_config()), done)

    def on_save(self, *_):
        cfg = core.load_config()
        hosts = [h.strip() for h in self.set_hosts.get_text().split(",") if h.strip()]
        src = self.source_combo.get_active_id() or "auto"
        manual = self.manual_entry.get_text().strip()
        if not hosts:
            return self._settings_msg("Enter at least one hostname.", True)
        if src == "manual" and not core._valid_public(manual, 4):
            return self._settings_msg("Manual IP must be a public IPv4 address.", True)
        if src == "interface" and not self.iface_combo.get_active_id():
            return self._settings_msg("Choose an interface.", True)
        cfg.update(hostnames=hosts, ip_source=src, manual_ip=manual,
                   interface=self.iface_combo.get_active_id() or "",
                   interval_minutes=int(self.interval.get_value()),
                   ipv6=self.ipv6_check.get_active())
        core.save_config(cfg)
        core.clear_halt()
        try:
            core.set_timer(self.timer_switch.get_active(), cfg["interval_minutes"])
        except core.DDNSError as e:
            return self._settings_msg(str(e), True)
        core.log("[gui] settings saved")
        self._settings_msg("Saved. Forcing an update with the new settings…", False)
        self.do_update(True)

    def _settings_msg(self, text, error):
        ctx = self.settings_msg.get_style_context()
        ctx.remove_class("error-text")
        ctx.remove_class("ok-text")
        ctx.add_class("error-text" if error else "ok-text")
        self.settings_msg.set_text(text)

    def on_signout(self, *_):
        d = Gtk.MessageDialog(transient_for=self, modal=True,
                              message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.OK_CANCEL,
                              text="Sign out of No-IP?")
        d.format_secondary_text("Your saved password is deleted and background updates "
                                "stop. Your hostname keeps its current IP.")
        resp = d.run()
        d.destroy()
        if resp != Gtk.ResponseType.OK:
            return
        cfg = core.load_config()
        cfg["password"] = ""
        core.save_config(cfg)
        try:
            core.set_timer(False, cfg["interval_minutes"])
        except core.DDNSError:
            pass
        core.log(f"[gui] signed out ({cfg['username']})")
        self.user_entry.set_text(cfg["username"])
        self.host_entry.set_text(", ".join(cfg["hostnames"]))
        self.stack.set_visible_child_name("login")


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.noipddns.Gui")
        self.win = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        if not self.win:
            self.win = Window(self)
        self.win.present()


def main():
    GLib.set_prgname(core.APP_ID)
    return App().run([])
