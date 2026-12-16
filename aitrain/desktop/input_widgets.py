from math import ceil

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QMimeData, Qt, Signal, QVariantAnimation
from PySide6.QtGui import (
    QColor, QContextMenuEvent, QFontMetricsF, QPainter, QPainterPath, QTextCursor, QTextDocumentFragment,
    QTextFrameFormat, QTextLength, QTextTable,
)
from PySide6.QtWidgets import QApplication, QMenu, QPlainTextEdit, QTextBrowser

from .theme import ANSWER_BUBBLE, QUESTION_BUBBLE


class SendEditor(QPlainTextEdit):
    submitted = Signal()
    composition_changed = Signal()

    def __init__(self, prompt, shortcuts):
        super().__init__()
        self.prompt = prompt
        self.shortcuts = shortcuts
        self.composing = False
        self.setObjectName("editor")
        self.setTabChangesFocus(True)
        self.setPlaceholderText(prompt)
        self.setAccessibleName(prompt)
        self.setAccessibleDescription(shortcuts)

    def has_input(self):
        return self.composing or not self.document().isEmpty()

    def inputMethodEvent(self, event):
        composing = bool(event.preeditString())
        changed = composing != self.composing
        self.composing = composing
        if composing and changed:
            # Qt's placeholder counts committed text only, so hide it before painting preedit text.
            self.setPlaceholderText("")
        super().inputMethodEvent(event)
        if changed:
            if not composing:
                self.setPlaceholderText(self.prompt)
            self.composition_changed.emit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not self.isReadOnly():
            if self.composing:
                event.accept()
                return
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if modifiers == Qt.KeyboardModifier.ShiftModifier:
                cursor = self.textCursor()
                cursor.insertBlock()
                self.setTextCursor(cursor)
                event.accept()
                return
            if modifiers == Qt.KeyboardModifier.NoModifier:
                if not event.isAutoRepeat():
                    self.submitted.emit()
                event.accept()
                return
        super().keyPressEvent(event)


