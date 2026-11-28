"""
Picture support for DIY Jeopardy: loading images, turning them into
silhouettes, and a label that scales a picture to fit whatever space it's
given.
"""

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QLabel, QSizePolicy


_cache = {}


def load_pixmap(path):
    """Returns a QPixmap, or None if the file is missing/unreadable."""

    if path in _cache:
        return _cache[path]

    pixmap = QPixmap(path) if path and os.path.isfile(path) else QPixmap()

    result = None if pixmap.isNull() else pixmap

    _cache[path] = result

    return result



def has_transparency(path):

    image = QImage(path)

    return (not image.isNull()) and image.hasAlphaChannel()



def make_silhouette(pixmap):
    """Black out every visible pixel, keeping the transparency."""

    image = pixmap.toImage().convertToFormat(
        QImage.Format.Format_ARGB32_Premultiplied
    )

    painter = QPainter(image)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(image.rect(), QColor(0, 0, 0))
    painter.end()

    return QPixmap.fromImage(image)



class PictureLabel(QLabel):
    """Shows a picture scaled to fit, keeping its aspect ratio. It never
    asks the layout for more room than it's given, so a big picture can't
    push the window wider than the screen."""

    def __init__(self):

        super().__init__()

        self._source = None

        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(1, 1)

    def show_pixmap(self, pixmap):

        self._source = pixmap

        self.setStyleSheet("")
        self.setText("")

        self._rescale()

    def show_missing(self, name):

        self._source = None

        self.setPixmap(QPixmap())
        self.setStyleSheet("color:#b91c1c; font-size:24px;")
        self.setText(f"(image not found: {name})")

    def clear_picture(self):

        self._source = None

        self.setStyleSheet("")
        self.clear()

    def resizeEvent(self, event):

        super().resizeEvent(event)

        self._rescale()

    def _rescale(self):

        if self._source is None:
            return

        size = self.size()

        if size.width() < 8 or size.height() < 8:
            return

        self.setPixmap(
            self._source.scaled(
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )



class ClueArt:
    """The pictures for one clue: what to show while the question is up
    and what to show once the answer is revealed."""

    def __init__(self, media):

        self.media = media
        self.present = bool(media["image"])
        self.has_reveal = False

        self._main = None
        self._reveal = None
        self._reveal_name = ""

        if not self.present:
            return

        base = load_pixmap(media["image"])

        if base is not None and media["silhouette"]:
            self._main = make_silhouette(base)
        else:
            self._main = base

        if media["reveal_image"]:

            self._reveal = load_pixmap(media["reveal_image"])
            self._reveal_name = media["reveal_name"]
            self.has_reveal = True

        else:

            self._reveal = base
            self._reveal_name = media["image_name"]
            self.has_reveal = bool(media["silhouette"])

    def show_on(self, label, revealed=False):

        if not self.present:
            label.clear_picture()
            return

        if revealed and self.has_reveal:
            pixmap, name = self._reveal, self._reveal_name
        else:
            pixmap, name = self._main, self.media["image_name"]

        if pixmap is None:
            label.show_missing(name)
        else:
            label.show_pixmap(pixmap)
