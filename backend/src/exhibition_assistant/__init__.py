"""Safe exhibition assistant backend.

The model only suggests; this package decides. Identity, venue filters, tool checks,
data masking and calculations are enforced here, never in a prompt.
"""

from importlib.metadata import version

__version__ = version("exhibition-assistant")
