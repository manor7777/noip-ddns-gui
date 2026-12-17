"""Command line entry point: GUI by default, headless with --update."""
import argparse
import sys

from . import core


def main():
    p = argparse.ArgumentParser(prog="noip-ddns-gui", description="No-IP dynamic DNS updater")
    p.add_argument("--update", action="store_true", help="run one update cycle without the GUI")
    p.add_argument("--force", action="store_true", help="with --update: send even if IP is unchanged")
    p.add_argument("--status", action="store_true", help="print the saved status")
    p.add_argument("--version", action="version", version=core.VERSION)
    a = p.parse_args()
    if a.status:
        s = core.load_state()
        cfg = core.load_config()
        print(f"hostnames: {', '.join(cfg['hostnames']) or '-'}")
        for k in ("status", "current_ip", "last_ip", "message"):
            print(f"{k}: {s.get(k, '-')}")
        return 0
    if a.update:
        r = core.run_update(force=a.force, origin="cli" if sys.stdin.isatty() else "timer")
        print(f"{r['status']}: {r.get('message', '')}")
        return 0 if r["status"] in ("ok", "unchanged", "not_configured") else 1
    from . import gui
    return gui.main()


if __name__ == "__main__":
    sys.exit(main())
