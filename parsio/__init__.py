import logging

__version__ = "0.0.10"

# Silent unless the application configures logging.
logging.getLogger(__name__).addHandler(logging.NullHandler())
