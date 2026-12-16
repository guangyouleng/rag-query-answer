import re
from functools import lru_cache
from html import escape
from itertools import groupby

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QTextDocument
from PySide6.QtWidgets import QComboBox, QFrame, QLabel, QVBoxLayout


INK = "#1b2940"
MUTED = "#53627a"
ACCENT = "#3156aa"
TINT = "#eef3fc"
RAIL_ICON = "#4b5e7e"
QUESTION_BUBBLE = "#eaf1ff"
ANSWER_BUBBLE = "#f5f7fb"

STYLE = """
QMainWindow, QWidget#workspace, QDialog { background: #f5f6fa; }
QWidget { color: #1b2940; font-size: 14px; }
QLabel[role="pageTitle"] { font-size: 30px; font-weight: 700; color: #18253c; }
QLabel[role="sectionTitle"] { font-size: 16px; font-weight: 700; }
QLabel[role="context"] { font-size: 12px; color: #53627a; }
QLabel[role="secondary"] { font-size: 13px; color: #53627a; }
QLabel[role="body"] { font-size: 15px; }
QFrame#rail { background: #e9eef7; border: none; border-right: 1px solid #d5ddeb; }
QLabel#brandTitle { font-size: 22px; font-weight: 700; color: #18253c; }
QLabel#brandCaption { font-size: 11px; color: #53627a; }
QLabel#railCaption { color: #4d5d76; font-size: 12px; font-weight: 600; }
QLabel#connectionState { color: #54627a; font-size: 12px; }
QLabel#connectionState[connected="true"] { color: #266347; }
QFrame#railDivider { background: #d0d9e8; border: none; }
QFrame#surface { background: #ffffff; border: 1px solid #dfe5ef; border-radius: 13px; }
QFrame#composer { background: #ffffff; border: 1px solid #d4ddeb; border-radius: 12px; }
QFrame#softSurface { background: #f3f6fc; border: 1px solid #dfe6f1; border-radius: 9px; }
QFrame#chatSidebar { background: #f0f3f9; border: 1px solid #e1e7f1; border-radius: 12px; }
QFrame#chatPane { background: #ffffff; border: 1px solid #e1e7f1; border-radius: 14px; }
QFrame#chatComposer { background: #f9fbff; border: 1px solid #dbe4f1; border-radius: 19px; }
QScrollArea#practiceScroll, QWidget#practiceCanvas { background: #ffffff; border: none; }
QLabel[role="chatEmpty"] { font-size: 27px; font-weight: 700; color: #263b5c; }
QPushButton {
    background: #ffffff; border: 1px solid #d6deeb; border-radius: 7px;
    padding: 7px 12px; min-height: 19px; font-size: 13px; font-weight: 600;
}
QPushButton:hover { background: #eef3fc; border-color: #b5c6e3; }
QPushButton:pressed { background: #e2eafd; }
QPushButton:focus { border: 1px solid #6282c2; }
QPushButton:disabled { color: #65748b; background: #edf1f7; border-color: #dfe6f1; }
QPushButton[variant="primary"] { color: #ffffff; background: #3156aa; border-color: #3156aa; }
QPushButton[variant="primary"]:hover { background: #27498f; border-color: #27498f; }
QPushButton[variant="primary"]:focus { border-color: #86a6ea; }
QPushButton[variant="primary"]:disabled { color: #576780; background: #e8edf6; border-color: #dce4f1; }
QPushButton[variant="quiet"] { border-color: transparent; background: transparent; color: #49628b; }
QPushButton[variant="quiet"]:hover { background: #eef3fc; color: #264987; }
QPushButton[variant="quiet"]:focus { border-color: #8fa9d5; }
QPushButton[variant="quiet"]:disabled { background: transparent; color: #6a788e; }
QPushButton#chatNew { background: #e7eefc; border-color: #d9e4f9; color: #3156aa; text-align: left; }
QPushButton#chatNew:hover, QPushButton#chatNew:focus { background: #dce8fc; border-color: #92addd; }
QPushButton#chatNew:disabled { background: #e9edf4; border-color: #e1e7f1; color: #61708a; }
QPushButton#chatSend { border-radius: 17px; padding: 0; min-height: 34px; min-width: 34px; }
QPushButton[variant="danger"] { color: #a23943; background: #fff8f8; border-color: #e7c8cc; }
QPushButton[variant="danger"]:hover { background: #fbe9ea; border-color: #d6979e; }
QPushButton[variant="danger"]:disabled { color: #88676e; background: #f5edf0; }
QPushButton[variant="rail"] {
    background: transparent; border: 1px solid transparent; color: #425473;
    text-align: left; padding: 8px 10px; min-height: 21px;
}
QPushButton[variant="rail"]:hover, QPushButton[variant="rail"]:focus { background: #f6f8fd; border-color: #c8d6ed; }
QPushButton[variant="rail"]:checked { color: #24478d; background: #dce8fc; border-color: #cbdaf4; }
QPushButton[variant="railAction"] {
    background: #f7f9fd; border: 1px solid #ced9ea; color: #3b5177; text-align: center;
}
QPushButton[variant="railAction"]:hover { background: #ffffff; border-color: #b4c6e5; }
QComboBox {
    background: #ffffff; border: 1px solid #cdd8e9; border-radius: 7px;
    padding: 8px 25px 8px 9px; min-height: 18px; color: #263858;
}
QComboBox:hover, QComboBox:focus { border-color: #8aa5d4; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView { background: #ffffff; color: #1b2940; selection-background-color: #e4edfd; selection-color: #214586; }
QLineEdit {
    border: 1px solid #d2dceb; background: #ffffff; border-radius: 7px; min-height: 19px; padding: 7px 9px;
}
QLineEdit:focus { border-color: #7192ca; }
QListWidget#chatList { border: none; background: transparent; outline: 0; font-size: 13px; }
QListWidget#chatList::item {
    border: 1px solid transparent; border-radius: 7px; padding-left: 9px;
}
QListWidget#chatList::item:hover { background: #f9fbff; }
QListWidget#chatList::item:selected { background: #e0eafb; color: #254589; border-color: #d4e1f8; }
QListWidget#chatList::item:focus { border-color: #9ab1d7; }
QToolButton#chatMore { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 0; }
QToolButton#chatMore:hover, QToolButton#chatMore:pressed { background: #d4e2f8; }
QToolButton#chatMore:focus { border-color: #8fa9d5; }
QToolButton#chatMore::menu-indicator { image: none; width: 0; }
QMenu#chatMenu { background: #ffffff; border: 1px solid #d6deeb; padding: 4px; }
QMenu#chatMenu::item { padding: 7px 22px 7px 12px; border-radius: 5px; }
QMenu#chatMenu::item:selected { background: #e8effe; color: #254589; }
QMenu#chatMenu::item:disabled { color: #65748b; }
QMenu#chatMenu::separator { height: 1px; margin: 4px 6px; background: #e1e7f1; }
QTreeWidget#documentTable {
    background: #ffffff; border: none; outline: 0; alternate-background-color: #f5f7fb;
}
QTreeWidget#documentTable::item { padding: 9px 12px; border-bottom: 1px solid #ecf0f6; }
QTreeWidget#documentTable::item:hover { background: #eef3fc; }
QTreeWidget#documentTable::item:selected { background: #e8effe; color: #244586; }
QHeaderView::section {
    background: #f0f3f9; color: #495c7b; border: none; border-bottom: 1px solid #dfe6f2;
    padding: 9px 12px; font-size: 12px; font-weight: 600;
}
QTextBrowser#reading, QPlainTextEdit#editor, QPlainTextEdit#chatEntry {
    background: transparent; border: 1px solid transparent; border-radius: 7px;
    selection-background-color: #d7e5fc; selection-color: #1c3a76;
}
QPlainTextEdit#editor:disabled { color: #65748b; }
QPlainTextEdit#editor { font-size: 15px; }
QPlainTextEdit#editor:focus { border-color: #9ab1d7; }
QPlainTextEdit#chatEntry { font-size: 15px; border-radius: 10px; }
QPlainTextEdit#chatEntry:focus { border-color: #cfdbef; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 2px 1px; }
QScrollBar::handle:vertical { background: #bdcadf; min-height: 30px; border-radius: 3px; }
QScrollBar::handle:vertical:hover { background: #92a5c4; }
QScrollBar#conversationScroll::handle:vertical:disabled { background: transparent; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QStatusBar { background: #f5f6fa; color: #53627a; font-size: 12px; }
QStatusBar::item { border: none; }
"""


