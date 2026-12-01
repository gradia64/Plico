"""Entry point — creates QApplication and MainWindow."""

import os
import sys
from collections.abc import MutableMapping

from PySide6.QtCore import QCoreApplication, QLocale, QTranslator, QUrl
from PySide6.QtWidgets import QApplication

from . import preferences
from .appearance import apply_appearance
from .i18n import LANGUAGES, chosen_locale, install_qt_translator, install_translators
from .main_window import MainWindow, application_icon
from .model import is_image

#: The application id: the name of the .desktop file, of the Flatpak and of the
#: AppStream component. Told to Qt so that Wayland matches the window to its
#: launcher -- without it the compositor sees «plico», finds no plico.desktop,
#: and the dock shows a generic icon for the running window.
APP_ID = "io.github.gradia64.plico"


def local_path(argument: str) -> str:
    """A command-line argument as a path PyMuPDF can open.

    The desktop entry asks for paths (``%F``), but a launcher may still hand
    over ``file:///home/…/a%20b.pdf`` -- GIO does for ``%U``, and so do
    scripts and other entries -- and ``pymupdf.open`` takes that for a file
    name that does not exist. A URL that is not a local file stays as it is,
    so the error names what the user gave.
    """
    if argument.startswith("file:"):
        url = QUrl(argument)
        if url.isLocalFile():
            return url.toLocalFile()
    return argument


def open_arguments(window: MainWindow, paths: list[str]) -> None:
    """Open the first file and append the others, as "Unisci" would.

    A first argument that is a photo or a scan starts a document from it,
    exactly like *File → Crea da immagini*: opened as it was, MuPDF would
    read it as an image document and the first save would fail on it.
    The others can be images too, which "Unisci" already converts.
    """
    if not paths:
        return
    first = paths[0]
    opened = window.create_from_images([first]) if is_image(first) else window.open_path(first)
    if opened:
        for extra in paths[1:]:
            window.merge_path(extra)


def language_environment(language: str, environment: MutableMapping[str, str]) -> None:
    """Tell the desktop's own translations about a language chosen by hand.

    On Plasma the standard buttons -- «Chiudi», «Annulla», «Salva» -- are drawn
    by the KDE platform theme with KDE's catalogs, and those follow LANGUAGE,
    not Qt's translators: a German Plico on an Italian system had German
    menus and Italian buttons (measured in the Flatpak). The variable must be
    set before the QApplication exists, because the theme is loaded with it.
    "Automatic" leaves the environment alone.
    """
    if language in LANGUAGES:
        environment["LANGUAGE"] = language


def apply_language(app: QCoreApplication, language: str) -> list[QTranslator]:
    """Load the catalogs for *language* ("auto": the system's); return Plico's.

    The language chosen in «Impostazioni» wins over the system's, and is also
    the default locale, so dates and numbers follow the same choice. A system
    language Plico has no catalog for gets English (see :mod:`plico.i18n`).
    """
    locale = chosen_locale(language)
    if locale is not None:
        QLocale.setDefault(locale)
    install_qt_translator(app, locale)
    return install_translators(app, locale)


def main() -> int:
    # Set on the class: these are application-wide statics and they must be
    # in place before QSettings or any window is created.
    QApplication.setOrganizationName("Plico")
    QApplication.setApplicationName("plico")
    QApplication.setApplicationDisplayName("Plico")
    QApplication.setDesktopFileName(APP_ID)

    stored = preferences.store()
    language = preferences.language(stored)
    # Before the QApplication: the platform theme reads it while it starts.
    language_environment(language, os.environ)
    app = QApplication.instance() or QApplication(sys.argv)
    # Before the first window: the strings are read while it is built.
    apply_language(app, language)
    # Before the first window, so it never shows in the other colours.
    apply_appearance(preferences.appearance(stored))
    # The window's own icon, where the desktop does not find the .desktop
    # file: an AppImage nobody integrated, for one.
    QApplication.setWindowIcon(application_icon())
    window = MainWindow()
    window.show()

    # Desktop integration: the .desktop file declares ``Exec=plico %F``, so
    # the document the user double-clicked arrives as an argument. Qt strips
    # its own options from ``QApplication.arguments()``, leaving the file
    # names; several of them mean "open the first, append the rest", which is
    # exactly what "Unisci" does.
    open_arguments(window, [local_path(argument) for argument in app.arguments()[1:]])

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
