"""File → Proteggi con password: a password chosen by the user, or none."""

from pathlib import Path

import pikepdf
import pymupdf
import pytest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog

from plico.main_window import MainWindow
from plico.model import DocumentModel, save_as
from plico.model.save import Protection
from plico.widgets.protect import ProtectDialog

SECRET = "riservato"


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp):
    mw = MainWindow()
    yield mw
    mw.shutdown_worker()
    mw.deleteLater()
    qapp.processEvents()


def _plain(path: str) -> None:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), SECRET)
        doc.save(path)


def test_everything_allowed_needs_no_owner_password() -> None:
    chosen = Protection.chosen("segreta")
    assert chosen.owner == "segreta"
    assert chosen.permissions & (1 << 2) and chosen.permissions & (1 << 4)


def test_a_restriction_gets_an_owner_password_of_its_own() -> None:
    chosen = Protection.chosen("segreta", allow_print=False)
    assert chosen.owner not in ("", "segreta")
    assert not chosen.permissions & (1 << 2) and not chosen.permissions & (1 << 11)
    assert Protection.chosen("segreta", "titolare", allow_copy=False).owner == "titolare"


def test_a_new_file_gets_the_password_and_the_restrictions(qapp, tmp_path) -> None:
    source = str(tmp_path / "aperto.pdf")
    out = str(tmp_path / "protetto.pdf")
    _plain(source)
    model = DocumentModel()
    model.open(source)
    save_as(model, out, Protection.chosen("segreta", "titolare", allow_copy=False))
    with pymupdf.open(out) as doc:
        assert doc.needs_pass and doc.authenticate("segreta")
        assert SECRET in doc[0].get_text()
    with pikepdf.open(out, password="segreta") as pdf:
        assert not pdf.allow.extract and pdf.allow.print_highres and pdf.allow.modify_other
    with pikepdf.open(out, password="titolare") as pdf:
        assert pdf.owner_password_matched


def test_no_password_takes_the_protection_off(qapp, tmp_path) -> None:
    path = str(tmp_path / "protetto.pdf")
    _plain(path)
    model = DocumentModel()
    model.open(path)
    save_as(model, path, Protection.chosen("segreta"))
    model = DocumentModel()
    model.open(path, "segreta")
    save_as(model, path)  # the automatic protection keeps it
    with pymupdf.open(path) as doc:
        assert doc.needs_pass
    save_as(model, path, None)
    with pymupdf.open(path) as doc:
        assert not doc.needs_pass and SECRET in doc[0].get_text()


def test_the_dialog_wants_the_password_twice(qapp) -> None:
    dialog = ProtectDialog(protected=False)
    dialog._password.setText("segreta")
    dialog._repeat.setText("segreto")
    dialog._accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert dialog._error.isVisibleTo(dialog)
    dialog._repeat.setText("segreta")
    dialog._accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.protection() == Protection("segreta", "segreta", dialog.protection().permissions)
    assert not ProtectDialog(protected=False)._none.isVisibleTo(dialog)


def test_the_window_protects_the_file_and_keeps_it_protected(
    window, qapp, tmp_path, monkeypatch
) -> None:
    path = str(tmp_path / "documento.pdf")
    _plain(path)
    assert window.open_path(path)

    def fill(dialog):
        dialog._password.setText("segreta")
        dialog._repeat.setText("segreta")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ProtectDialog, "exec", fill)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (path, ""))
    monkeypatch.setattr(
        window, "_ask_password", lambda *a, **k: pytest.fail("the password was asked again")
    )
    window._protect_file()
    assert window._doc_model.sources == [path]
    assert window._doc_model.passwords[path] == "segreta"
    assert "password" in window._status.text()
    # The next plain save keeps it.
    assert window._save_to(path)
    with pymupdf.open(path) as doc:
        assert doc.needs_pass


def test_no_password_lasts_past_the_next_save(window, qapp, tmp_path, monkeypatch) -> None:
    # The re-opening after "Nessuna password" remembered the old password,
    # and the next Ctrl+S encrypted the file with it again (reported by a
    # review).
    path = str(tmp_path / "documento.pdf")
    _plain(path)
    assert window.open_path(path)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (path, ""))

    def protect(dialog):
        dialog._password.setText("segreta")
        dialog._repeat.setText("segreta")
        return QDialog.DialogCode.Accepted

    def remove(dialog):
        dialog._none.setChecked(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ProtectDialog, "exec", protect)
    window._protect_file()
    monkeypatch.setattr(ProtectDialog, "exec", remove)
    window._protect_file()
    with pymupdf.open(path) as doc:
        assert not doc.needs_pass
    assert path not in window._doc_model.passwords
    assert window._save_to(path)
    with pymupdf.open(path) as doc:
        assert not doc.needs_pass and SECRET in doc[0].get_text()


