"""Document model: a list of virtual pages over one or more immutable PDFs.

The model never writes to a PDF. It holds a list of *virtual pages*, each of
which points at a page of a source document, and the only state it adds is
what the user changed about that page: the rotation offset and the regions to
redact. Every other feature (undo/redo, rendering, saving, splitting) is
derived from that list.

An encrypted source is unlocked *before* anything reads a page from it, and
the password is kept for the session: the same file is opened again by the
worker (to render) and by the save (to copy the pages), and neither has a
chance to ask the user. See :func:`open_for_reading`.
"""

import os
from collections.abc import Sequence
from dataclasses import dataclass, field

import pymupdf
from PySide6.QtCore import QCoreApplication, QObject, Signal

from .annotate import Annotation, FileAnnotation, FileAnnotationEdit, read_file_annotations
from .forms import Field, read_fields
from .ocr import DEFAULT_DPI, OcrWord, recognise
from .redact import (
    Matrix,
    RedactionRect,
    derotation_matrix,
    rotation_matrix,
    unrotated_size,
)
from .textedit import FontChoice, TextEdit, TextSpan, check_edit, span_at


class PasswordRequired(Exception):
    """A PDF is encrypted and the password given was missing or wrong.

    ``wrong`` tells the two cases apart: both send the user to the same
    prompt, but only the second one has something to apologise for.
    """

    def __init__(self, path: str, wrong: bool = False) -> None:
        super().__init__(path)
        self.path = path
        self.wrong = wrong


def open_for_reading(path: str, password: str | None = None) -> pymupdf.Document:
    """Open *path* read-only, unlocking it BEFORE anything reads a page.

    The order is the whole point, and it is not a stylistic one. On a locked
    document the first page access raises ("document closed or encrypted"),
    and the failed access leaves the handle unable to decrypt its content
    streams afterwards: measured, a later ``authenticate("segreta")`` reports
    success and ``get_text()`` comes back empty, with MuPDF printing "aes
    padding out of range". A handle that cannot be unlocked here is closed and
    never handed out, so nobody can inherit that state.

    ``needs_pass`` is the question "is this file encrypted?", not "is it still
    locked?" -- it stays true after a successful authenticate. A file whose
    *user* password is empty opens without a prompt, which is the common case
    for a document that only carries an owner password.
    """
    doc = pymupdf.open(path)
    if doc.needs_pass and (password is None or doc.authenticate(password) == 0):
        doc.close()
        raise PasswordRequired(path, wrong=password is not None)
    return doc


