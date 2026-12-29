# flight-tracker

Live map for any flight to or from Santo Domingo (SDQ). Pick an airline, flight number and departure date, then share the link:

    https://tineoc.github.io/flight-tracker/?flight=DM2363&date=2026-12-29

The date is the departure date where the flight leaves. To share a filtered list of flights, use the airports instead: `?from=EWR&to=SDQ`. Use the operating airline's number, since codeshare numbers are not broadcast.

## How it works

- `index.html` is a static page on GitHub Pages.
- `track.py` runs in the `Track SDQ flights` workflow. Once a minute it asks adsb.fi and adsb.lol for every known SDQ flight and saves the result to the `data` branch. Flights are kept for 30 days.
- Known flights come from the adsb.lol route list, refreshed daily. Flights missing from it are looked up on adsbdb once they come within 250 nautical miles of SDQ.
- The receivers are run by volunteers and do not cover the open ocean. The page then shows an estimated position, and the flight is closed as probably landed if no signal returns.

Each run lasts about 5.4 hours, and a scheduled run waits in line to take over. If updates stop, start the workflow by hand from the Actions tab.

Run the tests with `python3 -m unittest`. Run one pass locally with `DATA_DIR=/tmp/data python3 track.py --once`.