def label(text, role):
    result = QLabel(text)
    result.setProperty("role", role)
    return result


class LibrarySelector(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(RAIL_ICON), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x, y = self.width() - 14, self.height() / 2
        painter.drawPolyline([QPointF(x - 3, y - 1), QPointF(x, y + 2), QPointF(x + 3, y - 1)])
        painter.end()


def panel(name="surface"):
    frame = QFrame()
    frame.setObjectName(name)
    return frame


def column(widget, margins=(0, 0, 0, 0), spacing=0):
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def heading(title, description):
    widget = panel("pageHeading")
    layout = column(widget, spacing=5)
    layout.addWidget(label(title, "pageTitle"))
    subtitle = label(description, "secondary")
    subtitle.setWordWrap(True)
    layout.addWidget(subtitle)
    return widget


def symbol(name, color):
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 1.65, Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    if name == "brand":
        painter.drawPolyline([QPointF(4, 18), QPointF(11.8, 5), QPointF(19.6, 18)])
        painter.drawLine(QPointF(8, 14), QPointF(15.6, 14))
    elif name == "chat":
        painter.drawRoundedRect(QRectF(3.5, 4.2, 17, 13), 3, 3)
        painter.drawPolyline([QPointF(8, 17.2), QPointF(5.5, 20), QPointF(5.5, 16.5)])
        for y in (9, 12.5):
            painter.drawLine(QPointF(8, y), QPointF(16, y))
    elif name == "documents":
        painter.drawRoundedRect(QRectF(4.5, 3.5, 15, 17), 2.1, 2.1)
        for y in (8, 12, 16):
            painter.drawLine(QPointF(8, y), QPointF(16, y))
    elif name == "practice":
        painter.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        painter.drawPolyline([QPointF(7.8, 12.2), QPointF(10.7, 15.1), QPointF(16.5, 9.2)])
    elif name == "add":
        painter.drawLine(QPointF(6.5, 12), QPointF(17.5, 12))
        painter.drawLine(QPointF(12, 6.5), QPointF(12, 17.5))
    elif name == "send":
        painter.drawLine(QPointF(12, 18.5), QPointF(12, 5.5))
        painter.drawPolyline([QPointF(6.5, 11), QPointF(12, 5.5), QPointF(17.5, 11)])
    elif name == "more":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        for x in (5, 12, 19):
            painter.drawEllipse(QPointF(x, 12), 1.65, 1.65)
    painter.end()
    return QIcon(pixmap)


def brand_mark():
    mark = QLabel()
    mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
    mark.setFixedSize(QSize(38, 38))
    mark.setStyleSheet("background: #d9e5fd; border-radius: 10px;")
    mark.setPixmap(symbol("brand", ACCENT).pixmap(23, 23))
    return mark


def styled_text(text):
    return re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", escape(text))


def paragraphs(text):
    return "".join(
        f'<p style="margin-top: 0px; margin-bottom: 10px;">{styled_text(line)}</p>'
        for line in text.splitlines() if line.strip()
    )


def source_cards(sources, turn_id=None, active_index=None):
    if not sources:
        return ""
    cards = []
    for source in sources:
        location = escape(source["location"])
        document = escape(source["document"])
        excerpt = cached_markdown_html(source["excerpt"]).replace('<table border="1"', '<table width="100%" border="1"')
        title = f'[{source["index"]}] {document}'
        background = TINT
        if turn_id is not None:
            anchor = escape(f'reference-{turn_id}-{source["index"]}', quote=True)
            title = f'<a name="{anchor}">{title}</a>'
            if str(source["index"]) == active_index:
                background = "#dbe8ff"
        cards.append(
            '<table width="100%" cellpadding="10" cellspacing="0">'
            f'<tr><td bgcolor="{background}">'
            f'<p style="margin-top:0px;margin-bottom:6px;">'
            f'<span style="color:{ACCENT};font-weight:600;">{title}</span>'
            f' <span style="color:{MUTED};font-size:12px;">· {location}</span></p>'
            f'<div style="font-size:13px;color:{INK};">{excerpt}</div></td></tr></table>'
        )
    heading = f'<p style="font-size:12px;color:{MUTED};margin-top:12px;">原文引用</p>' if turn_id is None else ""
    return heading + "".join(cards)


def pipe_cells(line):
    stripped = line.strip()
    if line.startswith(("    ", "\t")) or re.match(r"(?:>|[-+*]\s|\d+[.)]\s|#{1,6}\s+[^\s|])", stripped):
        return []
    if not (stripped.startswith("|") or stripped.endswith("|") or re.search(r"\s\|\s", stripped)):
        return []
    cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]
    if cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "" and (stripped.startswith("|") or not line.endswith(" | ")):
        cells = cells[:-1]
    return cells if len(cells) >= 2 else []


