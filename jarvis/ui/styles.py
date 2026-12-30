"""Black and Cyan Holographic QSS Theme for J.A.R.V.I.S."""

HOLOGRAPHIC_QSS = """
QMainWindow, QDialog {
    background-color: #030712;
    color: #E0F7FA;
    font-family: 'Segoe UI', 'Consolas', sans-serif;
    font-size: 13px;
}

QWidget {
    background-color: transparent;
    color: #E0F7FA;
}

QFrame#HoloPanel {
    background-color: rgba(8, 20, 38, 215);
    border: 1px solid rgba(0, 240, 255, 95);
    border-radius: 10px;
}

QLabel#SectionTitle {
    color: #00F0FF;
    font-family: 'Consolas', 'Segoe UI', monospace;
    font-size: 12px;
    font-weight: bold;
    letter-spacing: 2px;
}

QLabel#HeaderBrand {
    color: #00F0FF;
    font-family: 'Consolas', 'Segoe UI', monospace;
    font-size: 20px;
    font-weight: bold;
    letter-spacing: 4px;
}

QLabel#ClockLabel {
    color: #7DF9FF;
    font-family: 'Consolas', monospace;
    font-size: 22px;
    font-weight: bold;
}

QLabel#MicBadge {
    background-color: rgba(0, 240, 255, 28);
    border: 1px solid #00F0FF;
    border-radius: 12px;
    padding: 4px 12px;
    color: #00F0FF;
    font-family: 'Consolas', monospace;
    font-weight: bold;
    font-size: 11px;
}

QPushButton {
    background-color: rgba(0, 180, 216, 35);
    color: #E0F7FA;
    border: 1px solid rgba(0, 240, 255, 140);
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: rgba(0, 240, 255, 70);
    border: 1px solid #00F0FF;
    color: #FFFFFF;
}

QPushButton:pressed {
    background-color: rgba(0, 240, 255, 115);
}

QPushButton:checked {
    background-color: rgba(0, 240, 255, 90);
    border: 1px solid #7DF9FF;
    color: #FFFFFF;
}

QPushButton#DangerBtn {
    background-color: rgba(239, 68, 68, 45);
    border: 1px solid #EF4444;
    color: #FCA5A5;
}

QPushButton#DangerBtn:hover {
    background-color: rgba(239, 68, 68, 95);
    color: #FFFFFF;
}

QPushButton#AccentBtn {
    background-color: rgba(0, 240, 255, 55);
    border: 1px solid #00F0FF;
    color: #FFFFFF;
}

QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: rgba(5, 14, 28, 230);
    color: #E0F7FA;
    border: 1px solid rgba(0, 240, 255, 95);
    border-radius: 6px;
    padding: 6px 8px;
    selection-background-color: #00B4D8;
}

QLineEdit:focus, QTextEdit:focus, QComboBox:focus {
    border: 1px solid #00F0FF;
}

QComboBox QAbstractItemView {
    background-color: #071324;
    color: #E0F7FA;
    selection-background-color: #0077B6;
    border: 1px solid #00F0FF;
}

QTabWidget::pane {
    border: 1px solid rgba(0, 240, 255, 80);
    border-radius: 8px;
    background-color: rgba(6, 16, 32, 200);
}

QTabBar::tab {
    background-color: rgba(8, 22, 42, 180);
    color: #80DEEA;
    border: 1px solid rgba(0, 240, 255, 65);
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 10px;
    margin-right: 2px;
    font-size: 11px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: rgba(0, 240, 255, 50);
    color: #FFFFFF;
    border: 1px solid #00F0FF;
}

QListWidget, QTableWidget {
    background-color: rgba(4, 12, 24, 220);
    border: 1px solid rgba(0, 240, 255, 70);
    border-radius: 6px;
    color: #E0F7FA;
    gridline-color: rgba(0, 240, 255, 35);
}

QListWidget::item:selected, QTableWidget::item:selected {
    background-color: rgba(0, 180, 216, 85);
    color: #FFFFFF;
}

QHeaderView::section {
    background-color: rgba(0, 120, 160, 75);
    color: #7DF9FF;
    padding: 5px;
    border: none;
    font-weight: bold;
    font-size: 11px;
}

QProgressBar {
    background-color: rgba(6, 20, 38, 220);
    border: 1px solid rgba(0, 240, 255, 90);
    border-radius: 5px;
    text-align: center;
    color: #E0F7FA;
    font-family: 'Consolas', monospace;
    font-size: 11px;
    height: 16px;
}

QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0077B6, stop:1 #00F0FF);
    border-radius: 4px;
}

QCalendarWidget QWidget {
    background-color: #071324;
    color: #E0F7FA;
}

QCalendarWidget QAbstractItemView:enabled {
    background-color: #040D1B;
    color: #E0F7FA;
    selection-background-color: #00B4D8;
    selection-color: #030712;
}

QScrollBar:vertical {
    background: rgba(5, 14, 28, 180);
    width: 8px;
    border-radius: 4px;
}

QScrollBar::handle:vertical {
    background: rgba(0, 240, 255, 120);
    border-radius: 4px;
    min-height: 24px;
}
"""
