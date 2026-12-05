"""Bhushir Daily: a personal morning newspaper for Kindle."""

__version__ = "0.1.0"

import warnings as _warnings

from bs4 import XMLParsedAsHTMLWarning as _XMLWarning

_warnings.filterwarnings("ignore", category=_XMLWarning)