@dataclass
class PageItem:
    """A virtual page entry — does NOT modify the source PDF.

    ``source_id`` indexes :attr:`DocumentModel.sources`, which makes merging
    a second PDF just a matter of appending pages that point somewhere else:
    no page is ever copied, rewritten or materialised.

    The oriented size lives here, on the item, and not in a list parallel to
    :attr:`DocumentModel.pages`: a parallel list has to be kept in sync by
    every structural command, and the one that forgets desynchronises the
    layout from the document. A page that carries its own size cannot drift.
    """

    source_index: int     # position in its own source document
    base_rotation: int    # /Rotate as stored in the original (0/90/180/270)
    rotation: int = 0     # user-supplied rotation offset
    source_id: int = 0    # index into DocumentModel.sources
    # Oriented size in points, with the base /Rotate ALREADY applied: it comes
    # from ``page.rect``, which MuPDF has rotated for us. Only the user offset
    # still has to be composed on top of these numbers.
    width_pt: float = 0.0
    height_pt: float = 0.0
    # Regions to blank out, in PAGE space (unrotated PDF points) -- not in
    # screen coordinates. A redaction marks a region of the *document*: kept
    # on screen it would rotate away from the words it was drawn over, and
    # the next save would blacken the wrong paragraph.
    redactions: list[RedactionRect] = field(default_factory=list)
    # The form fields the SOURCE page offers, read once when the document is
    # opened. A field is an annotation, not content: it belongs to the source,
    # so it is described here instead of being re-read on every repaint.
    form_fields: list[Field] = field(default_factory=list)
    # What the user typed into those fields, by field name. Only the fields
    # that were actually touched appear: an absent name means "leave whatever
    # the file already had", which is NOT the same as an empty value -- clearing
    # a field on purpose is a change, and it has to survive the save.
    form_values: dict[str, str] = field(default_factory=dict)
    # Text replacements, at most one per span of the SOURCE page. The spans
    # are captured from the source when the user picks them, so they stay
    # valid whatever else happens to the virtual page.
    text_edits: list[TextEdit] = field(default_factory=list)
    # Words read on a scanned page by OCR, in PAGE space like everything else
    # here. They are a reading of the picture, not content of the source: an
    # empty list means "nothing was read", which is also what a page that was
    # never OCR'd carries.
    ocr_words: list[OcrWord] = field(default_factory=list)
    # Annotations made in Plico (highlights, notes, ink), in PAGE space.
    annotations: list[Annotation] = field(default_factory=list)
    # The annotations already in the file, read once when it was opened: they
    # are part of the source page's picture, so they are only described here.
    file_annotations: list[FileAnnotation] = field(default_factory=list)
    # What the user did to those, by FileAnnotation.index: taken off, new
    # words, a colour, a move. An absent index: as in the file.
    file_annotation_changes: dict[int, FileAnnotationEdit] = field(default_factory=dict)
    # The part of the page that stays visible (Pagine → Ritaglia margini), in
    # PAGE space like the marks; None shows the whole page. It hides, it
    # does not delete: on save it becomes the /CropBox and the rest of the
    # page stays in the file. Page space itself does not move, so marks,
    # annotations and edits keep their coordinates when the crop changes.
    crop: RedactionRect | None = None

    def file_edit(self, annotation: FileAnnotation) -> FileAnnotationEdit:
        """What the user did to *annotation* so far (nothing, by default)."""
        return self.file_annotation_changes.get(annotation.index, FileAnnotationEdit())

    def file_annotations_shown(self) -> list[FileAnnotation]:
        """The file's annotations still on the page, in the file's order."""
        return [a for a in self.file_annotations if not self.file_edit(a).removed]

    @property
    def hidden_annotations(self) -> tuple[FileAnnotation, ...]:
        """The file's annotations taken off."""
        return tuple(a for a in self.file_annotations if self.file_edit(a).removed)

    @property
    def drawn_edits(self) -> tuple[tuple[FileAnnotation, FileAnnotationEdit], ...]:
        """The changes to the file's annotations that change the picture.

        The renderer applies them to a copy of the page, and they are in the
        render keys. A note's new words are not among them: they are in its
        popup, not on the page.
        """
        found = []
        for annotation in self.file_annotations:
            edit = self.file_edit(annotation)
            if (
                edit.removed
                or edit.color is not None
                or edit.box is not None
                or (edit.text is not None and annotation.subtype == "FreeText")
            ):
                found.append((annotation, edit))
        return tuple(found)

    def file_box(self, annotation: FileAnnotation) -> RedactionRect:
        """Where *annotation* is drawn now, in page space."""
        return self.file_edit(annotation).box or annotation.rect

    def note_text(self, annotation: FileAnnotation) -> str:
        """What a note or a FreeText of the file says now."""
        text = self.file_edit(annotation).text
        return annotation.text if text is None else text

    def edit_for(self, span: TextSpan) -> TextEdit | None:
        """The planned replacement of *span*, if there is one."""
        return next((edit for edit in self.text_edits if edit.span == span), None)

    def text_of(self, span: TextSpan) -> str:
        """What *span* reads now: the replacement, or the source's own text."""
        edit = self.edit_for(span)
        return span.text if edit is None else edit.new_text

    @property
    def total_rotation(self) -> int:
        """Composite rotation that gets written to the output PDF."""
        return (self.base_rotation + self.rotation) % 360

    @property
    def unrotated_size(self) -> tuple[float, float]:
        """Page size with the base /Rotate undone.

        ``width_pt``/``height_pt`` are already oriented by the page's own
        /Rotate, so for the odd quarter-turns the two are the other way
        round. This is the size a redaction rectangle lives in.
        """
        return unrotated_size(self.width_pt, self.height_pt, self.base_rotation)

    @property
    def visible_box(self) -> RedactionRect:
        """The part of the page on screen, in page space: the crop, or all of it."""
        if self.crop is not None:
            return self.crop
        width, height = self.unrotated_size
        return RedactionRect(0.0, 0.0, width, height)

    @property
    def oriented_size(self) -> tuple[float, float]:
        """The size on screen: the visible box, turned by the total rotation."""
        box = self.visible_box
        width, height = box.x1 - box.x0, box.y1 - box.y0
        if self.total_rotation % 180:
            return height, width
        return width, height

    def view_matrix(self) -> Matrix:
        """Map page space to what is on screen, user rotation included.

        With a crop, the visible box is moved to the origin first and then
        turned as a page of its own size: the screen shows only that box.
        """
        box = self.visible_box
        a, b, c, d, e, f = rotation_matrix(
            box.x1 - box.x0, box.y1 - box.y0, self.total_rotation
        )
        return (a, b, c, d, e - a * box.x0 - c * box.y0, f - b * box.x0 - d * box.y0)

    def page_matrix(self) -> Matrix:
        """The inverse of :meth:`view_matrix`: from the screen to the page."""
        box = self.visible_box
        a, b, c, d, e, f = derotation_matrix(
            box.x1 - box.x0, box.y1 - box.y0, self.total_rotation
        )
        return (a, b, c, d, e + box.x0, f + box.y0)


