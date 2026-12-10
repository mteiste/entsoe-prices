"""Check that the ENTSO-E API is up, with one real request for today's prices.

Goes through the integration's own EntsoeApiClient, so the reply is judged
exactly as Home Assistant would judge it. Run it with `make check-api`.

Exit status: 0 when prices came back, 1 for any other outcome.
The API key is never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import aiohttp  # noqa: E402

from custom_components.entsoe_prices.api import (  # noqa: E402
    EntsoeApiClient,
    EntsoeApiError,
    EntsoeAuthError,
    EntsoeNoDataError,
)

DEFAULT_AREA = "10YFI-1--------U"  # Finland


async def check(api_key: str, area: str) -> int:
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    async with aiohttp.ClientSession() as session:
        client = EntsoeApiClient(session, api_key)
        try:
            points = await client.async_get_prices(area, today, today + timedelta(days=1))
        except EntsoeAuthError as err:
            print(f"KEY PROBLEM: API is up but rejected the key: {err}")
            return 1
        except EntsoeNoDataError as err:
            print(f"NO DATA: API responded, but has no prices for {area} today: {err}")
            return 1
        except EntsoeApiError as err:
            print(f"DOWN / ERROR: {err}")
            return 1

    prices = [p.price_eur_per_mwh for p in points]
    print(
        f"UP: {len(points)} prices for {area}, "
        f"{points[0].start:%Y-%m-%d %H:%M}Z to {points[-1].end:%Y-%m-%d %H:%M}Z, "
        f"min {min(prices):.2f} / max {max(prices):.2f} EUR/MWh"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--key-file", default=str(REPO_ROOT / "APIKEY"))
    parser.add_argument("--area", default=DEFAULT_AREA, help="EIC area code")
    args = parser.parse_args()

    key_path = Path(args.key_file)
    if not key_path.is_file():
        print(f"No API key file at {key_path}", file=sys.stderr)
        return 1
    api_key = key_path.read_text().strip()
    if not api_key:
        print(f"API key file {key_path} is empty", file=sys.stderr)
        return 1
    return asyncio.run(check(api_key, args.area))


if __name__ == "__main__":
    sys.exit(main())
