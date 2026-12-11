"""What build is actually running, for ``/health``.

A container is built from a source copy, not from a checkout, so it carries no
``.git`` and cannot tell you its commit by itself. That matters: a rebuild that
quietly reuses a cached layer produces an image of the *old* code while the
source on disk is new, and the two are indistinguishable from the browser.

So three things are reported, strongest first:

``commit``
    The commit the image was built from, passed in as the ``GIT_SHA`` build
    argument. Exact, but only present when the build supplies it.
``code_fingerprint``
    A hash of the installed Python source. Always present and always changes
    when the code does, so two deployments can be compared even when neither
    knows its commit.
``asset_types``
    The asset kinds this build can parse. Reads as a feature list: if
    ``BSERVICE`` is missing, this image predates business-service support, and
    no SHA is needed to know it.
"""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path
from typing import Dict, List

#: Set from the ``GIT_SHA`` build argument in the Dockerfile.
_COMMIT_ENV = "BUILD_SHA"

#: Placeholder for a build that was not told its commit.
UNKNOWN = "unknown"


def version() -> str:
    """The distribution version, or ``unknown`` when not installed."""
    try:
        from importlib.metadata import version as _version
        return _version("iics-parser")
    except Exception:
        return UNKNOWN


def commit() -> str:
    """The commit this build came from, if the build was told."""
    return (os.environ.get(_COMMIT_ENV) or "").strip() or UNKNOWN


@lru_cache(maxsize=1)
def code_fingerprint() -> str:
    """A short hash over the installed source.

    Covers every ``.py`` file in the package, path included, so a moved file
    changes the hash as surely as an edited one. Cached: the files cannot
    change under a running process.
    """
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    try:
        for path in sorted(root.rglob("*.py")):
            digest.update(str(path.relative_to(root)).encode())
            digest.update(path.read_bytes())
    except OSError:
        return UNKNOWN
    return digest.hexdigest()[:12]


def asset_types() -> List[str]:
    """The asset kinds this build knows how to parse."""
    from .extract.package import _PARSEABLE_TYPES
    return sorted(_PARSEABLE_TYPES)


def summary() -> Dict[str, object]:
    """Everything ``/health`` reports about the running build."""
    return {
        "version": version(),
        "commit": commit(),
        "code_fingerprint": code_fingerprint(),
        "asset_types": asset_types(),
    }
