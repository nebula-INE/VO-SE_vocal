"""Shared visual style for desktop pitch-curve rendering."""

# System-blue accent used by the pitch automation graph, note-local bends,
# and the UST pitch-curve preview. Keep the RGB tuple immutable so each
# painter can create its own QColor/alpha variant without mutating the palette.
PITCH_CURVE_RGB = (10, 132, 255)
