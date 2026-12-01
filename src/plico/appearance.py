"""«Aspetto»: Plico light, dark, or as the desktop has it.

``QStyleHints.setColorScheme()`` would be the short way, but the KDE platform
theme ignores it: the palette stays the desktop's. So a light or dark choice
sets a whole palette, the Breeze one of that scheme (``BreezeLight.colors``
and ``BreezeDark.colors``), which reads as native on Plasma and as plain
light or dark elsewhere. «Sistema» hands the palette back to the platform
theme: a palette with no role set resets it, and a later change of the
desktop's scheme reaches Plico again.
"""

from __future__ import annotations

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette

from . import preferences

LIGHT = "light"
DARK = "dark"
#: In the order the dialog lists them.
CHOICES = (preferences.AUTOMATIC, LIGHT, DARK)

# Role -> colour, from the Breeze colour schemes: Window, View (base), Button,
# Selection and Tooltip groups.
_BREEZE: dict[str, dict[QPalette.ColorRole, str]] = {
    LIGHT: {
        QPalette.ColorRole.Window: "#eff0f1",
        QPalette.ColorRole.WindowText: "#232629",
        QPalette.ColorRole.Base: "#ffffff",
        QPalette.ColorRole.AlternateBase: "#f7f7f7",
        QPalette.ColorRole.Text: "#232629",
        QPalette.ColorRole.Button: "#fcfcfc",
        QPalette.ColorRole.ButtonText: "#232629",
        QPalette.ColorRole.Highlight: "#3daee9",
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.ToolTipBase: "#f7f7f7",
        QPalette.ColorRole.ToolTipText: "#232629",
        QPalette.ColorRole.Link: "#2980b9",
        QPalette.ColorRole.LinkVisited: "#9b59b6",
        QPalette.ColorRole.PlaceholderText: "#707d8a",
        QPalette.ColorRole.BrightText: "#ffffff",
        QPalette.ColorRole.Light: "#ffffff",
        QPalette.ColorRole.Midlight: "#f6f7f7",
        QPalette.ColorRole.Mid: "#c4c8cc",
        QPalette.ColorRole.Dark: "#888e93",
        QPalette.ColorRole.Shadow: "#474a4c",
    },
    DARK: {
        QPalette.ColorRole.Window: "#202326",
        QPalette.ColorRole.WindowText: "#fcfcfc",
        QPalette.ColorRole.Base: "#141618",
        QPalette.ColorRole.AlternateBase: "#1d1f22",
        QPalette.ColorRole.Text: "#fcfcfc",
        QPalette.ColorRole.Button: "#292c30",
        QPalette.ColorRole.ButtonText: "#fcfcfc",
        QPalette.ColorRole.Highlight: "#3daee9",
        QPalette.ColorRole.HighlightedText: "#fcfcfc",
        QPalette.ColorRole.ToolTipBase: "#292c30",
        QPalette.ColorRole.ToolTipText: "#fcfcfc",
        QPalette.ColorRole.Link: "#1d99f3",
        QPalette.ColorRole.LinkVisited: "#9b59b6",
        QPalette.ColorRole.PlaceholderText: "#a1a9b1",
        QPalette.ColorRole.BrightText: "#ffffff",
        QPalette.ColorRole.Light: "#40454b",
        QPalette.ColorRole.Midlight: "#33373b",
        QPalette.ColorRole.Mid: "#1f2124",
        QPalette.ColorRole.Dark: "#141618",
        QPalette.ColorRole.Shadow: "#0d0e10",
    },
}

# The colour scheme files KDE ships, for the parts the palette does not reach.
_SCHEME_FILES = {LIGHT: "color-schemes/BreezeLight.colors", DARK: "color-schemes/BreezeDark.colors"}
#: Read by KColorScheme (and so by the Breeze style and KDE's icon engine):
#: the scheme an application uses instead of the desktop's.
_KDE_SCHEME = "KDE_COLOR_SCHEME_PATH"

# Text that cannot be used: the scheme's ForegroundInactive.
_INACTIVE = {LIGHT: "#707d8a", DARK: "#a1a9b1"}


def palette(choice: str) -> QPalette:
    """The whole palette of a light or dark choice."""
    result = QPalette()
    for role, color in _BREEZE[choice].items():
        result.setColor(role, QColor(color))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        result.setColor(QPalette.ColorGroup.Disabled, role, QColor(_INACTIVE[choice]))
    return result


def normalized(choice: object) -> str:
    """A stored value as one of :data:`CHOICES`; anything else is «Sistema»."""
    return choice if isinstance(choice, str) and choice in CHOICES else preferences.AUTOMATIC


def apply_appearance(choice: str) -> None:
    """Light, dark or the desktop's, at once and for every window.

    Needs the QApplication to exist; style hints and palette are its statics.
    """
    choice = normalized(choice)
    hints = QGuiApplication.styleHints()
    app = QGuiApplication.instance()
    if app is not None:
        # On Plasma the palette alone leaves the menu bar and the toolbar in
        # the desktop's colours (Breeze reads them from the colour scheme)
        # and the icons drawn for its background. Elsewhere nobody reads it.
        # «Sistema» removes the property (None), as if never set: an empty
        # path is a scheme of its own, KDE's built-in defaults.
        scheme = None
        if choice != preferences.AUTOMATIC:
            scheme = QStandardPaths.locate(
                QStandardPaths.StandardLocation.GenericDataLocation, _SCHEME_FILES[choice]
            ) or None
        app.setProperty(_KDE_SCHEME, scheme)
    if choice == preferences.AUTOMATIC:
        hints.unsetColorScheme()
        # No role set: Qt goes back to the platform theme's palette.
        QGuiApplication.setPalette(QPalette())
        return
    # For platform themes that honour it (and for code that asks); the
    # palette is what actually changes the colours on every desktop.
    hints.setColorScheme(Qt.ColorScheme.Light if choice == LIGHT else Qt.ColorScheme.Dark)
    QGuiApplication.setPalette(palette(choice))
