# Live weather for the map

A scheduled job writes the weather over Bonn to one small file every hour:
[`weather.json`](https://raw.githubusercontent.com/robonn-club/isometric-bonn/weather/weather.json).
The map reads it to draw rain, snow, fog and cloud shadows.

The file is alone on the branch `weather`. Each run replaces that branch's single commit, so the
repository does not grow, `main` stays clean, and the map's site is not deployed again.

## The file has two parts, each with its own time

```json
{
 "credit": "Based on data from Deutscher Wetterdienst, averaged over Bonn (CC BY 4.0)",
 "radar": {"time": "2026-12-14T13:35:00Z", "rate_mm_h": 2.68, "wet_share": 1.0, "kind": "rain"},
 "station": {"time": "2026-12-14T13:00:00Z", "code": 8, "cloud": 100.0, "visibility_km": 46.9,
             "temperature": 9.5, "wind_from": 220.0, "wind_km_h": 11.0}
}
```

| Part | Source at DWD | New every | What it gives |
|---|---|---|---|
| `radar` | Composite RY, 1 km grid | 5 minutes | Mean rate over the wet cells, and the share of Bonn's 156 cells that are wet |
| `station` | Köln/Bonn airport, 10513 | hour, 40 minutes late | Weather code, cloud in %, visibility, temperature in °C, wind |

- `kind` is `rain`, `sleet` or `snow`. What the station sees decides. When it is dry there,
  precipitation at 1 °C and below counts as snow.
- `code` is DWD's own table from 1 to 31, not the WMO table.
- Times are in UTC. A value that the station did not report is `null`.

## When something fails, the last good values stay

- **One file is missing:** its part stays as published last, with its old time. The map ignores
  a radar part older than 2 hours and a station part older than 3 hours.
- **Both files are missing:** the job publishes nothing.
- **DWD changes a file's layout:** the script refuses to read it, so the map shows no wrong weather.
- **The published file is out of date:** the daily check fails, and GitHub sends one mail.

## Each run starts the next, because GitHub drops scheduled runs

GitHub started the hourly schedule only every 3 to 11 hours (2026-12-16 to 2026-12-24). Therefore
each run fetches the weather, waits 55 minutes and starts the next run. The schedule only starts
this chain, and starts it again if it breaks.

**An admin must set the wait once:** Settings → Environments → New environment → `hourly` → Wait
timer → 55 minutes. The timer uses no runner while it waits. Without it, no run starts the next
one, and only the schedule remains.

**To stop the chain,** disable the workflow "Weather" on the Actions page. Cancelling a run stops it
only until the next scheduled run.

## Four jobs run on GitHub Actions

| Workflow | When | What it does |
|---|---|---|
| `weather.yml` | every hour | fetches both files, replaces `weather.json` on the branch `weather` and starts the next run |
| `weather-check.yml` | daily | fails when the published file is too old for the map |
| `weather-alive.yml` | 1st of the month | commits the date to `weather/alive.txt` on `main`, because GitHub stops schedules after 60 days without activity |
| `weather-tests.yml` | when this folder changes | runs the tests |

## Run it yourself

```bash
cd weather
uv run --no-project --with-requirements requirements.txt python fetch_weather.py /tmp/weather.json
uv run --no-project --with-requirements requirements.txt --with pytest pytest
```

The script needs Python 3.12 and reads DWD's `robots.txt` before each download. The cells of
Bonn are stored in `bonn_cells.json`. If DWD ever moves its grid, that list must be made again.

## Licences

- **Weather data:** Based on data from [Deutscher Wetterdienst](https://www.dwd.de/copyright),
  averaged over Bonn, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The sample in
  `tests/samples/` is an unchanged extract from the same source.
- **Code:** [MIT](../LICENSE).
