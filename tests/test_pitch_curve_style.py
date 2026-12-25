from PySide6.QtGui import QColor

from modules.gui.graph_editor_widget import GraphEditorWidget
from modules.gui.pitch_curve_style import PITCH_CURVE_RGB
from modules.gui.timeline_widget import TimelineWidget


def test_desktop_pitch_curve_surfaces_share_system_blue(qtbot):
    graph = GraphEditorWidget()
    qtbot.addWidget(graph)

    expected = QColor(*PITCH_CURVE_RGB).getRgb()[:3]
    assert expected == (10, 132, 255)
    assert graph.colors["Pitch"].getRgb()[:3] == expected
    assert TimelineWidget._PARAM_COLORS["Pitch"].getRgb()[:3] == expected
