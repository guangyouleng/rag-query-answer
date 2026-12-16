from base64 import b64decode
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel, QScrollArea, QSizePolicy, QStackedWidget, QTextBrowser

from .theme import INK, MUTED, TINT, cached_markdown_html, empty_html


def table_html(rows):
    contents = []
    for row in rows:
        cells = [f'<td valign="top">{escape(cell).replace(chr(10), "<br>")}</td>' for cell in row]
        contents.append("<tr>" + "".join(cells) + "</tr>")
    return ('<table width="100%" border="1" bordercolor="#dbe3ef" cellspacing="0" cellpadding="7">'
            + "".join(contents) + "</table>")


class PageImage(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setStyleSheet(f"QScrollArea, QLabel {{ background: {TINT}; }}")
        self.image = QLabel()
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.image.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.image.setContentsMargins(0, 10, 0, 10)
        self.setWidget(self.image)
        self.original = QPixmap()
        self.rendered_width = 0

    def set_page(self, encoded):
        pixmap = QPixmap()
        if not pixmap.loadFromData(b64decode(encoded, validate=True), "PNG"):
            raise ValueError("预览图片无法解码")
        self.original = pixmap
        self.rendered_width = 0
        self.fit_page()
        self.verticalScrollBar().setValue(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_page()

    def fit_page(self):
        if self.original.isNull():
            return
        width = min(self.original.width(), max(1, self.viewport().width() - 22))
        if width == self.rendered_width:
            return
        self.rendered_width = width
        scaled = self.original.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
        self.image.setPixmap(scaled)
        self.image.setFixedHeight(scaled.height() + 20)

    def clear(self):
        self.original = QPixmap()
        self.rendered_width = 0
        self.image.clear()
        self.image.setFixedHeight(0)


class DocumentPreview(QStackedWidget):
    def __init__(self):
        super().__init__()
        self.text = QTextBrowser()
        self.text.setObjectName("reading")
        self.text.setOpenLinks(False)
        self.text.document().setDocumentMargin(8)
        self.image = PageImage()
        self.addWidget(self.text)
        self.addWidget(self.image)

    def message(self, title, text):
        self.image.clear()
        self.text.setHtml(empty_html(title, text))
        self.setCurrentWidget(self.text)

    def show_page(self, page):
        if page.get("image"):
            self.image.set_page(page["image"])
            self.text.clear()
            self.setCurrentWidget(self.image)
            return
        self.image.clear()
        blocks = page.get("blocks", [])
        if not blocks:
            self.message("没有可预览的文本", "文件内容为空。")
            return
        parts = []
        for block in blocks:
            location = escape(block["location"])
            if "rows" in block:
                body = table_html(block["rows"])
            elif page.get("format") == "md":
                body = cached_markdown_html(block["text"])
            else:
                body = f'<p>{escape(block["text"]).replace(chr(10), "<br>")}</p>'
            parts.append(f'<p style="font-size:12px;color:{MUTED};">{location}</p>'
                         f'<div style="font-size:15px;color:{INK};">{body}</div>')
        self.text.setHtml("<br>".join(parts))
        self.text.verticalScrollBar().setValue(0)
        self.setCurrentWidget(self.text)