def _not_already_marked(
    item: PageItem, rects: list[RedactionRect]
) -> list[RedactionRect]:
    """Drop the occurrences that a redaction on this page already covers.

    Searching twice for the same word must not stack two rectangles on the
    same spot: the user would then have to undo the page one command at a
    time, and the second mark would hide the first.
    """

    def marked(rect: RedactionRect) -> bool:
        return any(
            mark.x0 <= rect.x0
            and mark.y0 <= rect.y0
            and rect.x1 <= mark.x1
            and rect.y1 <= mark.y1
            for mark in item.redactions
        )

    return [rect for rect in rects if not marked(rect)]


def _ocr_hits(
    words: list[OcrWord], text: str, width: float, height: float
) -> list[RedactionRect]:
    """Where *text* occurs among recognised words, one rectangle per word.

    Matched the way ``search_for`` matches the content stream: ignoring case,
    and inside a word as well (``SEGRETO`` is found in ``SEGRETO,``). A phrase
    spans consecutive words: the first must end with its first token, the
    last start with its last one, and those in between be equal. Each word is
    redacted whole -- the layer is written a word at a time, so a box narrower
    than the word would leave the rest of it extractable.
    """
    tokens = text.casefold().split()
    if not tokens:
        return []
    read = [word.text.casefold() for word in words]
    hits: list[RedactionRect] = []
    for start in range(len(read) - len(tokens) + 1):
        window = read[start : start + len(tokens)]
        if len(tokens) == 1:
            matched = tokens[0] in window[0]
        else:
            matched = (
                window[0].endswith(tokens[0])
                and window[-1].startswith(tokens[-1])
                and window[1:-1] == tokens[1:-1]
            )
        if matched:
            hits.extend(
                RedactionRect.from_corners(*word.rect, snug=_flat(word.rect)).clamped_to(
                    width, height
                )
                for word in words[start : start + len(tokens)]
            )
    return hits


#: The most pages a document may have to be opened (or merged in).
MAX_PAGES = 20_000

#: How far apart, in points, the two top corners of a search hit may be for
#: its line to count as horizontal.
_LEVEL = 0.5


def _horizontal(direction: tuple[float, float] | None) -> bool:
    """Whether a text line running along *direction* is horizontal."""
    return direction is not None and abs(direction[1]) < 1e-3


