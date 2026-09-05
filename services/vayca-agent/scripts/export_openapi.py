"""Export the FastAPI application's OpenAPI document.

With no ``--output`` the document is written to stdout, which keeps generated
artifacts out of the source tree.  Use ``--output`` when a checked-in or CI
artifact is desired.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT / "src"))


def load_app() -> Any:
    """Load the service FastAPI app without starting a server."""

    failures: list[str] = []
    for module_name in ("vayca_agent.main", "vayca_agent.api"):
        try:
            module = importlib.import_module(module_name)
            app = getattr(module, "app")
            if not hasattr(app, "openapi"):
                raise TypeError(f"{module_name}.app does not expose openapi()")
            return app
        except (ImportError, AttributeError, TypeError) as exc:
            failures.append(f"{module_name}: {exc}")
    details = "; ".join(failures)
    raise RuntimeError(f"FastAPI app could not be imported ({details})")


def export_openapi(output: Path | None = None) -> dict[str, Any]:
    document = load_app().openapi()
    if not isinstance(document, dict) or not document.get("openapi"):
        raise RuntimeError("FastAPI returned an invalid OpenAPI document")
    encoded = json.dumps(document, indent=2, sort_keys=True) + "\n"
    if output is None:
        sys.stdout.write(encoded)
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(encoded, encoding="utf-8")
    return document


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        help="Write JSON to this path instead of stdout",
    )
    return parser


if __name__ == "__main__":
    try:
        export_openapi(_parser().parse_args().output)
    except (OSError, RuntimeError) as exc:
        raise SystemExit(f"OpenAPI export failed: {exc}") from exc
