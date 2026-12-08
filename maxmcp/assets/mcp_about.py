"""CLONE.SOFTWARE About dialog for 3dsmax-mcp."""
from pathlib import Path
import json
import re
import threading
import urllib.error
import urllib.request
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

# Logos ship beside this script (Contents/scripts in the bundle, maxmcp/assets in a checkout).
_HERE = Path(__file__).resolve().parent
PRODUCT_LOGO = _HERE / "3dsmax_mcp_logo.png"
CLONE_LOGO = _HERE / "clone_logo.svg"


class LogoWidget(QtWidgets.QWidget):
    """A logo file (SVG or image) drawn at a fixed width, or its name in text when the file is missing."""

    def __init__(self, path, width, fallback, fallback_aspect, parent=None):
        super().__init__(parent)
        self._fallback = fallback
        self._renderer = None
        self._pixmap = None
        self._scaled = None
        aspect = fallback_aspect
        if path.is_file():
            if path.suffix.lower() == ".svg":
                renderer = QSvgRenderer(str(path), self) if QSvgRenderer else None
                if renderer is not None and renderer.isValid():
                    self._renderer = renderer
                    box = renderer.viewBoxF()
                    if box.width() > 0 and box.height() > 0:
                        aspect = box.width() / box.height()
            else:
                pixmap = QtGui.QPixmap(str(path))
                if not pixmap.isNull():
                    self._pixmap = pixmap
                    aspect = pixmap.width() / float(pixmap.height())
        self.setFixedSize(int(round(width)), int(round(width / aspect)))

    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
        if self._renderer is not None:
            self._renderer.render(p, QtCore.QRectF(0, 0, self.width(), self.height()))
        elif self._pixmap is not None:
            # Downscale once with Qt's smooth filter; a large logo drawn straight into a small box aliases.
            dpr = self.devicePixelRatioF()
            size = QtCore.QSize(int(round(self.width() * dpr)), int(round(self.height() * dpr)))
            if self._scaled is None or self._scaled.size() != size:
                self._scaled = self._pixmap.scaled(size, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)
                self._scaled.setDevicePixelRatio(dpr)
            p.drawPixmap(0, 0, self._scaled)
        else:
            p.setPen(QtGui.QColor("#ffffff"))
            font = QtGui.QFont("Segoe UI")
            font.setWeight(QtGui.QFont.Black)
            px = max(8, int(self.height() * 0.6))
            font.setPixelSize(px)
            wide = QtGui.QFontMetrics(font).horizontalAdvance(self._fallback)
            if wide > self.width():
                font.setPixelSize(max(8, int(px * self.width() / float(wide))))
            p.setFont(font)
            p.drawText(self.rect(), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, self._fallback)
        p.end()


_FALLBACK_VERSION = "2.0.1"


def _read_version():
    """Read the installed package version from PackageContents.xml or pyproject.toml."""
    pkg_xml = _HERE.parent.parent / "PackageContents.xml"
    if pkg_xml.is_file():
        try:
            m = re.search(r'AppVersion="([^"]+)"', pkg_xml.read_text(encoding="utf-8"))
            if m:
                return m.group(1)
        except OSError:
            pass
    pyproject = _HERE.parent.parent / "pyproject.toml"
    if pyproject.is_file():
        try:
            m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.MULTILINE)
            if m:
                return m.group(1)
        except OSError:
            pass
    return _FALLBACK_VERSION


RELEASES_API = "https://api.github.com/repos/cl0nazepamm/3dsmax-mcp/releases/latest"
RELEASES_PAGE = "https://github.com/cl0nazepamm/3dsmax-mcp/releases/latest"