def test_the_owner_password_chosen_survives_the_next_save(qapp, tmp_path) -> None:
    # The automatic protection made the user password the owner password
    # too: whoever could open the file could lift its restrictions, and the
    # owner password chosen stopped working (reported by a review).
    path = str(tmp_path / "protetto.pdf")
    _plain(path)
    model = DocumentModel()
    model.open(path)
    save_as(model, path, Protection.chosen("utente", "titolare", allow_print=False))
    model.open(path, "utente")
    save_as(model, path)
    with pikepdf.open(path, password="titolare") as pdf:
        assert pdf.owner_password_matched
    with pikepdf.open(path, password="utente") as pdf:
        assert not pdf.owner_password_matched and not pdf.allow.print_lowres


def test_an_unknown_owner_password_does_not_become_the_user_s(qapp, tmp_path) -> None:
    from plico.model.save import unknown_owner_sources

    path = str(tmp_path / "protetto.pdf")
    _plain(path)
    model = DocumentModel()
    model.open(path)
    save_as(model, path, Protection.chosen("utente", "titolare", allow_print=False))
    fresh = DocumentModel()  # another session: the owner password is not known
    fresh.open(path, "utente")
    assert unknown_owner_sources(fresh, path) == [path]
    save_as(fresh, path)
    with pikepdf.open(path, password="utente") as pdf:
        assert not pdf.owner_password_matched and not pdf.allow.print_lowres
    # A file that restricts nothing needs no owner password of its own.
    save_as(model, path, Protection.chosen("utente"))
    fresh = DocumentModel()
    fresh.open(path, "utente")
    assert unknown_owner_sources(fresh, path) == []


def _user_and_owner(path: str) -> None:
    _plain(path + ".plain")
    with pikepdf.open(path + ".plain") as pdf:
        pdf.save(path, encryption=pikepdf.Encryption(
            user="utente", owner="titolare", R=6,
            allow=pikepdf.Permissions(print_lowres=False, print_highres=False),
        ))


def test_a_file_opened_as_owner_keeps_both_passwords(qapp, tmp_path) -> None:
    # Opened with the owner password, a save made it the user password of a
    # file whose owner password nobody knew, and the old user password no
    # longer opened it.
    from plico.model.save import unknown_user_sources

    path = str(tmp_path / "protetto.pdf")
    _user_and_owner(path)
    model = DocumentModel()
    model.open(path, "titolare")
    assert unknown_user_sources(model, path) == [path]
    model.user_passwords[path] = "utente"
    assert unknown_user_sources(model, path) == []
    save_as(model, path)
    with pikepdf.open(path, password="titolare") as pdf:
        assert pdf.owner_password_matched
    with pikepdf.open(path, password="utente") as pdf:
        assert not pdf.owner_password_matched and not pdf.allow.print_lowres
    # Without the user password, the owner password opens it, still as owner.
    model.user_passwords[path] = ""
    save_as(model, path)
    with pikepdf.open(path, password="titolare") as pdf:
        assert pdf.owner_password_matched and not pdf.allow.print_lowres


def test_the_window_asks_the_opening_password_once(window, qapp, tmp_path, monkeypatch) -> None:
    from PySide6.QtWidgets import QInputDialog

    path = str(tmp_path / "protetto.pdf")
    _user_and_owner(path)
    monkeypatch.setattr(window, "_ask_password", lambda *a, **k: "titolare")
    answers = iter([("sbagliata", True), ("utente", True)])
    asked = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: asked.append(a) or next(answers))
    assert window.open_path(path)
    assert window._save_to(path)
    assert window._save_to(path)
    assert len(asked) == 2  # the wrong one and the right one, then never again
    with pikepdf.open(path, password="utente") as pdf:
        assert not pdf.owner_password_matched


def test_cancelling_the_opening_password_saves_nothing(window, qapp, tmp_path, monkeypatch) -> None:
    from PySide6.QtWidgets import QInputDialog

    path = str(tmp_path / "protetto.pdf")
    _user_and_owner(path)
    before = Path(path).read_bytes()
    monkeypatch.setattr(window, "_ask_password", lambda *a, **k: "titolare")
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("", False))
    assert window.open_path(path)
    assert not window._save_to(path)
    assert Path(path).read_bytes() == before
