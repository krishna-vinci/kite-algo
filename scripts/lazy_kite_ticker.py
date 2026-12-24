"""Build step for the API image only. Leave unfamiliar SDK releases untouched."""

import hashlib
import importlib.metadata
import py_compile
import warnings
from pathlib import Path


INITIALIZER_SHA256 = "a0e4c1273f432b3c2e5603fff2bb415b7353fdabb6c6367f5b39f5cb8d5f475a"
LAZY_IMPORT = '''
def __getattr__(name):
    if name == "KiteTicker":
        from kiteconnect.ticker import KiteTicker
        globals()[name] = KiteTicker
        return KiteTicker
    raise AttributeError(name)
'''


def defer_ticker(path: Path, version: str) -> None:
    source = path.read_bytes()
    if version != "5.2.2" or hashlib.sha256(source).hexdigest() != INITIALIZER_SHA256:
        warnings.warn("Unrecognized kiteconnect initializer. Keeping upstream imports.")
        return
    path.write_bytes(source.replace(b"from kiteconnect.ticker import KiteTicker", LAZY_IMPORT.encode()))
    py_compile.compile(str(path), doraise=True)


if __name__ == "__main__":
    sdk = importlib.metadata.distribution("kiteconnect")
    defer_ticker(Path(sdk.locate_file("kiteconnect/__init__.py")), sdk.version)