def _flat(rect: Sequence[float]) -> bool:
    """Whether a word box with no known direction can be a horizontal word."""
    x0, y0, x1, y1 = rect
    return x1 - x0 > y1 - y0


# Bookmarks read from a file at most: the outline comes from the file, and a
# crafted one with millions of entries would hold the opening for minutes.
MAX_OUTLINE = 20_000


@dataclass(frozen=True)
class Bookmark:
    """An entry of the outline, pointing at a page by its identity.

    ``(source_id, source_index)`` and not a position: a bookmark follows its
    page when pages are moved, and points nowhere -- for as long as the page
    stays deleted -- when it is deleted. Saving drops those (see
    ``save._carry_document_data``).
    """

    level: int
    title: str
    source_id: int
    source_index: int


def read_outline(path: str, source_id: int, password: str | None = None) -> list[Bookmark]:
    """The outline of *path*, as bookmarks of the source *source_id*.

    An outline that cannot be read is an empty one: bookmarks are not a reason
    to refuse a document. Entries that point nowhere are left out.

    Walked one entry at a time and stopped at MAX_OUTLINE: ``get_toc()`` reads
    the whole outline before it can be cut, and 100 000 entries held the
    opening for seconds (reported by a review).
    """
    found: list[Bookmark] = []
    try:
        with open_for_reading(path, password) as doc:
            count = len(doc)
            pending = [(doc.outline, 1)]
            visited = 0
            while pending and visited < MAX_OUTLINE:
                node, level = pending.pop()
                if node is None:
                    continue
                visited += 1
                if 0 <= node.page < count:
                    found.append(Bookmark(level, str(node.title), source_id, node.page))
                # The children come before the next sibling: the outline order.
                pending.append((node.next, level))
                pending.append((node.down, level + 1))
    except Exception:  # noqa: BLE001 -- see above
        return []
    return found