class ConversationView(QTextBrowser):
    latest_visibility_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.setObjectName("reading")
        self.setOpenLinks(False)
        self.document().setDocumentMargin(5)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.position = None
        self.history_html = None
        self.live_html = ""
        self.live_frame = None
        self.restoring = False
        self.smooth_follow = False
        self.scroll_origin = self.scroll_target = 0
        self.follow = QVariantAnimation(self)
        self.follow.setStartValue(0.0)
        self.follow.setEndValue(1.0)
        self.follow.setDuration(135)
        self.follow.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.follow.valueChanged.connect(self.follow_step)
        scroll = self.verticalScrollBar()
        scroll.setObjectName("conversationScroll")
        scroll.valueChanged.connect(self.remember_position)
        scroll.rangeChanged.connect(lambda *_: self.restore_position(smooth=self.smooth_follow))

    def event(self, event):
        # Qt can reposition the viewport while remapping or resizing the document.
        if event.type() not in (QEvent.Type.Show, QEvent.Type.Resize) or getattr(self, "restoring", True):
            return super().event(event)
        self.restoring = True
        try:
            handled = super().event(event)
            self.fit_question_bubbles(self.message_frames())
        finally:
            self.restoring = False
        self.restore_position()
        return handled

    def paintEvent(self, event):
        super().paintEvent(event)
        # Qt's rich text tables have square corners. Round only the background corners,
        # keeping the message text, nested tables and citation links in the native document.
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for _, _, rect in self.message_bubbles():
            if not rect.intersects(event.rect()):
                continue
            outer = QPainterPath()
            outer.addRect(rect)
            rounded = QPainterPath()
            rounded.addRoundedRect(rect, 12, 12)
            painter.fillPath(outer.subtracted(rounded), QColor("#ffffff"))
        painter.end()

    def message_frames(self):
        frames = self.document().rootFrame().childFrames()
        if self.live_frame is not None:
            frames += self.live_frame.childFrames()
        return frames

    @staticmethod
    def message_cells(frames):
        for frame in frames:
            if not isinstance(frame, QTextTable) or frame.rows() != 1:
                continue
            cell = frame.cellAt(0, frame.columns() - 1)
            color = cell.format().background().color().name()
            if color in (QUESTION_BUBBLE, ANSWER_BUBBLE):
                yield frame, cell, color

    def fit_question_bubbles(self, frames):
        document = self.document()
        available = self.viewport().width() - 2 * document.documentMargin()
        max_width = max(1, int(available * 0.72))
        edit = QTextCursor(document)
        edit.beginEditBlock()
        for frame, cell, color in self.message_cells(frames):
            if color != QUESTION_BUBBLE:
                continue
            block = cell.firstCursorPosition().block()
            fragment = block.begin().fragment()
            font = document.defaultFont()
            if fragment.isValid():
                font = fragment.charFormat().font().resolve(font)
            metrics = QFontMetricsF(font)
            text_width = max(map(metrics.horizontalAdvance, block.text().splitlines()), default=0)
            formatting = frame.format()
            # Leave room for fractional glyph widths and Qt's final line break calculation.
            width = min(max_width, ceil(text_width + 2 * formatting.cellPadding()) + 2)
            constraints = [QTextLength(QTextLength.Type.VariableLength, 0),
                           QTextLength(QTextLength.Type.FixedLength, width)]
            if formatting.columnWidthConstraints() != constraints:
                formatting.setColumnWidthConstraints(constraints)
                frame.setFormat(formatting)
        edit.endEditBlock()

    def message_bubbles(self):
        layout = self.document().documentLayout()
        scroll_x = self.horizontalScrollBar().value()
        scroll_y = self.verticalScrollBar().value()
        visible = self.viewport().rect()
        for frame, cell, color in self.message_cells(self.message_frames()):
            pad = frame.format().cellPadding()
            rect = layout.frameBoundingRect(frame).translated(-pad - scroll_x, -pad - scroll_y)
            if not rect.intersects(visible):
                continue
            block = cell.firstCursorPosition().block()
            rect.setLeft(layout.blockBoundingRect(block).left() - pad - scroll_x)
            yield cell, color, rect

    def contextMenuEvent(self, event):
        keyboard = event.reason() == QContextMenuEvent.Reason.Keyboard
        position = self.cursorRect().center() if keyboard else event.pos()
        menu = QMenu(self)
        menu.setObjectName("chatMenu")
        for cell, color, rect in self.message_bubbles():
            if rect.contains(position):
                cursor = cell.firstCursorPosition()
                cursor.setPosition(cell.lastPosition(), QTextCursor.MoveMode.KeepAnchor)
                message = QTextDocumentFragment(cursor)
                if not message.isEmpty():
                    title = "复制整条提问" if color == QUESTION_BUBBLE else "复制整条回复"
                    menu.addAction(title, lambda: self.copy_fragment(message))
                break
        selection = self.textCursor()
        if selection.hasSelection():
            selected = QTextDocumentFragment(selection)
            selected_text = selection.selectedText().replace("\u2028", "\n").replace("\u2029", "\n")
            menu.addAction("复制所选文字", lambda: self.copy_fragment(selected, selected_text))
        if not self.document().isEmpty():
            if not menu.isEmpty():
                menu.addSeparator()
            menu.addAction("全选", self.selectAll)
        if menu.isEmpty():
            menu.deleteLater()
        else:
            menu.aboutToHide.connect(menu.deleteLater)
            menu.popup(self.viewport().mapToGlobal(position) if keyboard else event.globalPos())
        event.accept()

    @staticmethod
    def copy_fragment(fragment, text=None):
        data = QMimeData()
        data.setText(fragment.toPlainText().strip() if text is None else text)
        data.setHtml(fragment.toHtml())
        QApplication.clipboard().setMimeData(data)

    def is_latest_visible(self):
        scroll = self.verticalScrollBar()
        return scroll.maximum() - scroll.value() <= 4

    def remember_position(self, value):
        if not self.restoring:
            self.follow.stop()
            visible = self.is_latest_visible()
            self.position = None if visible else value
            self.latest_visibility_changed.emit(visible)

    def set_scroll_value(self, value):
        self.restoring = True
        try:
            self.verticalScrollBar().setValue(value)
        finally:
            self.restoring = False

    def follow_step(self, progress):
        value = self.scroll_origin + progress * (self.scroll_target - self.scroll_origin)
        self.set_scroll_value(round(value))

    def restore_position(self, *, smooth=False):
        if self.restoring:
            return
        scroll = self.verticalScrollBar()
        target = scroll.maximum() if self.position is None else self.position
        if smooth and self.position is None and target > scroll.value():
            if self.follow.state() != QAbstractAnimation.State.Running or self.scroll_target != target:
                self.follow.stop()
                self.scroll_origin, self.scroll_target = scroll.value(), target
                self.follow.start()
        else:
            self.follow.stop()
            self.set_scroll_value(target)
        self.latest_visibility_changed.emit(self.position is None or self.is_latest_visible())

    def display(self, text, position, *, live="", smooth=False):
        scroll = self.verticalScrollBar()
        previous = scroll.value()
        self.position = position
        self.smooth_follow = smooth
        self.restoring = True
        try:
            if text != self.history_html or (not live and self.live_frame is not None):
                self.live_frame = None
                self.live_html = ""
                self.history_html = text
                self.setHtml(text)
                self.fit_question_bubbles(self.document().rootFrame().childFrames())
            if live != self.live_html:
                self.update_live_frame(live)
                self.live_html = live
            if smooth and position is None:
                scroll.setValue(previous)
        finally:
            self.restoring = False
        self.restore_position(smooth=smooth)

    def update_live_frame(self, html):
        if self.live_frame is None:
            cursor = QTextCursor(self.document())
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self.live_frame = cursor.insertFrame(QTextFrameFormat())
        cursor = self.live_frame.firstCursorPosition()
        cursor.setPosition(self.live_frame.lastPosition(), QTextCursor.MoveMode.KeepAnchor)
        cursor.insertHtml(html)
        self.fit_question_bubbles(self.live_frame.childFrames())

    def jump_to_latest(self):
        self.position = None
        self.restore_position()
