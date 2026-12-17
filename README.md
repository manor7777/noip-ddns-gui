# No-IP DDNS GUI

A small desktop app for Ubuntu that keeps a [No-IP](https://www.noip.com) dynamic DNS hostname pointed at your computer's **public IP address**: the address the internet actually sees.

It was built for allowlisting a home or roaming connection in a server firewall by hostname. It works behind **CGNAT** (for example 5G routers), where your router's WAN address isn't your real public IP, and behind a **VPN**, where the IP that matters is the VPN exit.

> Not affiliated with or endorsed by No-IP / Vitalwerks. It uses No-IP's public update API.

## Features

- **Sign-in page.** Enter your No-IP username and password, or a **DDNS Key** if you sign in to No-IP with Google or use 2FA.
- **Public IP detection** through several external services (ipify, icanhazip, AWS checkip, ifconfig.me). Private and CGNAT (`100.64.0.0/10`) answers are rejected.
- **Background updates** through a systemd user timer (default every 5 minutes) that keeps running when the window is closed. It only contacts No-IP when the IP changes, or when public DNS disagrees with it.
- **Choose which IP to publish:** what the internet sees (default), the IP through a specific network interface, or a manual IP. IPv6 (AAAA) is optional.
- **Network path scan** that shows the public IP through the default route and through each interface, so you can see the effect of a VPN or CGNAT.
- **Safe failure handling.** On `badauth`, `nohost` or `abuse` it stops until you fix the settings. On `911` it waits 30 minutes. It never retries in a tight loop.
- **Private credentials.** They're stored in `~/.config/noip-ddns-gui/config.json` with mode `0600`.

## Install

Build the `.deb` yourself:

```bash
sudo apt install python3 python3-gi gir1.2-gtk-3.0 fakeroot dpkg-dev
./build.sh
sudo apt install ./dist/noip-ddns-gui_1.0.0_all.deb
```

Or download the latest `.deb` from [Releases](https://github.com/manor7777/noip-ddns-gui/releases/latest), with no build needed:

```bash
gh release download -R manor7777/noip-ddns-gui -p '*.deb' && sudo apt install ./noip-ddns-gui_*_all.deb
```

### Making a release

Bump `VERSION` in `src/noipddns/core.py`, commit, then tag and push:

```bash
git tag v1.0.1 && git push origin v1.0.1
```

GitHub Actions builds the `.deb` and attaches it to the release.

Then open **No-IP DDNS** from your app menu.

## Signing in with a Google No-IP account

No-IP's update API takes only a username and password. If you log in to No-IP with Google, or use 2FA:

1. On noip.com, go to **Dynamic DNS → DDNS Keys** and create a key for your hostname(s).
2. Enter the generated username and password in the app.
3. For the hostname, use your hostname, or `all.ddnskey.com` to update every host in the key.

A DDNS key can only update DNS, so your main account stays safe.

## Command line

```bash
noip-ddns-gui            # open the GUI
noip-ddns-gui --update   # one update cycle (this is what the timer runs)
noip-ddns-gui --update --force
noip-ddns-gui --status
journalctl --user -u noip-ddns.service
```

Background updates run while you're logged in. To keep them running when you're logged out:

```bash
loginctl enable-linger $USER
```

## Notes on firewalls

Most firewalls (ufw, iptables, many cloud firewalls) resolve a hostname **once**, when the rule is created. To follow IP changes, the firewall or a script on the server must look the hostname up again regularly. No-IP records have a 60-second TTL.

If your public IP is a shared VPN exit IP, other customers of that VPN share it too. Use key-only SSH authentication.

## Requirements

Ubuntu 22.04 or newer (or another Debian-based distro with systemd), Python 3.8+ and GTK 3. No third-party Python packages.

## License

MIT, see [LICENSE](LICENSE).
