from modules.gui.graph_editor_widget import GraphEditorWidget
from modules.gui.pitch_curve_style import PITCH_CURVE_RGB
from modules.gui.timeline_widget import TimelineWidget


def test_desktop_pitch_curve_surfaces_share_system_blue(qtbot):
    graph = GraphEditorWidget()
    qtbot.addWidget(graph)

    expected = PITCH_CURVE_RGB
    assert (
        graph.colors["Pitch"].red(),
        graph.colors["Pitch"].green(),
        graph.colors["Pitch"].blue(),
    ) == expected
    assert (
        TimelineWidget._PARAM_COLORS["Pitch"].red(),
        TimelineWidget._PARAM_COLORS["Pitch"].green(),
        TimelineWidget._PARAM_COLORS["Pitch"].blue(),
    ) == expected
