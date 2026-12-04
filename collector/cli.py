"""Command-line interface for AI Quota Monitor collector daemon."""
import argparse
import json
import os
import secrets
import sys

from collector.config import (
    DEFAULT_CONFIG_FILE,
    TAILSCALE_WAIT_SECONDS,
    add_trusted_network,
    build_trusted_network_entry,
    detect_network,
    init_config,
    load_config,
    resolve_listen_host,
    save_config,
    trusted_network_entries,
)
from collector.launchd_agent import display_path, install_launch_agent
from collector.crypto_relay import encrypt_snapshot, publish_to_gist
from collector.providers import collect_all_quotas
from collector.server import QuotaHTTPServer
from collector.smart_prime import evaluate_smart_prime
from collector.storage import QuotaStorage


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="ai-quota-collector",
        description="macOS Companion Quota Collector & Encrypted Relay for AI Quota Monitor",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. collect
    collect_parser = subparsers.add_parser("collect", help="Collect quota from providers and print snapshot")
    collect_parser.add_argument("--json", action="store_true", help="Output raw normalized JSON")
    collect_parser.add_argument("--publish", action="store_true", help="Publish encrypted snapshot to GitHub Gist")
    collect_parser.add_argument("--force-prime", action="store_true", help="Force Grok token priming turn")
    collect_parser.add_argument("--db-path", type=str, default=None, help="Path to SQLite history.db")
    collect_parser.add_argument("--config", type=str, default=None, help="Path to config.json")

    # 2. serve
    serve_parser = subparsers.add_parser("serve", help="Run authenticated Tailscale HTTP server daemon")
    serve_parser.add_argument("--host", type=str, default=None, help="Bind host (default: 127.0.0.1 or 'tailscale')")
    serve_parser.add_argument("--port", type=int, default=None, help="Bind port (default: 8741)")
    serve_parser.add_argument(
        "--lan-host",
        type=str,
        default=None,
        help="Optional home-LAN address: '' (off), 'auto' (default-route IPv4), or an explicit RFC1918 IPv4",
    )
    serve_parser.add_argument("--db-path", type=str, default=None, help="Path to SQLite history.db")
    serve_parser.add_argument("--config", type=str, default=None, help="Path to config.json")

    # 3. prime
    prime_parser = subparsers.add_parser("prime", help="Evaluate Grok token expiry and optionally trigger priming")
    prime_parser.add_argument("--force", action="store_true", help="Force priming regardless of expiry or active hours")
    prime_parser.add_argument("--config", type=str, default=None, help="Path to config.json")

    # 4. init-config
    init_parser = subparsers.add_parser("init-config", help="Initialize ~/.config/ai-quota-monitor/config.json")
    init_parser.add_argument("--path", type=str, default=None, help="Config path override")
    init_parser.add_argument("--force", action="store_true", help="Overwrite existing config")

    # 5. install-launchd
    launchd_parser = subparsers.add_parser("install-launchd", help="Install macOS launchd daemon plist")
    launchd_parser.add_argument("--plist-path", type=str, default=None, help="Destination plist path")
    launchd_parser.add_argument("--python-path", type=str, default=None, help="Python executable path")
    launchd_parser.add_argument("--dry-run", action="store_true", help="Print plist without writing")
    launchd_parser.add_argument(
        "--no-load",
        action="store_true",
        help="Write the plist without bootstrapping launchd",
    )

    # 6. lan-trust
    lan_trust_parser = subparsers.add_parser(
        "lan-trust",
        help="Print or add the current network to lanTrustedNetworks",
    )
    lan_trust_parser.add_argument("--name", type=str, default=None, help="Label for the trusted network")
    lan_trust_parser.add_argument(
        "--no-gateway-mac",
        action="store_true",
        help="Match by subnet only (skip the gateway MAC check)",
    )
    lan_trust_parser.add_argument("--write", action="store_true", help="Append the entry to config.json")
    lan_trust_parser.add_argument("--config", type=str, default=None, help="Path to config.json")

    args = parser.parse_args()

    if args.command == "init-config":
        cfg = init_config(args.path, force=args.force)
        print("Initialized configuration file with generated keys.")
        return

    if args.command == "install-launchd":
        target_path = os.path.expanduser(
            args.plist_path or "~/Library/LaunchAgents/com.aiquotamonitor.collector.plist"
        )
        py_bin = args.python_path or sys.executable or "/usr/bin/python3"
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        plist_content = install_launch_agent(
            target_path=target_path,
            python_bin=py_bin,
            repo_root=repo_root,
            dry_run=args.dry_run,
            load=not args.no_load,
        )
        shown = display_path(target_path)
        if args.dry_run:
            print(f"Dry-run target: {shown}")
            print(plist_content)
            return
        print(f"Installed launchd agent at {shown}")
        in_launch_agents = os.path.realpath(os.path.dirname(os.path.abspath(target_path))) == os.path.realpath(
            os.path.expanduser("~/Library/LaunchAgents")
        )
        if args.no_load:
            print("Bootstrap skipped (--no-load).")
        elif in_launch_agents:
            print("Bootstrapped com.aiquotamonitor.collector for this login session.")
            print("It starts again at the next login. Logs: ~/Library/Logs/ai-quota-monitor/")
        else:
            print("Bootstrap skipped because the plist is outside ~/Library/LaunchAgents.")
        print(
            "Healthchecks pings stay off until healthchecksPingUrl is set in "
            "~/.config/ai-quota-monitor/config.json."
        )
        return

    if args.command == "lan-trust":
        fingerprint = detect_network()
        if fingerprint is None:
            print(
                "Could not detect the current network (no default route or IPv4).",
                file=sys.stderr,
            )
            raise SystemExit(1)
        try:
            entry = build_trusted_network_entry(
                fingerprint,
                args.name,
                include_gateway_mac=not args.no_gateway_mac,
            )
        except ValueError:
            print(
                "Refusing to trust a non-RFC1918 network. Only 10/8, 172.16/12, "
                "and 192.168/16 subnets can be added.",
                file=sys.stderr,
            )
            raise SystemExit(1)
        print(json.dumps(entry, indent=2))
        if not entry.get("gatewayMac") and not args.no_gateway_mac:
            print(
                "No gateway MAC detected; this entry matches by subnet only.",
                file=sys.stderr,
            )
        if args.write:
            path = args.config or os.environ.get("AQM_CONFIG_PATH") or DEFAULT_CONFIG_FILE
            cfg = load_config(path)
            added = add_trusted_network(cfg, entry)
            if added:
                save_config(cfg, path)
                print(f"Added trusted network '{entry['name']}' to {display_path(path)}")
            else:
                print(
                    f"Trusted network '{entry['name']}' is already configured; config unchanged."
                )
        return

    config_path = getattr(args, "config", None)
    cfg = load_config(config_path)

    if args.command == "collect":
        db_path = args.db_path or cfg.get("dbPath")
        storage = QuotaStorage(db_path=db_path)
        snapshot = collect_all_quotas(
            storage=storage,
            force_prime=args.force_prime,
            active_hours_start=cfg.get("activeHoursStart", "08:00"),
            active_hours_end=cfg.get("activeHoursEnd", "22:00"),
        )

        if args.publish:
            relay_key = cfg.get("relayKeyHex")
            gist_id = cfg.get("gistId")
            if not relay_key or not gist_id:
                print("Error: --publish requires relayKeyHex and gistId in config or env", file=sys.stderr)
            else:
                plaintext = json.dumps(snapshot).encode("utf-8")
                envelope = encrypt_snapshot(plaintext, relay_key, snapshot.get("capturedAt"))
                res = publish_to_gist(envelope, gist_id=gist_id)
                if not res.get("ok"):
                    print(f"Relay publish warning: {res.get('error')}", file=sys.stderr)

        print(json.dumps(snapshot, indent=2))

    elif args.command == "serve":
        requested_host = args.host or cfg.get("host") or "127.0.0.1"
        announced = {"waiting": False}

        def _on_wait() -> None:
            if not announced["waiting"]:
                print("Waiting for Tailscale IPv4 before binding...", file=sys.stderr)
                announced["waiting"] = True

        wait_seconds = TAILSCALE_WAIT_SECONDS if requested_host == "tailscale" else 0
        try:
            host = resolve_listen_host(
                requested_host,
                wait_seconds=wait_seconds,
                on_wait=_on_wait,
            )
        except KeyboardInterrupt:
            raise SystemExit(130)
        if not host:
            print(
                "Tailscale IPv4 is not available yet. Exiting so launchd can retry.",
                file=sys.stderr,
            )
            raise SystemExit(75)
        port = args.port or cfg.get("port", 8741)
        db_path = args.db_path or cfg.get("dbPath")
        storage = QuotaStorage(db_path=db_path)
        target_cfg_path = config_path or DEFAULT_CONFIG_FILE
        bearer_token = (cfg.get("bearerToken") or "").strip()
        lan_host_spec = args.lan_host if args.lan_host is not None else (cfg.get("lanHost") or "")
        lan_host_spec = str(lan_host_spec).strip()
        if not bearer_token:
            bearer_token = secrets.token_hex(32)
            cfg["bearerToken"] = bearer_token
            # Persist to config if file exists
            try:
                if os.path.exists(target_cfg_path):
                    save_config(cfg, target_cfg_path)
            except Exception:
                pass

        server = QuotaHTTPServer(
            host=host,
            port=port,
            bearer_token=bearer_token,
            storage=storage,
            config=cfg,
            config_path=target_cfg_path,
            lan_host_spec=lan_host_spec,
            lan_trusted_networks=trusted_network_entries(cfg),
        )
        print(f"Starting Tailscale Quota Daemon on http://{host}:{port}")
        if lan_host_spec and not trusted_network_entries(cfg):
            print(
                "LAN listener disabled: lanHost is set but lanTrustedNetworks is empty. "
                "Add this network with: python3 -m collector lan-trust --write",
                file=sys.stderr,
            )
        elif lan_host_spec:
            print(
                "LAN listener enabled "
                f"(lanHost={lan_host_spec}; trusted networks={len(trusted_network_entries(cfg))}; "
                "HMAC-signed requests only, never a bearer token)"
            )
        else:
            print("LAN listener disabled (set lanHost or --lan-host to enable it)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down server...")
            server.shutdown()

    elif args.command == "prime":
        result = evaluate_smart_prime(
            active_hours_start=cfg.get("activeHoursStart", "08:00"),
            active_hours_end=cfg.get("activeHoursEnd", "22:00"),
            force=args.force,
        )
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
