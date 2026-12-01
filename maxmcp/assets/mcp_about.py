"""CLONE.SOFTWARE About dialog for 3dsmax-mcp."""
from pathlib import Path
import re
import webbrowser

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    try:
        from PySide6.QtSvg import QSvgRenderer
    except Exception:
        QSvgRenderer = None
except ImportError:
    from PySide2 import QtCore, QtGui, QtWidgets
    try:
        from PySide2.QtSvg import QSvgRenderer
    except Exception:
        QSvgRenderer = None

import qtmax

_about_dialog = None

CLONE_LOGO_SVG = b"""<?xml version="1.0" encoding="UTF-8"?>
<svg viewBox="0 0 9946 2113" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="brand-logo-grad" x1="0" y1="0" x2="1" y2="0" gradientUnits="userSpaceOnUse" gradientTransform="matrix(9.6,-360.24,46.621501,1.242412,1226.64,1765.44)">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0"/>
      <stop offset="1" stop-color="#ffffff" stop-opacity="1"/>
    </linearGradient>
  </defs>
  <g transform="matrix(4.166667,0,0,4.166667,-84.577216,-5204.166158)">
    <path fill="url(#brand-logo-grad)" d="M20.299,1748.64C79.64,1622.115 295.161,1485.846 809.128,1448.7L813.215,1452.105L606.513,1496.987C606.513,1496.987 931.924,1452.991 1303.375,1452.991C1491.91,1452.991 2000.782,1462.798 2337.907,1633.2C2276.393,1602.106 2064.347,1545.756 1873.288,1515.512C1729.194,1492.703 1597.58,1490.994 1548.421,1490.994C962.667,1490.994 509.522,1591.744 404.995,1748.64L20.299,1748.64Z"/>
    <g fill="#ffffff" transform="translate(-28.56,312.96)">
      <path d="M552.138,1443.134C692.767,1443.134 792.523,1360.696 792.523,1242.236L663.671,1242.236C656.051,1299.734 620.72,1333.679 552.138,1333.679C470.394,1333.679 429.521,1283.108 429.521,1189.587C429.521,1096.065 470.394,1045.495 552.138,1045.495C622.106,1045.495 656.051,1082.21 663.671,1132.781L792.523,1132.781C792.523,1016.399 689.996,936.04 552.138,936.04C392.805,936.04 295.128,1039.26 295.128,1189.587C295.128,1339.914 392.805,1443.134 552.138,1443.134Z"/>
      <path d="M1140.284,1436.206L1140.284,1326.751L919.989,1326.751L919.989,942.967L785.595,942.967L785.595,1436.206L1140.284,1436.206Z"/>
      <path d="M1341.874,1443.134C1501.207,1443.134 1598.885,1339.914 1598.885,1189.587C1598.885,1039.26 1501.207,936.04 1341.874,936.04C1182.542,936.04 1084.864,1039.26 1084.864,1189.587C1084.864,1339.914 1182.542,1443.134 1341.874,1443.134ZM1341.874,1333.679C1260.13,1333.679 1219.257,1283.108 1219.257,1189.587C1219.257,1096.065 1260.13,1045.495 1341.874,1045.495C1423.619,1045.495 1464.491,1096.065 1464.491,1189.587C1464.491,1283.108 1423.619,1333.679 1341.874,1333.679Z"/>
      <path d="M2038.089,1436.206L2038.089,942.967L1910.623,942.967L1910.623,1242.236L1733.279,942.967L1591.957,942.967L1591.957,1436.206L1719.424,1436.206L1719.424,1136.938L1896.768,1436.206L2038.089,1436.206Z"/>
      <path d="M2435.728,1436.206L2435.728,1326.751L2186.338,1326.751L2186.338,1236.001L2413.56,1236.001L2413.56,1133.474L2186.338,1133.474L2186.338,1052.422L2435.728,1052.422L2435.728,942.967L2051.944,942.967L2051.944,1436.206L2435.728,1436.206Z"/>
    </g>
  </g>
</svg>
"""


class LogoWidget(QtWidgets.QWidget):
    def __init__(self, scale=1.0, parent=None):
        super().__init__(parent)
        self._renderer = QSvgRenderer(QtCore.QByteArray(CLONE_LOGO_SVG), self) if QSvgRenderer else None
        self.setFixedSize(int(round(210 * scale)), int(round(45 * scale)))

    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        if self._renderer and self._renderer.isValid():
            self._renderer.render(p, QtCore.QRectF(0, 0, self.width(), self.height()))
        else:
            p.setPen(QtGui.QColor("#ffffff"))
            p.setFont(QtGui.QFont("Segoe UI", 22, QtGui.QFont.Black))
            p.drawText(self.rect(), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, "CLONE")
        p.end()