def normalize_pipe_tables(text):
    rows = []
    fence = ""
    for line in text.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            cells = []
        elif marker:
            fence = marker[1]
            cells = []
        else:
            cells = pipe_cells(line)
        rows.append((line, cells))

    output = []
    for columns, group in groupby(rows, key=lambda row: len(row[1])):
        block = list(group)
        # DOCX text extraction joins cells with pipes and omits the Markdown divider.
        if columns and len(block) >= 2 and not any(
            all(re.fullmatch(r":?-+:?", cell) for cell in cells) for _, cells in block
        ):
            table = ["| " + " | ".join(cells) + " |" for _, cells in block]
            table.insert(1, "| " + " | ".join(["---"] * columns) + " |")
            output.extend(("", *table, ""))
        else:
            output.extend(line for line, _ in block)
    return "\n".join(output)


def markdown_html(text):
    document = QTextDocument()
    feature = QTextDocument.MarkdownFeature
    document.setMarkdown(normalize_pipe_tables(text), feature.MarkdownDialectGitHub | feature.MarkdownNoHTML)
    body = document.toHtml().split("<body", 1)[1].split(">", 1)[1].rsplit("</body>", 1)[0]
    # Keep image labels and link text as text without loading external resources.
    body = re.sub(r'<img\b[^>]*?\balt="([^"]*)"[^>]*>', r'\1', body)
    body = re.sub(r'<img\b[^>]*>|</?a\b[^>]*>', '', body)
    body = body.replace('<span style=" color:#0000ff;">', '<span>')
    body = body.replace('<table border="1"', '<table border="1" bordercolor="#dbe3ef"')
    body = body.replace('<pre style="', '<pre style=" background-color:#f0f4fa;')
    return body


