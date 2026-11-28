"""Clean ultra-minimal White theme: hairline tables, no boxy containers, crisp rounded pill buttons."""

MACOS_STYLE = """
/* Base Application Style */
QWidget {
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "Helvetica Neue", Arial, sans-serif;
    font-size: 13px;
    color: #202124;
    background-color: transparent;
}

QMainWindow, QDialog {
    background-color: #ffffff;
    color: #202124;
}

QScrollArea, QStackedWidget {
    background-color: #ffffff;
    border: none;
}

/* Header Container */
#headerContainer {
    background-color: #ffffff;
    border: none;
    border-bottom: 1px solid #e8eaed;
}

#appTitle {
    font-size: 18px;
    font-weight: 600;
    color: #202124;
    letter-spacing: -0.2px;
}

#appSubtitle {
    font-size: 11px;
    color: #5f6368;
    font-weight: 400;
}

/* Workspace Status Strip (no CSS margin/padding that could clip QLabel text) */
#workspaceBanner {
    background-color: #ffffff;
    border: none;
    border-bottom: 1px solid #e8eaed;
}

#workspaceBanner[warning="true"] {
    background-color: #fce8e6;
    border: none;
    border-bottom: 1px solid #f2b8b5;
}

#workspaceBannerText {
    font-size: 12px;
    color: #3c4043;
    font-weight: 500;
}

/* SD Card Detection Strip */
#sdCardBanner {
    background-color: #e8f0fe;
    border: none;
    border-bottom: 1px solid #c2d7fa;
}

#sdCardBannerText {
    font-size: 12px;
    font-weight: 600;
    color: #1967d2;
}

/* Drop Zone */
#dropZone {
    background-color: #fafafa;
    border: 1.5px dashed #dadce0;
    border-radius: 12px;
}

#dropZone[dragOver="true"] {
    background-color: #e8f0fe;
    border: 2px dashed #1a73e8;
}

#dropZoneTitle {
    font-size: 15px;
    font-weight: 600;
    color: #202124;
    margin-top: 4px;
}

#dropZoneSubtitle {
    font-size: 12px;
    color: #5f6368;
    margin-top: 2px;
}

/* Clean Line-Only Queue & Album Tables (no outer box, no striped boxes) */
QTableWidget {
    background-color: transparent;
    border: none;
    border-radius: 0px;
    gridline-color: transparent;
    selection-background-color: #e8f0fe;
    selection-color: #1967d2;
    color: #202124;
}

QHeaderView::section {
    background-color: transparent;
    color: #5f6368;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    padding: 10px 12px;
    border: none;
    border-bottom: 1px solid #dadce0;
}

QTableWidget::item {
    padding: 6px 12px;
    border: none;
    border-bottom: 1px solid #e8eaed;
}

/* Summary / Control Bottom Bar */
#progressStrip {
    background-color: #f8f9fa;
    border: none;
    border-top: 1px solid #e8eaed;
}

#progressLabel {
    font-size: 12px;
    color: #202124;
    font-weight: 500;
}

#summaryBar {
    background-color: #ffffff;
    border: none;
    border-top: 1px solid #e8eaed;
}

#summaryText {
    font-size: 12px;
    color: #5f6368;
    font-weight: 500;
}

/* Exact Pill-Rounded Push Buttons (20 + 12 + 2 = 34px -> radius 17px) */
QPushButton {
    background-color: #ffffff;
    border: 1px solid #dadce0;
    border-radius: 17px;
    min-height: 20px;
    padding: 6px 16px;
    font-size: 12px;
    font-weight: 500;
    color: #3c4043;
}

QPushButton:hover {
    background-color: #f1f3f4;
    border-color: #bdc1c6;
}

QPushButton:pressed {
    background-color: #e8eaed;
}

QPushButton:disabled {
    background-color: #ffffff;
    border-color: #e8eaed;
    color: #9aa0a6;
}

QPushButton#btnPrimary {
    background-color: #1a73e8;
    border: 1px solid #1a73e8;
    border-radius: 17px;
    min-height: 20px;
    padding: 6px 18px;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#btnPrimary:hover {
    background-color: #1557b0;
    border-color: #1557b0;
}

QPushButton#btnPrimary:pressed {
    background-color: #174ea6;
}

QPushButton#btnPrimary:disabled {
    background-color: #f1f3f4;
    border-color: #e0e2e6;
    color: #9aa0a6;
}

QPushButton#btnPillActive {
    background-color: #e8f0fe;
    border: 1px solid #1a73e8;
    border-radius: 17px;
    min-height: 20px;
    padding: 6px 16px;
    color: #1967d2;
    font-weight: 600;
}

QPushButton#btnPillActive:hover {
    background-color: #d2e3fc;
}

QPushButton#btnDanger {
    background-color: #ffffff;
    border: 1px solid #f2b8b5;
    border-radius: 17px;
    min-height: 20px;
    padding: 6px 16px;
    color: #d93025;
}

QPushButton#btnDanger:hover {
    background-color: #fce8e6;
    border-color: #d93025;
}

QPushButton#btnDanger:disabled {
    background-color: #ffffff;
    border-color: #e8eaed;
    color: #9aa0a6;
}

/* Compact Pill Buttons Inside Table Rows (18 + 10 + 2 = 30px -> radius 15px) */
QTableWidget QPushButton {
    min-height: 18px;
    border-radius: 15px;
    padding: 5px 14px;
    font-size: 12px;
}

QTableWidget QPushButton#btnPrimary {
    min-height: 18px;
    border-radius: 15px;
    padding: 5px 14px;
}

QTableWidget QPushButton#btnDanger {
    min-height: 18px;
    border-radius: 15px;
    padding: 5px 10px;
}

/* Menus (used for Links dropdowns) */
QMenu {
    background-color: #ffffff;
    border: 1px solid #dadce0;
    border-radius: 10px;
    padding: 6px;
    color: #202124;
}

QMenu::item {
    padding: 7px 14px;
    border-radius: 6px;
}

QMenu::item:selected {
    background-color: #e8f0fe;
    color: #1967d2;
}

/* GroupBox (used cleanly in modal Settings/Upload dialogs) */
QGroupBox {
    background-color: #ffffff;
    border: 1px solid #e0e2e6;
    border-radius: 12px;
    margin-top: 16px;
    padding: 16px;
    font-weight: 600;
    color: #202124;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 8px;
    color: #5f6368;
}

/* Flat borderless container for Home Album & Event list */
#albumCard {
    background-color: transparent;
    border: none;
}

#cardTitle {
    font-size: 15px;
    font-weight: 600;
    color: #202124;
}

#cardSubtitle {
    font-size: 12px;
    color: #5f6368;
}

#cardHint {
    font-size: 11px;
    color: #5f6368;
}

/* Inputs & Comboboxes */
QLineEdit, QComboBox, QDateEdit {
    background-color: #ffffff;
    border: 1px solid #dadce0;
    border-radius: 10px;
    padding: 8px 12px;
    font-size: 13px;
    color: #202124;
}

QLineEdit:focus, QComboBox:focus, QDateEdit:focus {
    background-color: #ffffff;
    border: 1.5px solid #1a73e8;
}

QComboBox::drop-down, QDateEdit::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #ffffff;
    color: #202124;
    border: 1px solid #dadce0;
    selection-background-color: #e8f0fe;
    selection-color: #1967d2;
}

#albumTitleInput {
    background-color: #ffffff;
    border: 1px solid #dadce0;
    border-radius: 10px;
    padding: 9px 14px;
    font-size: 13px;
    color: #202124;
}

#albumTitleInput:focus {
    background-color: #ffffff;
    border: 1.5px solid #1a73e8;
}

#albumListTable {
    margin: 0px;
}

/* Flat borderless strip with hairline bottom border */
#albumContextBar {
    background-color: #ffffff;
    border: none;
    border-bottom: 1px solid #e8eaed;
}

#activeAlbumLabel {
    font-size: 14px;
    font-weight: 600;
    color: #202124;
}

QProgressBar {
    background-color: #f1f3f4;
    border: 1px solid #dadce0;
    border-radius: 6px;
    text-align: center;
    color: #202124;
    height: 16px;
}

QProgressBar::chunk {
    background-color: #1a73e8;
    border-radius: 5px;
}

QMessageBox {
    background-color: #ffffff;
    color: #202124;
}

QMessageBox QLabel {
    color: #202124;
}

QStatusBar {
    background-color: #ffffff;
    color: #5f6368;
    border-top: 1px solid #e8eaed;
}
"""