_FALLBACK_VERSION = "2.0.1"


def _read_version():
    """Read the installed package version from PackageContents.xml or pyproject.toml."""
    here = Path(__file__).resolve().parent
    pkg_xml = here.parent.parent / "PackageContents.xml"
    if pkg_xml.is_file():
        try:
            m = re.search(r'AppVersion="([^"]+)"', pkg_xml.read_text(encoding="utf-8"))
            if m:
                return m.group(1)
        except OSError:
            pass
    pyproject = here.parent.parent / "pyproject.toml"
    if pyproject.is_file():
        try:
            m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.MULTILINE)
            if m:
                return m.group(1)
        except OSError:
            pass
    return _FALLBACK_VERSION


def show_about():
    global _about_dialog
    if _about_dialog is not None:
        try:
            _about_dialog.close()
        except Exception:
            pass
        _about_dialog = None

    scr = QtGui.QGuiApplication.primaryScreen()
    sc = max(1.0, scr.logicalDotsPerInchX() / 96.0) if scr is not None else 1.0
    s = lambda v: int(round(v * sc))

    dlg = QtWidgets.QDialog(qtmax.GetQMaxMainWindow())
    dlg.setWindowTitle("About 3dsmax-mcp")
    dlg.setWindowFlags(QtCore.Qt.Dialog | QtCore.Qt.WindowTitleHint | QtCore.Qt.WindowCloseButtonHint)
    dlg.setFixedWidth(s(380))
    dlg.setStyleSheet(f"""
        QDialog {{ background-color: #080808; color: #e6e6e6; border: 1px solid #262626; }}
        QLabel {{ background: transparent; color: #cccccc; font-family: "Consolas", "Segoe UI", monospace; font-size: {s(12)}px; }}
        QLabel#sub {{ color: #ffffff; font-size: {s(12)}px; letter-spacing: {s(2)}px; font-weight: bold; }}
        QLabel#copy {{ color: #7a7a7a; font-size: {s(10)}px; letter-spacing: 1px; }}
        QFrame#rule {{ background-color: #242424; max-height: 1px; }}
        QPushButton {{ background-color: #141414; color: #ffffff; border: 1px solid #343434; padding: {s(8)}px {s(18)}px; font-family: "Consolas", monospace; font-size: {s(11)}px; letter-spacing: 1px; }}
        QPushButton:hover {{ background-color: #ffffff; color: #080808; border-color: #ffffff; }}
    """)

    lay = QtWidgets.QVBoxLayout(dlg)
    lay.setContentsMargins(s(24), s(22), s(24), s(18))
    lay.setSpacing(s(10))

    lay.addWidget(LogoWidget(sc, dlg), 0, QtCore.Qt.AlignLeft)

    sub = QtWidgets.QLabel(f"3DSMAX-MCP  v{_read_version()}")
    sub.setObjectName("sub")
    lay.addWidget(sub)

    desc = QtWidgets.QLabel("Unofficial 3ds Max MCP server.")
    lay.addWidget(desc)

    rule = QtWidgets.QFrame()
    rule.setObjectName("rule")
    rule.setFrameShape(QtWidgets.QFrame.HLine)
    lay.addWidget(rule)

    copy = QtWidgets.QLabel("CLONE.SOFTWARE \u00a9 2026")
    copy.setObjectName("copy")
    lay.addWidget(copy)

    row = QtWidgets.QHBoxLayout()
    row.setSpacing(s(8))
    btn_site = QtWidgets.QPushButton("CLONE.LLC")
    btn_site.setCursor(QtCore.Qt.PointingHandCursor)
    btn_site.clicked.connect(lambda: webbrowser.open("https://clone.llc"))
    btn_close = QtWidgets.QPushButton("CLOSE")
    btn_close.setCursor(QtCore.Qt.PointingHandCursor)
    btn_close.setDefault(True)
    btn_close.clicked.connect(dlg.accept)
    row.addWidget(btn_site)
    row.addStretch(1)
    row.addWidget(btn_close)
    lay.addLayout(row)

    _about_dialog = dlg
    dlg.show()


show_about()
