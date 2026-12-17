"""EVbro — self-hosted telemetry, analytics and control for Ebro vehicles."""
import os

DEV_VERSION = "0.0.0+dev"


def build_version() -> str:
    """Version of the build (`EVBRO_VERSION` build argument): `2026.12.1` for a release, `2026.12.1-4-gabc1234` for a build four
    commits after it (git describe), DEV_VERSION when unknown. Versions are dates, AAAA.MM.N (docs/deployment.md, «Versiones»)."""
    value = (os.environ.get("EVBRO_VERSION") or "").strip()
    return (value[1:] if value.startswith("v") else value)[:40] or DEV_VERSION


__version__ = build_version()               # read once, for FastAPI's metadata; /api/version reads it again


def build_commit() -> str | None:
    """Commit the image was built from (`EVBRO_COMMIT` build argument), or None when unknown."""
    value = (os.environ.get("EVBRO_COMMIT") or "").strip()
    return value[:40] or None
