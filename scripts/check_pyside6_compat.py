"""Check that the installed PySide6 version is supported by this Python runtime."""

from importlib.metadata import PackageNotFoundError, version
import sys

from packaging.version import InvalidVersion, Version


def is_pyside6_compatible(python_version: tuple[int, int], pyside6_version: str) -> bool:
    """Return whether a PySide6 release is allowed for the given Python version."""
    try:
        resolved = Version(pyside6_version)
    except InvalidVersion:
        return False

    if not Version("6.6") <= resolved < Version("7.0"):
        return False

    # PySide6 6.12.0 has a confirmed reference-counting crash on CPython 3.10/3.11.
    # Keep these runtimes on the tested 6.11 line until packaged export is revalidated.
    return python_version >= (3, 12) or resolved < Version("6.12")


def main() -> None:
    try:
        installed = version("PySide6")
    except PackageNotFoundError as exc:
        raise SystemExit("PySide6 is missing from this environment") from exc

    current_python = (sys.version_info.major, sys.version_info.minor)
    if not is_pyside6_compatible(current_python, installed):
        python_label = ".".join(map(str, current_python))
        raise SystemExit(
            f"Unsupported PySide6 {installed} on Python {python_label}. "
            "Python <3.12 requires PySide6>=6.6,<6.12; "
            "Python >=3.12 requires PySide6>=6.6,<7.0."
        )

    print(
        "PySide6 compatibility check passed: "
        f"Python {current_python[0]}.{current_python[1]}, PySide6 {installed}"
    )


if __name__ == "__main__":
    main()