class DocumentModel(QObject):
    """Holds the virtual page list; the real PDF is never mutated until save."""

    changed = Signal()
    page_changed = Signal(int)
    # The outline changed; the pages did not (see SetOutline).
    outline_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.pages: list[PageItem] = []
        self.sources: list[str] = []
        self.path: str | None = None
        # The bookmarks, in outline order: read from the sources, then edited
        # by the user. What a save writes as the document's outline.
        self.outline: list[Bookmark] = []
        # path -> password, only for the files that needed one. Session
        # scoped, and deliberately NOT cleared when another document is
        # opened: re-opening the same protected file must not ask again.
        self.passwords: dict[str, str] = {}
        # path -> owner password, for the encrypted files whose owner password
        # the user gave: typed when saving over one ("" when they did not
        # know it), or chosen in "Proteggi con password". Same lifetime as
        # ``passwords``.
        self.owner_passwords: dict[str, str] = {}
        # path -> user password, for the files opened with their OWNER
        # password: the one that opens them, which the user typed when saving
        # over one ("" when they did not know it). Same lifetime.
        self.user_passwords: dict[str, str] = {}

    @property
    def page_sizes(self) -> list[tuple[float, float]]:
        """Oriented page sizes, derived from :attr:`pages`.

        Read-only on purpose. This used to be a list filled alongside
        ``pages``, and every command that mutated one without the other
        (``DeletePage``, ``MovePage``) silently desynchronised the layout:
        pages moved, sizes stayed. Deriving it makes the alignment an
        invariant of the data structure instead of a discipline every future
        command has to remember.
        """
        return [(item.width_pt, item.height_pt) for item in self.pages]

    def _items_for(
        self, source_id: int, path: str, password: str | None = None
    ) -> list[PageItem]:
        """Read *path* read-only and describe it as virtual pages."""
        items: list[PageItem] = []
        with open_for_reading(path, password) as doc:
            # Every page gets a widget of its own in the view, so the count is
            # the memory: a 2.6 MB file declaring 300 000 pages froze the
            # window for over a minute and ended in std::bad_alloc, taking the
            # unsaved work of the session with it (reported by a pentest).
            # Refused before any page is read.
            if doc.page_count > MAX_PAGES:
                raise ValueError(
                    QCoreApplication.translate(
                        "DocumentModel", "Il documento ha {0} pagine: Plico ne apre al massimo {1}."
                    ).format(doc.page_count, MAX_PAGES)
                )
            # A document with no form at all does not earn a per-page widget
            # scan, and this is a document-level property.
            has_form = bool(doc.is_form_pdf)
            for i in range(doc.page_count):
                # The page must stay alive in a local: a widget keeps a weak
                # reference to the page it came from, so ``read_fields(doc[i])``
                # would hand back fields that can never be written.
                page = doc[i]
                items.append(
                    PageItem(
                        source_index=i,
                        base_rotation=page.rotation,
                        source_id=source_id,
                        # page.rect already includes the base /Rotate, so these
                        # are the oriented dimensions the view must lay out with.
                        width_pt=page.rect.width,
                        height_pt=page.rect.height,
                        form_fields=read_fields(page) if has_form else [],
                        file_annotations=read_file_annotations(page),
                    )
                )
        return items

    def read_source(
        self, source_id: int, path: str, password: str | None = None
    ) -> list[PageItem]:
        """Describe *path* as virtual pages, without touching the model.

        The caller gets the pages first and decides afterwards: a merge can
        find out that the file brings no page *before* it becomes an undo
        step, and a file that refuses to open leaves the document untouched.

        Remembers *password* on success. The same file is opened again by the
        worker (to render it) and by the save (to copy the pages), and neither
        of them has anybody to ask. Only for a file that asks for one: a
        password remembered for a file saved since without a password made
        the next save encrypt it again (reported by a review).
        """
        items = self._items_for(source_id, path, password)
        with pymupdf.open(path) as doc:
            locked = bool(doc.needs_pass)
            encrypted = locked or bool(doc.metadata.get("encryption"))
        if locked and password is not None:
            self.passwords[path] = password
        elif not locked:
            self.passwords.pop(path, None)
            if not encrypted:
                self.owner_passwords.pop(path, None)
            self.user_passwords.pop(path, None)
        return items

    def open(self, path: str, password: str | None = None) -> None:
        """Open *path* read-only, replacing the virtual page list entirely.

        Raises :class:`PasswordRequired` when the file is encrypted and the
        password is missing or wrong. Nothing is written before that point, so
        a document that refuses to open leaves the model exactly as it was.
        """
        self.set_pages(self.read_source(0, path, password), path)

    def set_pages(self, items: list[PageItem], path: str) -> None:
        """Install *items* as the whole document, without opening anything.

        The counterpart of :meth:`read_source`, for a caller that has to look
        at the pages before committing to them: the window reads the new file
        first and resets its views only afterwards, so a password that never
        arrives cannot leave it showing an empty page 1.
        """
        self.pages = list(items)
        self.sources = [path]
        self.path = path
        self.outline = read_outline(path, 0, self.passwords.get(path))
        self.changed.emit()
        self.outline_changed.emit()

    def append_document(self, path: str, password: str | None = None) -> int:
        """Merge: append every page of *path* after the current ones.

        Returns the number of pages added. The new source is registered only
        after it has been read successfully, so a corrupt file leaves the
        model exactly as it was.
        """
        items = self.read_source(len(self.sources), path, password)
        if not items:
            return 0
        self.ensure_room(len(items))
        self.sources.append(path)
        self.pages.extend(items)
        self.outline.extend(read_outline(path, len(self.sources) - 1, self.passwords.get(path)))
        self.changed.emit()
        self.outline_changed.emit()
        return len(items)

    def ensure_room(self, extra: int) -> None:
        """Raise ValueError if *extra* more pages would pass :data:`MAX_PAGES`.

        The view pays for the pages it shows, not for the files they came
        from: the bound of _items_for holds for a merged document too.
        """
        total = len(self.pages) + extra
        if total > MAX_PAGES:
            raise ValueError(
                QCoreApplication.translate(
                    "DocumentModel",
                    "Con l'unione il documento avrebbe {0} pagine: Plico ne apre al massimo {1}.",
                ).format(total, MAX_PAGES)
            )

    def source_for(self, item: PageItem) -> str:
        """Path of the document that *item* points into."""
        return self.sources[item.source_id]

    def sources_at(self, path: str) -> list[str]:
        """The sources that *path* is the same file as, compared by inode.

        Writing to one of them invalidates every page that points into it:
        the file is replaced by the materialised document, so its page
        numbers and its /Rotate values are no longer those the items were
        read with. Comparing by inode and not by string catches another
        spelling of the same path and hard links alike.
        """
        if not os.path.exists(path):
            return []
        # Only the sources some page points into: an undone merge leaves its
        # source registered (ids are never reused), and writing over a file
        # no page reads invalidates nothing.
        used = {item.source_id for item in self.pages}
        found: list[str] = []
        for source in (self.sources[source_id] for source_id in sorted(used)):
            try:
                if os.path.exists(source) and os.path.samefile(path, source):
                    found.append(source)
            except OSError:
                continue
        return found

    def find_text(self, text: str) -> dict[int, list[RedactionRect]]:
        """Every occurrence of *text*, as redaction rectangles by page index.

        ``Page.search_for`` answers in the page's UNROTATED space, which is
        exactly the space a redaction is stored in, so the rectangles are used
        as they come -- the same reason the drawing tool hands them over
        untouched. The sources are opened read-only, one handle each, and
        closed again: searching is a read, and the model owns nothing.
        """
        if not text:
            return {}
        handles: dict[int, pymupdf.Document] = {}
        found: dict[int, list[RedactionRect]] = {}
        try:
            for index, item in enumerate(self.pages):
                doc = handles.get(item.source_id)
                if doc is None:
                    source = self.sources[item.source_id]
                    doc = open_for_reading(source, self.passwords.get(source))
                    handles[item.source_id] = doc
                # Bound to a local on purpose: a widget-like object read from a
                # temporary page would be collected with it.
                page = doc[item.source_index]
                width, height = item.unrotated_size
                # Snug: a hit is the box of words on one line, and its text
                # must go without taking letters off the lines around it --
                # but only when that line is horizontal. The band of a snug
                # box crosses a vertical or slanted word in a few letters, and
                # the rest stayed in the file (reported by a pentest): the
                # quad tells the direction, and a tilted hit is a zone.
                rects = [
                    RedactionRect.from_corners(
                        quad.rect.x0, quad.rect.y0, quad.rect.x1, quad.rect.y1,
                        snug=abs(quad.ul.y - quad.ur.y) <= _LEVEL,
                    ).clamped_to(width, height)
                    for quad in page.search_for(text, quads=True)
                ]
                # The OCR layer is not in the source yet -- it is written at
                # save time -- so its words are searched where they live.
                rects.extend(_ocr_hits(item.ocr_words, text, width, height))
                if fresh := _not_already_marked(item, rects):
                    found[index] = fresh
        finally:
            for doc in handles.values():
                doc.close()
        return found

    def words_on(self, index: int) -> list[RedactionRect]:
        """Every word of a page, in page space, the OCR layer included.

        The words come from the SOURCE, because that is what a redaction
        deletes: a correction the user has typed is not in the file yet. The
        words read by the OCR are added because that layer is written before
        the redactions at save time, so it too is text a mark takes away.
        """
        item = self.pages[index]
        width, height = item.unrotated_size
        source = self.sources[item.source_id]
        with open_for_reading(source, self.passwords.get(source)) as doc:
            # Bound to a local on purpose: reading from a temporary page would
            # let the page be collected with the words still pointing at it.
            page = doc[item.source_index]
            # One text page for both reads, so the block and line numbers of
            # the words are those of the lines in the dict. A word on a line
            # that is not horizontal is a zone, for the reason given in
            # find_text; a line not found is one too -- deleting a little too
            # much is the safe side of a redaction.
            textpage = page.get_textpage()
            directions = {
                (block["number"], number): line["dir"]
                for block in textpage.extractDICT()["blocks"]
                if block.get("type") == 0
                for number, line in enumerate(block["lines"])
            }
            boxes = [
                (tuple(word[:4]), _horizontal(directions.get((word[5], word[6]))))
                for word in textpage.extractWORDS()
            ]
        # The OCR gives no direction: a word box taller than it is wide is not
        # a word laid flat, and is a zone.
        boxes.extend((word.rect, _flat(word.rect)) for word in item.ocr_words)
        return [
            RedactionRect.from_corners(x0, y0, x1, y1, snug=snug).clamped_to(width, height)
            for (x0, y0, x1, y1), snug in boxes
        ]

    def content_box(self, index: int) -> RedactionRect | None:
        """Where the page at *index* has something on it, in page space.

        Read from the SOURCE page, like the words: what the crop will show.
        """
        from .crop import content_box

        item = self.pages[index]
        source = self.sources[item.source_id]
        with open_for_reading(source, self.passwords.get(source)) as doc:
            page = doc[item.source_index]
            return content_box(page)

    def unmarked(self, index: int, rects: list[RedactionRect]) -> list[RedactionRect]:
        """The rectangles an existing redaction on the page does not cover."""
        return _not_already_marked(self.pages[index], rects)

    def text_span_at(self, index: int, x: float, y: float) -> TextSpan | None:
        """The span of the SOURCE page under the page-space point (*x*, *y*).

        Always the source, never what the user has already typed: a span
        edited before is found again as itself, so ``PageItem.edit_for()``
        recognises it and the second edit replaces the first. Opened and
        closed on the spot, like :meth:`find_text`: the model owns no handle.
        """
        item = self.pages[index]
        source = self.sources[item.source_id]
        with open_for_reading(source, self.passwords.get(source)) as doc:
            # Bound to a local: get_text() on a temporary page is fine, but the
            # habit costs nothing and keeps one rule for every page access.
            page = doc[item.source_index]
            return span_at(page, x, y)

    def ocr_page(self, index: int, language: str, dpi: int = DEFAULT_DPI) -> list[OcrWord]:
        """Read the words of the SOURCE page of *index* with Tesseract.

        A handle of its own, like :meth:`text_span_at`: this runs in the
        thread pool while the worker may be rendering the same source, and a
        handle shared between two threads is a crash waiting to be written. An
        encrypted source opens with the password the model kept, which is also
        why this cannot live in the widget.
        """
        item = self.pages[index]
        source = self.sources[item.source_id]
        with open_for_reading(source, self.passwords.get(source)) as doc:
            # Bound to a local: the page keeps its document alive only as long
            # as the page itself is referenced.
            page = doc[item.source_index]
            return recognise(page, language, dpi)

    def page_has_text(self, index: int) -> bool:
        """Whether the source page of *index* carries any text at all.

        Tells "you clicked beside the text" from "there is no text here to
        edit": a scanned page is a picture of words, and saying so beats
        letting every click do nothing.
        """
        item = self.pages[index]
        source = self.sources[item.source_id]
        with open_for_reading(source, self.passwords.get(source)) as doc:
            return bool(doc[item.source_index].get_text().strip())

    def check_text_edit(self, index: int, span: TextSpan, new_text: str) -> FontChoice:
        """Whether *new_text* can replace *span* on page *index*, as the save would.

        Asked on the source page: the save writes into a copy of it, which
        carries the same fonts, so the answer is the one the save will get.
        Raises :class:`ValueError` with a message for the user.
        """
        item = self.pages[index]
        source = self.sources[item.source_id]
        with open_for_reading(source, self.passwords.get(source)) as doc:
            page = doc[item.source_index]
            return check_edit(page, span, new_text)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def close(self) -> None:
        self.pages.clear()
        self.sources.clear()
        self.passwords.clear()
        self.owner_passwords.clear()
        self.user_passwords.clear()
        self.outline.clear()
        self.path = None
        self.changed.emit()
        self.outline_changed.emit()
