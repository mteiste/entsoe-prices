# ENTSO-E Electricity Prices for Home Assistant

Fetches day-ahead electricity prices from the [ENTSO-E Transparency
Platform](https://transparency.entsoe.eu/) and exposes them as a Home
Assistant sensor, priced in c/kWh with optional VAT.

## Installation

### Via the Marketplace (Home Assistant 2026.11 and newer, recommended)

Home Assistant 2026.11 replaced HACS with the built-in Marketplace. This
integration isn't in its catalog, so add it from its GitHub link:

1. Go to **Settings → Marketplace** (administrators only). On the first visit,
   accept the community-content warning.
2. In the upper-right corner, select **Add from link**.
3. Under **GitHub link**, enter `mteiste/entsoe-prices` (or the full
   `https://github.com/mteiste/entsoe-prices`) and select **Add**.
4. Open the repository's page, select **Install**, check the version and
   select **Install** again.
5. Restart Home Assistant if a repair under **Settings → System → Repairs**
   asks you to.

Adding a repository from a link needs a connected GitHub account, because
the Marketplace reads it directly from GitHub. If none is connected yet, the
Marketplace asks you to connect one when you add the repository. Browsing
and installing catalog content doesn't need one.

Each release of this repository contains the `hacs.json` that the
Marketplace requires. New releases show up under **Settings → Updates**.

### Via HACS (Home Assistant 2026.10 and older)

This integration isn't in the default HACS store, so it needs to be added as
a custom repository first:

1. In Home Assistant, go to **HACS → Integrations**.
2. Click the **⋮** menu (top right) → **Custom repositories**.
3. Add `https://github.com/mteiste/entsoe-prices` as the repository, with
   category **Integration**.
4. Find "ENTSO-E Electricity Prices" in HACS and click **Download**.
5. Restart Home Assistant.

Future updates show up in HACS like any other installed integration.

### Manual install

1. Copy `custom_components/entsoe_prices` into your Home Assistant
   `config/custom_components/` directory.
2. Restart Home Assistant.

### Add the integration

1. Go to **Settings → Devices & Services → Add Integration** and search for
   "ENTSO-E".
2. Enter your ENTSO-E API key (request one from the [ENTSO-E Transparency
   Platform](https://transparency.entsoe.eu/) under your account settings),
   choose your bidding zone, and set your VAT percentage.

To change the API key, bidding zone, or VAT later, open the integration's
entry under **Settings → Devices & Services** and use **Reconfigure**.

## Entity

Each config entry creates one `sensor.electricity_price` entity:

- **State**: current hour's price in c/kWh (including VAT).
- **Attributes**: `raw_today`, `raw_tomorrow` (full price curves),
  `tomorrow_valid`, `next_hour_price`, `today_min`, `today_max`,
  `today_average`.

Fetched prices are saved in Home Assistant's storage
(`.storage/entsoe_prices.<entry id>`), so they survive a restart. If ENTSO-E
can't be reached when Home Assistant starts, the sensor keeps working from
the saved prices as long as they cover the current hour. Days that are over
are dropped from the file.

The integration asks ENTSO-E for prices every hour. While tomorrow's prices
are missing and due (from 12 hours before local midnight: in Finland 10:00
UTC in winter, 09:00 UTC in summer), it asks every 15 minutes until they're
complete. A failed fetch of tomorrow's prices is logged as a warning; a reply
without them yet is logged at debug level. If ENTSO-E doesn't answer within
30 seconds, the next request waits longer (60 s, then at most 120 s). It goes
back to 30 s once ENTSO-E answers again without a server error; after a
server error (HTTP 5xx) it keeps the longer wait.

## Development

```bash
make setup   # create .venv and install test dependencies into it
make test    # run the test suite
make check-api  # one live request to ENTSO-E: is the API up, is the key good?
make clean   # remove .venv and __pycache__ dirs
```

`make setup` creates an isolated virtual environment via
[`uv`](https://docs.astral.sh/uv/) rather than installing into your
system/user Python, which would otherwise pull in ~140 packages
(homeassistant's full dependency tree) outside any project isolation.
`uv` is used instead of the stdlib `python3 -m venv` since the latter
requires an `ensurepip`-enabled Python, which isn't always installed by
default.

`make test` runs `.venv/bin/python -m pytest -v` — always go through the
venv's own interpreter, not a bare `pytest` invocation or your system
Python; the bare console-script entry point doesn't reliably add the repo
root to `sys.path`, which this source tree relies on since it isn't
pip-installed.

No live network calls are made in the test suite; `EntsoeApiClient` is
always mocked or faked. To check the real API, `make check-api` asks for
today's Finnish prices with the key in `./APIKEY` (git-ignored) and reports
UP, KEY PROBLEM, NO DATA or DOWN / ERROR; it exits non-zero for anything
but UP. Pick another zone or key with
`make check-api AREA=<EIC code> KEY_FILE=<path>`. Tests that depend on wall-clock time use the
`freezer` fixture (from `pytest-freezer`) to pin the clock rather than
partially mocking individual `dt_util` calls — partial mocks have
previously caused tests to pass only on specific calendar dates.

### Running against a real Home Assistant instance

```bash
make devrun  # launch a disposable HA instance in ./dev_config
```

This runs Home Assistant Core directly from the `hass` binary already
present in `.venv` (pulled in as a dependency of
`pytest-homeassistant-custom-component`), pointed at `dev_config/`, a
throwaway config directory with `custom_components/entsoe_prices`
symlinked in. It's a brand-new, isolated HA instance — unrelated to any
real/production Home Assistant setup — so there's no risk of touching
production state.

On first run it opens the normal onboarding wizard (create a local admin
account) at `http://localhost:8123`; after that, add the integration via
**Settings → Devices & Services → Add Integration → ENTSO-E**. `dev_config/`
is gitignored and safe to delete (`rm -rf dev_config`) to start over.

Note this runs HA Core only — no Supervisor/add-ons, so it won't fully
match a HAOS production install. If you need closer parity, run the
official `homeassistant/home-assistant` Docker image with its own
bind-mounted config directory instead.

## License

[MIT](LICENSE)
