"""Small checks on the backend's figures, shared by the readers of VMs and Function apps."""
import sys

MIN_SAMPLES = 84     # half of the hourly samples in 7 days
# How far apart Azure Monitor can take its samples, in seconds. It also knows longer ones,
# but those look the same as hourly samples with idle hours left out, which would make the
# load of a busy hour look many times smaller than it was.
INTERVALS = (60, 300, 900, 1800, 3600)


def same(a, b) -> bool:
    """Azure ignores letter case in IDs, types and sizes."""
    return isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower()


def number(value, high: float = sys.float_info.max) -> float | None:
    """The value if it is a usable figure from 0 to `high`. NaN fails both comparisons."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if 0 <= value <= high else None


def sample_interval(hours: float, samples: float) -> int | None:
    """The seconds between two samples, or None when it is under a minute."""
    # N samples span at least N - 1 intervals. Rounded down to a real interval:
    # gaps in the data would otherwise give a longer one, and make the load
    # look smaller than it was.
    apart = hours * 3600 / (samples - 1)
    return max((i for i in INTERVALS if i <= apart), default=None)
