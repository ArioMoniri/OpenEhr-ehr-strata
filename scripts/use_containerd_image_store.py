#!/usr/bin/env python3
"""Turn on Docker Engine's containerd image store in a daemon configuration.

Usage: ``sudo python3 scripts/use_containerd_image_store.py /etc/docker/daemon.json``
and then restart Docker. The integration workflow runs it on the hosted runner
before the images are pulled; it uses the standard library only, because it
runs as root with the system Python, outside the project's environment.

Why: ``scripts/pull_images.py`` falls back to pulling a pinned digest from
``mirror.gcr.io`` and tagging it with the Docker Hub name that ``compose.yaml``
uses. In the classic image store (the ``overlay2`` storage driver, which the
hosted runner's Docker Engine 28 uses) the digest of an image is recorded per
registry, so ``name:tag@digest`` does not resolve after the tag and ``docker
compose up`` would pull from Docker Hub again. In the containerd image store
it resolves. Docker Engine 29 uses the containerd image store by default on a
new installation. See ADR-0018.

Every other setting in the file is kept.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

FEATURE = "containerd-snapshotter"


def enable(text: str) -> str:
    """Return the daemon configuration ``text`` with the feature turned on.

    An empty text is an empty configuration. Raises ``ValueError`` when the
    text is not a JSON object or its ``features`` is not an object.
    """
    try:
        config: Any = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as error:
        raise ValueError(f"the daemon configuration is not valid JSON: {error}") from error
    if not isinstance(config, dict):
        raise ValueError("the daemon configuration is not a JSON object")
    features = config.setdefault("features", {})
    if not isinstance(features, dict):
        raise ValueError("`features` in the daemon configuration is not a JSON object")
    features[FEATURE] = True
    return json.dumps(config, indent=2) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """Rewrite the configuration file given as the only argument."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print("usage: use_containerd_image_store.py DAEMON_JSON", file=sys.stderr)
        return 2
    path = Path(arguments[0])
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        updated = enable(current)
    except ValueError as error:
        print(f"use_containerd_image_store: {path}: {error}", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(updated, encoding="utf-8")
    print(f"{path}: {FEATURE} enabled; restart Docker for it to take effect")
    return 0


if __name__ == "__main__":
    sys.exit(main())
