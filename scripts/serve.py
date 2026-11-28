"""Start GeoFind without Streamlit's automatic network address discovery."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    os.chdir(ROOT)
    from streamlit import net_util
    from streamlit.web import cli

    # Streamlit 1.66 probes public infrastructure on wildcard startup and
    # may do so on WebSocket requests with an unrecognized Origin.
    net_util.get_external_ip = net_util.get_internal_ip = lambda: None
    cli.main(
        [
            "run",
            "app.py",
            *sys.argv[1:],
            "--browser.gatherUsageStats=false",
        ],
        prog_name="geofind",
    )


if __name__ == "__main__":
    main()
