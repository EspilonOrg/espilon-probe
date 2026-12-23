"""probe - one CLI for the physical layer (RF + hardware buses).

Same commands against a virtual target (virtual backend) and on real hardware (serial,
socketcan, hci, ftdi). See ARCHITECTURE.md.

`__version__` is the single place the version is written: pyproject.toml reads it (dynamic
version), and `probe --version` prints it.
"""

__version__ = "1.1.0"
