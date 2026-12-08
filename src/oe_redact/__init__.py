"""The old name of `redact`, kept so PACT and PATH run unchanged until they import `redact`. Every `oe_redact.X`
is `redact.X`, the same module object, and `python -m oe_redact.ner setup` runs `redact.ner`."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import sys

from redact import *  # noqa: F403
from redact import __all__  # noqa: F401

_OLD, _NEW = "oe_redact.", "redact."


class _Alias(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if not name.startswith(_OLD):
            return None
        real = importlib.util.find_spec(_NEW + name[len(_OLD) :])
        if real is None:
            return None
        spec = importlib.util.spec_from_loader(
            name, self, origin=real.origin, is_package=real.submodule_search_locations is not None
        )
        spec.has_location = real.has_location  # so `python -m` sets __file__, which `redact.ner` reads
        return spec

    def create_module(self, spec):
        return importlib.import_module(_NEW + spec.name[len(_OLD) :])

    def exec_module(self, module):
        pass

    def get_code(self, name):  # for `python -m oe_redact.X`
        real = _NEW + name[len(_OLD) :]
        return importlib.util.find_spec(real).loader.get_code(real)


if not any(isinstance(f, _Alias) for f in sys.meta_path):
    sys.meta_path.insert(0, _Alias())
