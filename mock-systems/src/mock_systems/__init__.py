"""Stand-ins for the existing systems: synthetic data only.

These services play the "existing systems" of the design: a transport fleet API, a partner
carrier API with a different record shape, a document store with versions and approval status,
and a generator for the handling PDFs. Like real legacy systems, they return restricted fields
(insurance valuations, personal contacts); hiding them is the assistant's job.
"""

from importlib.metadata import version

__version__ = version("mock-systems")
