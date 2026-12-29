"""gohvio-mcp: run the server over stdio, online, or set up an installation.

    gohvio-mcp init --home ~/gohvio-acme --id acme --name "Acme Inc"
    gohvio-mcp --home ~/gohvio-acme            # stdio server for any MCP client
    gohvio-mcp --home ~/gohvio-home --create-home   # same, and make the folder on first start
    gohvio-mcp --home ~/gohvio-acme --http     # online, for one owner (needs GOHVIO_MCP_OWNER_KEY)
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from gohvio_rules.settings import setting


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gohvio-mcp", description="Gohvio MCP server (stdio).")
    ap.add_argument("command", nargs="?", choices=["serve", "init"], default="serve")
    ap.add_argument("--home", default=os.environ.get("GOHVIO_HOME", ""),
                    help="this business's installation folder (or set GOHVIO_HOME)")
    ap.add_argument("--id", help="init: installation id, e.g. acme")
    ap.add_argument("--name", default="", help="init: business name")
    ap.add_argument("--create-home", action="store_true",
                    help="serve: if --home does not exist yet, create it with demo files (one-click installs)")
    ap.add_argument("--http", action="store_true", default=setting("HTTP") == "1",
                    help="serve online (streamable HTTP) for one owner; needs GOHVIO_MCP_OWNER_KEY")
    ap.add_argument("--host", default=setting("HOST", default="127.0.0.1"),
                    help="online: address to listen on (0.0.0.0 on a server)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")), help="online: port")
    args = ap.parse_args(argv)
    if not args.home:
        ap.error("--home (or GOHVIO_HOME) is required: one folder per business")
    home = Path(args.home)
    # stdout is the MCP channel: logs go to stderr only, and never include secrets.
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    if args.command == "init":
        from gohvio_rules.instance import InstanceError, init_home
        if not args.id:
            ap.error("init needs --id")
        try:
            path = init_home(home, args.id, args.name)
        except (InstanceError, ValueError) as e:
            print(getattr(e, "message", str(e)), file=sys.stderr)
            return 1
        print(f"Created installation at {path}. Edit business/definitions.yaml and sources.yaml.", file=sys.stderr)
        return 0
    from gohvio_rules.instance import InstanceError, ensure_home, loose_permissions
    if args.create_home:
        try:
            ensure_home(home)
        except (InstanceError, OSError) as e:
            print(f"{getattr(e, 'message', e)} {getattr(e, 'next_step', '')}", file=sys.stderr)
            return 1
    from gohvio_mcp.server import build
    owner_auth = None
    if args.http:
        from gohvio_mcp import online
        try:
            url = online.public_url_from_env(dict(os.environ), args.port)
            state = Path(setting("STATE_DIR") or (home.expanduser() / ".online"))
            owner_auth = online.OwnerAuth(setting("OWNER_KEY", default="") or "", url, state)
        except online.OnlineConfigError as e:
            print(str(e), file=sys.stderr)
            return 1
    try:
        server = build(home, owner_auth=owner_auth)
    except InstanceError as e:
        print(f"{e.message} {e.next_step}", file=sys.stderr)
        return 1
    # A server is one user, and Windows does not use these permission bits.
    loose = [] if owner_auth or os.name == "nt" else loose_permissions(home.expanduser().resolve())
    if loose:
        print("Warning: other users on this machine can read parts of this installation, e.g. "
              f"{loose[0]}. Run: chmod -R go-rwx '{home}'", file=sys.stderr)
    if owner_auth is not None:
        from urllib.parse import urlparse
        from mcp.server.transport_security import TransportSecuritySettings
        public = urlparse(owner_auth.public_url)
        hosts = [public.netloc, f"localhost:{args.port}", f"127.0.0.1:{args.port}"]
        print(f"Gohvio MCP online at {owner_auth.public_url}/mcp (owner sign-in at /login).", file=sys.stderr)
        server.run("streamable-http", host=args.host, port=args.port,
                   transport_security=TransportSecuritySettings(allowed_hosts=hosts,
                                                                allowed_origins=[owner_auth.public_url]))
        return 0
    server.run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