def _version_key(text):
    """(2, 0, 1) for '2.0.1' or 'v2.0.1', trailing zeros dropped so 2.0 == 2.0.0; None without a number."""
    m = re.match(r"\s*v?(\d+(?:\.\d+)*)", text or "")
    if not m:
        return None
    parts = [int(p) for p in m.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _check_latest(current):
    """Compare the installed version with GitHub's latest published release (pre-releases excluded)."""
    req = urllib.request.Request(RELEASES_API, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "3dsmax-mcp/" + current,
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            return {"state": "error", "message": "GitHub's rate limit was reached. Try again later."}
        if exc.code == 404:
            return {"state": "error", "message": "No published release was found."}
        return {"state": "error", "message": "GitHub answered HTTP %d." % exc.code}
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return {"state": "error", "message": "Could not reach GitHub (%s)." % reason}
    except ValueError:
        return {"state": "error", "message": "GitHub sent an unreadable answer."}

    tag = str(data.get("tag_name") or "")
    latest, installed = _version_key(tag), _version_key(current)
    if latest is None or installed is None:
        return {"state": "error", "message": "Could not compare %r with the installed v%s." % (tag, current)}
    version = tag.strip().lstrip("vV")
    if latest > installed:
        state = "available"
    elif latest < installed:
        state = "ahead"
    else:
        state = "current"
    return {"state": state, "latest": version, "url": data.get("html_url") or RELEASES_PAGE}


class _UpdateRelay(QtCore.QObject):
    """Carries the background check's result to the dialog on Max's main thread."""

    finished = QtCore.Signal(object)

    def __init__(self, callback, parent=None):
        super().__init__(parent)
        self._callback = callback
        self.finished.connect(self._deliver)

    @QtCore.Slot(object)
    def _deliver(self, result):
        self._callback(result)


def _start_update_check(relay, current):
    def run():
        try:
            result = _check_latest(current)
        except Exception as exc:  # never leave the dialog stuck on "checking"
            result = {"state": "error", "message": "Update check failed: %s" % exc}
        try:
            relay.finished.emit(result)
        except RuntimeError:
            pass  # the dialog was destroyed while checking

    threading.Thread(target=run, name="3dsmax-mcp update check", daemon=True).start()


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
        QLabel#status {{ color: #9a9a9a; font-size: {s(11)}px; }}
        QLabel#status[highlight="true"] {{ color: #ffffff; font-weight: bold; }}
        QFrame#rule {{ background-color: #242424; max-height: 1px; }}
        QPushButton {{ background-color: #141414; color: #ffffff; border: 1px solid #343434; padding: {s(8)}px {s(18)}px; font-family: "Consolas", monospace; font-size: {s(11)}px; letter-spacing: 1px; }}
        QPushButton:hover {{ background-color: #ffffff; color: #080808; border-color: #ffffff; }}
    """)

    lay = QtWidgets.QVBoxLayout(dlg)
    lay.setContentsMargins(s(24), s(22), s(24), s(18))
    lay.setSpacing(s(10))

    lay.addWidget(LogoWidget(PRODUCT_LOGO, s(280), "3DSMAX-MCP", 4.1, dlg), 0, QtCore.Qt.AlignLeft)
    lay.addSpacing(s(4))

    version = _read_version()
    sub = QtWidgets.QLabel(f"VERSION {version}")
    sub.setObjectName("sub")
    lay.addWidget(sub)

    desc = QtWidgets.QLabel("Unofficial 3ds Max MCP server.")
    lay.addWidget(desc)

    status = QtWidgets.QLabel()
    status.setObjectName("status")
    status.setWordWrap(True)
    status.setVisible(False)
    lay.addWidget(status)

    row = QtWidgets.QHBoxLayout()
    row.setSpacing(s(8))
    btn_update = QtWidgets.QPushButton("CHECK UPDATES")
    btn_update.setObjectName("update")
    btn_update.setCursor(QtCore.Qt.PointingHandCursor)
    btn_close = QtWidgets.QPushButton("CLOSE")
    btn_close.setCursor(QtCore.Qt.PointingHandCursor)
    btn_close.setDefault(True)
    btn_close.clicked.connect(dlg.accept)
    row.addStretch(1)
    row.addWidget(btn_update)
    row.addWidget(btn_close)
    lay.addLayout(row)

    rule = QtWidgets.QFrame()
    rule.setObjectName("rule")
    rule.setFrameShape(QtWidgets.QFrame.HLine)
    lay.addSpacing(s(4))
    lay.addWidget(rule)

    footer = QtWidgets.QHBoxLayout()
    footer.setSpacing(s(8))
    brand = QtWidgets.QVBoxLayout()
    brand.setSpacing(s(6))
    brand.addWidget(LogoWidget(CLONE_LOGO, s(110), "CLONE", 4.7, dlg), 0, QtCore.Qt.AlignLeft)
    copy = QtWidgets.QLabel("CLONE.SOFTWARE \u00a9 2026")
    copy.setObjectName("copy")
    brand.addWidget(copy)
    footer.addLayout(brand)
    footer.addStretch(1)
    btn_site = QtWidgets.QPushButton("CLONE.LLC")
    btn_site.setCursor(QtCore.Qt.PointingHandCursor)
    btn_site.clicked.connect(lambda: webbrowser.open("https://clone.llc"))
    footer.addWidget(btn_site, 0, QtCore.Qt.AlignBottom)
    lay.addLayout(footer)

    update_url = {"url": None}

    def set_status(text, highlight=False):
        status.setText(text)
        status.setProperty("highlight", highlight)
        status.style().unpolish(status)
        status.style().polish(status)
        status.setVisible(True)
        dlg.adjustSize()

    def on_result(result):
        state = result.get("state")
        btn_update.setEnabled(True)
        if state == "available":
            update_url["url"] = result["url"]
            set_status(f"A new update is available: v{result['latest']} (installed v{version}).", True)
            btn_update.setText(f"GET v{result['latest']}")
        elif state == "current":
            set_status(f"3dsmax-mcp is up to date (v{version}).")
            btn_update.setText("CHECK UPDATES")
        elif state == "ahead":
            set_status(f"v{version} is newer than the latest release (v{result['latest']}).")
            btn_update.setText("CHECK UPDATES")
        else:
            set_status(result.get("message") or "Could not check for updates.")
            btn_update.setText("RETRY")

    relay = _UpdateRelay(on_result, dlg)

    def on_update_clicked():
        if update_url["url"]:
            webbrowser.open(update_url["url"])
            return
        btn_update.setEnabled(False)
        btn_update.setText("CHECKING...")
        set_status("Checking GitHub for a newer release...")
        _start_update_check(relay, version)

    btn_update.clicked.connect(on_update_clicked)

    _about_dialog = dlg
    dlg.show()


show_about()
