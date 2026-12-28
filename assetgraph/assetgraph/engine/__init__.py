"""Engine adapters: what an engine must do with a catalogue asset.

`unity.py` is the reference implementation of the Unity import flow. The C# toolset
in `unity/` mirrors it — same ids, same settings, same verdict words — and
`tools/unity_contract_check.py` fails if the two drift apart. The Python side is the
one that runs in CI here; the C# side is compiled inside Unity by the user.
"""
from . import unity  # noqa: F401

__all__ = ["unity"]