cached_markdown_html = lru_cache(maxsize=128)(markdown_html)


def citation_link(turn_id, action, text):
    href = escape(f"aitrain-source:{turn_id}/{action}", quote=True)
    return f'<a href="{href}" style="color:{ACCENT};text-decoration:none;font-weight:600;">{text}</a>'


def cite_answer(body, turn_id, sources):
    indices = {str(source["index"]) for source in sources}

    def cite(match):
        index = match[1]
        return f"<sup>{citation_link(turn_id, index, index)}</sup>" if index in indices else match[0]

    # Qt emits both fenced and inline code as monospace spans. Leave their text intact.
    parts = re.split(r'(<pre\b[^>]*>.*?</pre>|<span style="[^"]*font-family:\'monospace\';[^"]*">.*?</span>|<[^>]+>)',
                     body, flags=re.DOTALL)
    return "".join(part if part.startswith("<") else re.sub(r"\[(\d+)\]", cite, part) for part in parts)


def message_html(question, answer, status, sources=(), error="", *, turn_id=None, show_sources=False, active_index=None):
    suffix = {"failed": " · 生成失败", "interrupted": " · 已中断", "streaming": " · 正在生成"}
    render_answer = markdown_html if status == "streaming" else cached_markdown_html
    body = render_answer(answer) if answer else f'<p style="color:{MUTED};">正在检索相关资料…</p>' if status == "streaming" else ""
    warning = f'<p style="color:#9e454b;font-size:13px;">{escape(error)}</p>' if error else ""
    references = ""
    if turn_id is not None and sources:
        body = cite_answer(body, turn_id, sources)
        toggle = citation_link(turn_id, "toggle", "收起引用 ⌃" if show_sources else "查看引用 ›")
        references = f'<p style="margin-top:12px;margin-bottom:9px;font-size:13px;">{toggle}</p>'
        if show_sources:
            references += source_cards(sources, turn_id, active_index)
    return (
        '<table width="100%" cellpadding="12" cellspacing="0"><tr>'
        f'<td width="28%"></td><td bgcolor="{QUESTION_BUBBLE}" width="72%">'
        f'{escape(question).replace(chr(10), "<br>")}</td></tr></table>'
        f'<p style="margin-top:19px;margin-bottom:8px;font-size:13px;color:{ACCENT};">'
        f'<b>知识库助手</b>{suffix.get(status, "")}</p>'
        '<table width="100%" cellpadding="13" cellspacing="0"><tr>'
        f'<td bgcolor="{ANSWER_BUBBLE}">{body}{warning}</td></tr></table>'
        f'{references}<p style="margin-bottom:17px;"></p>'
    )


def empty_html(title, description):
    return (
        '<div align="center"><p style="margin-top:48px;font-size:19px;color:#23334f;">'
        f'<b>{escape(title)}</b></p><p style="font-size:14px;color:{MUTED};">'
        f'{escape(description)}</p></div>'
    )
