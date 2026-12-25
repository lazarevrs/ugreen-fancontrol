"""Fan control for UGREEN DXP6800 Pro (TrueNAS) with IT8613E chip.

Modules:
  - config.py   - Constants and configuration
  - hardware.py - IT8613E chip I/O and hwmon sensors
  - control.py  - Control loop, curves and modes
  - api.py      - HTTP API and web interface
"""

from control import main


if __name__ == "__main__":
    main()
