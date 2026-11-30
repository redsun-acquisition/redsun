"""A service serving the map test controller as sharedbox boxes.

Run as `python -m mock_pkg.service.map_stand_in` by a session, which gives it
its prefix and its ready text.
"""

from __future__ import annotations

import asyncio

from mock_pkg.map_controller import MapController
from redsun.services import serve_controller
from redsun.services.sharedbox import BoxTransport


def main() -> int:
    asyncio.run(serve_controller(MapController(), BoxTransport()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
