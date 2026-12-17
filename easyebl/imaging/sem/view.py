"""SEM image display: fitted image, scan-line marker, data bar with scale bar.

Mouse:
* left drag – the measuring line (its length is shown on the image; kept in field µm, so it stays
  on the feature while the scan pans or zooms); a click without a drag clears it
* Shift + left drag – beam shift (pans the scanned region), the image follows the mouse
* Shift + wheel – zooms the scanned region (the swept range; the column magnification is not touched)
* wheel – digital zoom of the image itself, about the cursor (down to single pixels; only the
  visible part is drawn); middle drag pans the zoomed image
* right click – :attr:`SEMImageView.contextRequested` (the window's menu)
* Pick mode (:meth:`SEMImageView.start_pick`): a left click emits :attr:`SEMImageView.pointPicked` with the
  field position (µm); the prompt is shown on top of the image and the targets (e.g. a predicted
  mark position) as crosses, optionally a cross at the image centre.  Used by the lithography alignment.

The data bar shows the image magnification (column magnification × full field / scan
width); the inset in the lower-left corner shows the scanned region within the full field.
"""
from __future__ import annotations

import math
import time

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from ..export import to_uint8
from .display import display_magnification, format_length, image_magnification, nice_scale_bar

__all__ = ["SEMImageView", "render_annotated"]

BAR_H = 30


def _pixel_to_field(cfg, col: float, row: float) -> tuple[float, float]:
    pw, ph = cfg.pixel_size_um
    u = -cfg.width_um / 2 + (col + 0.5) * pw
    v = cfg.height / 2 - (row + 0.5) * ph
    c, s = math.cos(cfg.rotation_rad), math.sin(cfg.rotation_rad)
    return (cfg.center_um[0] + c * u - s * v, cfg.center_um[1] + s * u + c * v)


def _field_to_pixel(cfg, x: float, y: float) -> tuple[float, float]:
    """Inverse of :func:`_pixel_to_field`: (col, row) of a field point (may be outside the image)."""
    pw, ph = cfg.pixel_size_um
    dx, dy = x - cfg.center_um[0], y - cfg.center_um[1]
    c, s = math.cos(cfg.rotation_rad), math.sin(cfg.rotation_rad)
    u, v = c * dx + s * dy, -s * dx + c * dy
    return (u + cfg.width_um / 2) / pw - 0.5, (cfg.height / 2 - v) / ph - 0.5


def _draw_measure(p: QtGui.QPainter, a: QtCore.QPointF, b: QtCore.QPointF, label: str) -> None:
    """The measuring line: yellow on a dark outline, end ticks, the length in a box at the middle."""
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    d = b - a
    n = math.hypot(d.x(), d.y())
    tick = QtCore.QPointF(-d.y() / n * 7, d.x() / n * 7) if n > 0 else QtCore.QPointF(0, 7)
    lines = [QtCore.QLineF(a, b), QtCore.QLineF(a - tick, a + tick), QtCore.QLineF(b - tick, b + tick)]
    for pen in (QtGui.QPen(QtGui.QColor(0, 0, 0, 180), 4), QtGui.QPen(QtGui.QColor(255, 220, 0), 2)):
        pen.setCapStyle(QtCore.Qt.FlatCap)
        p.setPen(pen)
        p.drawLines(lines)
    font = QtGui.QFont("Segoe UI", 10, QtGui.QFont.Bold)
    p.setFont(font)
    fm = QtGui.QFontMetrics(font)
    m = (a + b) / 2
    box = QtCore.QRectF(0, 0, fm.horizontalAdvance(label) + 10, fm.height() + 4)
    box.moveCenter(m + QtCore.QPointF(0, -(box.height() / 2 + 6)))
    p.fillRect(box, QtGui.QColor(0, 0, 0, 190))
    p.setPen(QtGui.QColor(255, 220, 0))
    p.drawText(box, QtCore.Qt.AlignCenter, label)
    p.setRenderHint(QtGui.QPainter.Antialiasing, False)


def _draw_data_bar(p: QtGui.QPainter, rect: QtCore.QRectF, frame, info: dict) -> None:
    p.fillRect(rect, QtGui.QColor(0, 0, 0))
    cfg = frame.config if frame is not None else None
    font = QtGui.QFont("Segoe UI", 9)
    font.setStyleHint(QtGui.QFont.SansSerif)
    p.setFont(font)
    p.setPen(QtGui.QColor(235, 235, 235))
    fm = QtGui.QFontMetrics(font)
    y = rect.center().y() + fm.ascent() / 2 - 2
    mag = display_magnification(image_magnification(info.get("column_mag"), info.get("field_um"), cfg.width_um)
                                if cfg else None)
    items = [info.get("kv", "-- kV"), info.get("wd", "WD --"), mag, info.get("detector", "SE")]
    x = rect.left() + 8
    for t in items:
        p.drawText(QtCore.QPointF(x, y), t)
        x += fm.horizontalAdvance(t) + 16
    # scale bar on the right
    if cfg is not None and rect.width() > 200:
        img_w_px = info.get("image_width_px", rect.width())
        um_per_px = cfg.width_um / max(img_w_px, 1)
        L = nice_scale_bar(cfg.width_um, 0.18)
        bar_px = L / um_per_px
        label = format_length(L)
        lw = fm.horizontalAdvance(label)
        right = rect.right() - 10 - fm.horizontalAdvance("0000-00-00 00:00") - 16
        x1 = right
        x0 = x1 - bar_px
        if x0 > x + lw + 10:
            yb = rect.center().y() + 1
            pen = QtGui.QPen(QtGui.QColor(255, 255, 255), 3)
            p.setPen(pen)
            p.drawLine(QtCore.QPointF(x0, yb), QtCore.QPointF(x1, yb))
            pen.setWidth(1)
            p.setPen(pen)
            for k in range(11):  # Hitachi-style tick dots
                xt = x0 + bar_px * k / 10
                p.drawLine(QtCore.QPointF(xt, yb - (5 if k in (0, 10) else 3)), QtCore.QPointF(xt, yb - 1))
            p.drawText(QtCore.QPointF(x0 - lw - 8, y), label)
        p.setPen(QtGui.QColor(200, 200, 200))
        ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(frame.timestamp))
        p.drawText(QtCore.QPointF(rect.right() - 8 - fm.horizontalAdvance(ts), y), ts)


def scan_corners(center_um, width_um: float, height_um: float, rotation_rad: float) -> np.ndarray:
    """Corners (4, 2) of a scan rectangle in field µm."""
    u = np.array([-1, 1, 1, -1]) * width_um / 2
    v = np.array([1, 1, -1, -1]) * height_um / 2
    c, s = math.cos(rotation_rad), math.sin(rotation_rad)
    return np.column_stack([center_um[0] + c * u - s * v, center_um[1] + s * u + c * v])


def _draw_fov_inset(p: QtGui.QPainter, image_rect: QtCore.QRectF, field_um: float, scan) -> None:
    """Lower-left corner of the image: the full field of view and the scanned region in it."""
    size = max(48.0, min(110.0, 0.22 * min(image_rect.width(), image_rect.height())))
    box = QtCore.QRectF(image_rect.left() + 8, image_rect.bottom() - 8 - size, size, size)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.fillRect(box, QtGui.QColor(0, 0, 0, 150))
    p.setPen(QtGui.QPen(QtGui.QColor(200, 200, 200, 220), 1))
    p.drawRect(box)
    center, w, h, rot = scan
    pts = scan_corners(center, w, h, rot)
    poly = QtGui.QPolygonF([QtCore.QPointF(box.left() + (x / field_um + 0.5) * size,
                                           box.top() + (0.5 - y / field_um) * size) for x, y in pts])
    p.setBrush(QtGui.QColor(255, 210, 0, 70))
    p.setPen(QtGui.QPen(QtGui.QColor(255, 210, 0), 1.5))
    p.drawPolygon(poly)
    p.setBrush(QtCore.Qt.NoBrush)
    p.setRenderHint(QtGui.QPainter.Antialiasing, False)


def render_annotated(frame, levels, info: dict | None = None) -> QtGui.QImage:
    """Full-resolution image with the data bar burned in (for 'Save with data bar')."""
    u8 = to_uint8(frame.image, levels)
    h, w = u8.shape
    img = QtGui.QImage(u8.data, w, h, w, QtGui.QImage.Format_Grayscale8).copy()
    bar = max(BAR_H, h // 24)
    out = QtGui.QImage(w, h + bar, QtGui.QImage.Format_RGB32)
    out.fill(QtGui.QColor(0, 0, 0))
    p = QtGui.QPainter(out)
    p.drawImage(0, 0, img)
    inf = dict(info or {})
    inf["image_width_px"] = w
    _draw_data_bar(p, QtCore.QRectF(0, h, w, bar), frame, inf)
    p.end()
    return out


#: the centring pick's crosshair: open this far (px) each side of the image centre
PICK_CROSS_GAP = 6.0

class SEMImageView(QtWidgets.QWidget):
    centerRequested = QtCore.Signal(float, float)  # absolute beam shift target (µm)
    contextRequested = QtCore.Signal(object, object)  # right click: (x_um, y_um) or None, global QPoint
    shiftDragged = QtCore.Signal(float, float)  # incremental beam shift (µm)
    zoomSteps = QtCore.Signal(int)  # wheel notches: + zoom in, − zoom out (the scan range, not the column)
    pointerMoved = QtCore.Signal(object)  # (x_um, y_um) or None
    measureChanged = QtCore.Signal(object)  # the measuring line ((x0, y0), (x1, y1)) in field µm, or None
    pointPicked = QtCore.Signal(float, float)  # pick mode: the clicked field position (µm)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 380)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CrossCursor)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setAttribute(QtCore.Qt.WA_OpaquePaintEvent)
        self._qimg: QtGui.QImage | None = None
        self._u8 = None
        self._frame = None
        self.info: dict = {}
        self.show_scan_line = True
        self.show_crosshair = False
        self.show_fov_inset = True
        self._dz = 1.0  # digital zoom (1: the image fits the view)
        self._dz_c = (0.5, 0.5)  # image fraction at the view centre
        self._dpan = None  # middle-drag start
        self._line = None  # measuring line: [(x0, y0), (x1, y1)] in field µm
        self._drawing = False
        self._drag = None
        self._paint_ms = 0.0
        self._pick_prompt: str | None = None  # pick mode on when not None
        self._pick_targets: list = []  # crosses (field µm)
        self._pick_centre_cross = False  # a cross at the image centre (centring pick)
        self.marks: list = []  # (x, y field µm, label): yellow rings with a label (e.g. the Faraday cup found)
        #: Corrected View: a 2×2 map of the field (µm) to the shown coordinates (e.g. the chip's or the
        #: stage's), about the scan centre – the image drawn through it and cropped to the largest
        #: rectangle inside; None: the image as scanned
        self.correction = None

    # ---------------------------------------------------------------- data
    def set_frame(self, frame, levels) -> None:
        self._frame = frame
        self._u8 = np.ascontiguousarray(to_uint8(frame.image, levels))
        h, w = self._u8.shape
        self._qimg = QtGui.QImage(self._u8.data, w, h, w, QtGui.QImage.Format_Grayscale8)
        self.update()

    def frame(self):
        return self._frame

    def clear(self) -> None:
        self._frame = self._qimg = self._u8 = None
        self.update()

    # ------------------------------------------------------------- measure
    def measure_line(self):
        """((x0, y0), (x1, y1)) in field µm, or None."""
        return None if self._line is None else (tuple(self._line[0]), tuple(self._line[1]))

    def measure_length_um(self) -> float | None:
        if self._line is None:
            return None
        (x0, y0), (x1, y1) = self._line
        return math.hypot(x1 - x0, y1 - y0)

    def set_measure_line(self, a, b) -> None:
        self._line = [tuple(map(float, a)), tuple(map(float, b))]
        self.update()
        self.measureChanged.emit(self.measure_line())

    def clear_measure(self) -> None:
        if self._line is not None:
            self._line = None
            self.update()
            self.measureChanged.emit(None)

    def scale_measure(self, r: float) -> None:
        """All field µm changed by *r* (a new field calibration): keep the line on the same feature."""
        if self._line is not None:
            self.set_measure_line(*[(x * r, y * r) for x, y in self._line])

    # ---------------------------------------------------------------- pick
    @property
    def pick_mode(self) -> bool:
        return self._pick_prompt is not None

    def start_pick(self, prompt: str, targets=(), centre_cross: bool = False) -> None:
        """Pick mode: a left click emits :attr:`pointPicked` (beam shift by drag is off); *targets*
        are drawn as magenta crosses, *centre_cross* draws a green cross at the image centre."""
        self._pick_prompt = str(prompt)
        self._pick_targets = [tuple(map(float, t)) for t in targets]
        self._pick_centre_cross = bool(centre_cross)
        self.setCursor(QtCore.Qt.CrossCursor)
        self.update()

    def set_marks(self, marks) -> None:
        """Rings at (x, y, label) field µm (e.g. the Faraday cup's centre found); [] clears them."""
        self.marks = [(float(m[0]), float(m[1]), str(m[2]) if len(m) > 2 else "") for m in (marks or [])]
        self.update()

    def stop_pick(self) -> None:
        self._pick_prompt = None
        self._pick_targets = []
        self._pick_centre_cross = False
        self.setCursor(QtCore.Qt.CrossCursor)
        self.update()

    def _widget_point(self, x: float, y: float) -> QtCore.QPointF:
        cfg, r = self._frame.config, self.image_rect()
        col, row = _field_to_pixel(cfg, x, y)
        pt = QtCore.QPointF(r.left() + (col + 0.5) / cfg.nx * r.width(), r.top() + (row + 0.5) / cfg.ny * r.height())
        d = self.display_transform()
        return pt if d is None else d.map(pt)

    def display_transform(self) -> QtGui.QTransform | None:
        """Corrected View: the widget map from the image as scanned to the image shown (None: off).
        The field's linear map *correction* in widget pixels, about the image centre, enlarged so the
        largest centred rectangle of the image's shape inside the turned image fills the image rect."""
        t = self.correction
        f = self._frame
        if t is None or f is None or self._qimg is None:
            return None
        cfg, r = f.config, self.image_rect()
        pw, ph = cfg.pixel_size_um
        if r.width() <= 0 or r.height() <= 0 or pw <= 0 or ph <= 0:
            return None
        c, s = math.cos(cfg.rotation_rad), math.sin(cfg.rotation_rad)
        # field µm (about the scan centre) → widget px: rotate by −rotation, px per µm, y down
        w = np.diag([r.width() / (cfg.nx * pw), -r.height() / (cfg.ny * ph)]) @ np.array([[c, s], [-s, c]])
        a = w @ np.asarray(t, float).reshape(2, 2) @ np.linalg.inv(w)
        # the largest centred rectangle (the image rect × k) inside the turned image rect
        hw, hh = r.width() / 2.0, r.height() / 2.0
        corners = np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]]) @ a.T
        k = np.inf
        for i in range(4):
            p0, p1 = corners[i], corners[(i + 1) % 4]
            n = np.array([p1[1] - p0[1], -(p1[0] - p0[0])])
            d = float(n @ p0)
            if d < 0:  # the outward normal
                n, d = -n, -d
            k = min(k, d / (abs(n[0]) * hw + abs(n[1]) * hh))
        if not np.isfinite(k) or k <= 0:
            return None
        m = a / k
        cx, cy = r.center().x(), r.center().y()
        return QtGui.QTransform(m[0, 0], m[1, 0], m[0, 1], m[1, 1],
                                cx - m[0, 0] * cx - m[0, 1] * cy, cy - m[1, 0] * cx - m[1, 1] * cy)

    def display_scale(self) -> float:
        """Shown px per scanned px (Corrected View: the enlargement of the crop; else 1)."""
        d = self.display_transform()
        return 1.0 if d is None else math.sqrt(abs(d.determinant()))

    # ------------------------------------------------------------ geometry
    def _area(self) -> QtCore.QRectF:
        return QtCore.QRectF(0, 0, self.width(), self.height() - BAR_H)

    def image_rect(self) -> QtCore.QRectF:
        """Where the whole image is drawn (widget px): fitted, times the digital zoom; may reach
        beyond the view when zoomed in."""
        area = self._area()
        if self._qimg is None:
            return area
        iw, ih = self._qimg.width(), self._qimg.height()
        s = min(area.width() / iw, area.height() / ih) * self._dz
        w, h = iw * s, ih * s
        fx, fy = self._dz_c
        left = area.center().x() - fx * w
        top = area.center().y() - fy * h
        if w >= area.width():
            left = min(area.left(), max(area.right() - w, left))
        else:
            left = area.center().x() - w / 2
        if h >= area.height():
            top = min(area.top(), max(area.bottom() - h, top))
        else:
            top = area.center().y() - h / 2
        return QtCore.QRectF(left, top, w, h)

    def visible_rect(self) -> QtCore.QRectF:
        """The part of the view the image covers."""
        return self.image_rect().intersected(self._area())

    @property
    def digital_zoom(self) -> float:
        return self._dz

    def _max_zoom(self) -> float:
        if self._qimg is None:
            return 1.0
        area = self._area()
        s0 = min(area.width() / self._qimg.width(), area.height() / self._qimg.height())
        return max(1.0, 32.0 / max(s0, 1e-9))  # up to 32 screen px per image pixel

    def set_digital_zoom(self, z: float, anchor: QtCore.QPointF | None = None) -> None:
        """Digital zoom *z* (≥ 1), keeping the image point under *anchor* (widget px) in place."""
        z = min(max(1.0, float(z)), self._max_zoom())
        if self._qimg is None:
            self._dz = z
            return
        r = self.image_rect()
        area = self._area()
        anchor = anchor if anchor is not None else area.center()
        fx = (anchor.x() - r.left()) / r.width()
        fy = (anchor.y() - r.top()) / r.height()
        self._dz = z
        r2 = self.image_rect()
        self._dz_c = (fx + (area.center().x() - anchor.x()) / r2.width(),
                      fy + (area.center().y() - anchor.y()) / r2.height())
        self._clamp_dz_centre()
        self.update()

    def reset_digital_zoom(self) -> None:
        self._dz, self._dz_c = 1.0, (0.5, 0.5)
        self.update()

    def _clamp_dz_centre(self) -> None:
        r, area = self.image_rect(), self._area()
        # the stored centre = what image_rect actually shows (after its edge clamp)
        self._dz_c = ((area.center().x() - r.left()) / r.width(), (area.center().y() - r.top()) / r.height())

    def _to_pixel(self, pos: QtCore.QPointF):
        if self._qimg is None:
            return None
        r = self.image_rect()
        if not self._area().contains(pos) or not r.contains(pos):
            return None
        d = self.display_transform()
        if d is not None:
            pos = d.inverted()[0].map(pos)
            if not r.contains(pos):
                return None
        col = (pos.x() - r.left()) / r.width() * self._qimg.width() - 0.5
        row = (pos.y() - r.top()) / r.height() * self._qimg.height() - 0.5
        return col, row

    # --------------------------------------------------------------- paint
    def paintEvent(self, ev):  # noqa: N802
        t0 = time.perf_counter()
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor(16, 16, 18))
        r = self.image_rect()
        vis = r.intersected(self._area())
        disp = self.display_transform()
        if self._qimg is not None:
            down = r.width() < self._qimg.width()
            p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, down or disp is not None)
            if disp is not None and not vis.isEmpty():  # Corrected View: turned, cropped to the image rect
                p.save()
                p.setClipRect(vis)
                p.setTransform(disp)
                p.drawImage(r, self._qimg)
                p.restore()
            elif not vis.isEmpty():  # only the visible part of the image (a 5000² capture zoomed in)
                sx, sy = self._qimg.width() / r.width(), self._qimg.height() / r.height()
                src = QtCore.QRectF((vis.left() - r.left()) * sx, (vis.top() - r.top()) * sy,
                                    vis.width() * sx, vis.height() * sy)
                p.save()
                p.setClipRect(vis)
                if down:
                    p.drawImage(vis, self._qimg, src)
                else:  # whole pixels: the pixels themselves, edges included
                    i0, j0 = max(0, int(src.left())), max(0, int(src.top()))
                    i1 = min(self._qimg.width(), int(np.ceil(src.right())))
                    j1 = min(self._qimg.height(), int(np.ceil(src.bottom())))
                    tgt = QtCore.QRectF(r.left() + i0 / sx, r.top() + j0 / sy, (i1 - i0) / sx, (j1 - j0) / sy)
                    p.drawImage(tgt, self._qimg, QtCore.QRectF(i0, j0, i1 - i0, j1 - j0))
                p.restore()
            p.save()
            p.setClipRect(vis)
            f = self._frame
            if self.show_scan_line and f is not None and not f.complete and f.scan_row is not None:
                y = r.top() + (f.scan_row + 1) / f.config.ny * r.height()
                p.setPen(QtGui.QPen(QtGui.QColor(255, 210, 0, 200), 1))
                a, b = QtCore.QPointF(r.left(), y), QtCore.QPointF(r.right(), y)
                if disp is not None:
                    a, b = disp.map(a), disp.map(b)
                p.drawLine(a, b)
            if self.show_crosshair:
                # solid, with a dark outline so it reads on bright and dark specimens alike
                c = r.center()
                arm = max(40.0, 0.08 * min(r.width(), r.height()))
                lines = (QtCore.QLineF(c.x() - arm, c.y(), c.x() + arm, c.y()),
                         QtCore.QLineF(c.x(), c.y() - arm, c.x(), c.y() + arm))
                for pen in (QtGui.QPen(QtGui.QColor(0, 0, 0, 170), 4),
                            QtGui.QPen(QtGui.QColor(0, 230, 255, 235), 2)):
                    pen.setCapStyle(QtCore.Qt.FlatCap)
                    p.setPen(pen)
                    p.drawLines(lines)
            if self._line is not None and f is not None:
                p.save()
                p.setClipRect(r)
                _draw_measure(p, self._widget_point(*self._line[0]), self._widget_point(*self._line[1]),
                              format_length(self.measure_length_um(), 4))
                p.restore()
            field, scan = self.info.get("field_um"), self.info.get("scan")
            p.restore()
            if self.show_fov_inset and field and scan is not None:
                _draw_fov_inset(p, vis, float(field), scan)
            if self._dz > 1.0 + 1e-9:
                p.setPen(QtGui.QColor(255, 220, 120))
                p.drawText(vis.adjusted(6, 4, -6, -4), QtCore.Qt.AlignRight | QtCore.Qt.AlignTop,
                           f"digital zoom ×{self._dz:.3g}")
            if self._pick_targets and f is not None:
                p.save()
                p.setClipRect(r)
                for t in self._pick_targets:
                    c = self._widget_point(*t)
                    for pen in (QtGui.QPen(QtGui.QColor(0, 0, 0, 170), 4), QtGui.QPen(QtGui.QColor(255, 80, 200), 2)):
                        p.setPen(pen)
                        p.drawLine(QtCore.QPointF(c.x() - 14, c.y()), QtCore.QPointF(c.x() - 4, c.y()))
                        p.drawLine(QtCore.QPointF(c.x() + 4, c.y()), QtCore.QPointF(c.x() + 14, c.y()))
                        p.drawLine(QtCore.QPointF(c.x(), c.y() - 14), QtCore.QPointF(c.x(), c.y() - 4))
                        p.drawLine(QtCore.QPointF(c.x(), c.y() + 4), QtCore.QPointF(c.x(), c.y() + 14))
                p.restore()
            if self.marks and f is not None:
                p.save()
                p.setClipRect(r)
                for x, y, label in self.marks:
                    c = self._widget_point(x, y)
                    for pen in (QtGui.QPen(QtGui.QColor(0, 0, 0, 170), 4), QtGui.QPen(QtGui.QColor(255, 220, 40), 2)):
                        p.setPen(pen)
                        p.drawEllipse(c, 12.0, 12.0)
                        p.drawLine(QtCore.QPointF(c.x() - 5, c.y()), QtCore.QPointF(c.x() + 5, c.y()))
                        p.drawLine(QtCore.QPointF(c.x(), c.y() - 5), QtCore.QPointF(c.x(), c.y() + 5))
                    if label:
                        p.drawText(QtCore.QPointF(c.x() + 15, c.y() - 15), label)
                p.restore()
            if self._pick_centre_cross and f is not None:  # the image centre: where the mark goes
                # a crosshair across the whole image, open at the centre so the mark shows there
                c, g = r.center(), PICK_CROSS_GAP
                p.save()
                p.setClipRect(r)
                for pen in (QtGui.QPen(QtGui.QColor(0, 0, 0, 170), 4), QtGui.QPen(QtGui.QColor(80, 255, 120), 2)):
                    pen.setCapStyle(QtCore.Qt.FlatCap)
                    p.setPen(pen)
                    p.drawLine(QtCore.QPointF(r.left(), c.y()), QtCore.QPointF(c.x() - g, c.y()))
                    p.drawLine(QtCore.QPointF(c.x() + g, c.y()), QtCore.QPointF(r.right(), c.y()))
                    p.drawLine(QtCore.QPointF(c.x(), r.top()), QtCore.QPointF(c.x(), c.y() - g))
                    p.drawLine(QtCore.QPointF(c.x(), c.y() + g), QtCore.QPointF(c.x(), r.bottom()))
                p.restore()
        else:
            p.setPen(QtGui.QColor(120, 120, 120))
            p.drawText(self.rect().adjusted(0, 0, 0, -BAR_H), QtCore.Qt.AlignCenter,
                       "No image – press Run" if self._pick_prompt is None else "Press Single or Loop to see the mark")
        if self._pick_prompt is not None:
            font = QtGui.QFont("Segoe UI", 11, QtGui.QFont.Bold)
            p.setFont(font)
            box = QtCore.QRectF(8, 8, self.width() - 16, QtGui.QFontMetrics(font).height() * 2 + 12)
            p.fillRect(box, QtGui.QColor(120, 20, 90, 215))
            p.setPen(QtGui.QColor(255, 255, 255))
            p.drawText(box.adjusted(8, 4, -8, -4), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter | QtCore.Qt.TextWordWrap,
                       self._pick_prompt)
        info = dict(self.info)
        info["image_width_px"] = r.width() * (self.display_scale() if disp is not None else 1.0)
        bar = QtCore.QRectF(0, self.height() - BAR_H, self.width(), BAR_H)
        if self._frame is not None:
            # the data bar spans the (visible) image width, like on the SEM screen
            bar = QtCore.QRectF(vis.left(), self.height() - BAR_H, vis.width(), BAR_H)
        _draw_data_bar(p, bar, self._frame, info)
        p.end()
        self._paint_ms = (time.perf_counter() - t0) * 1e3

    # --------------------------------------------------------------- mouse
    def _field_at(self, pos):
        px = self._to_pixel(pos)
        return None if px is None or self._frame is None else _pixel_to_field(self._frame.config, *px)

    def mousePressEvent(self, ev):  # noqa: N802
        btn, shift = ev.button(), bool(ev.modifiers() & QtCore.Qt.ShiftModifier)
        if btn == QtCore.Qt.RightButton:
            self.contextRequested.emit(self._field_at(ev.position()), ev.globalPosition().toPoint())
            return
        if btn == QtCore.Qt.MiddleButton:
            if self._qimg is not None and self._dz > 1.0:
                self._dpan = ev.position()
                self.setCursor(QtCore.Qt.ClosedHandCursor)
            return
        if btn != QtCore.Qt.LeftButton or self._frame is None:
            return
        if shift:  # pan the scanned region (beam shift)
            self._drag = ev.position()
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            return
        if self._pick_prompt is not None:
            xy = self._field_at(ev.position())
            if xy is not None:
                self.pointPicked.emit(*xy)
            return
        xy = self._field_at(ev.position())
        if xy is not None:
            self._drawing = True
            self.set_measure_line(xy, xy)

    def mouseMoveEvent(self, ev):  # noqa: N802
        f = self._frame
        if self._drawing and f is not None:
            r = self.visible_rect()
            pos = QtCore.QPointF(min(max(ev.position().x(), r.left()), r.right() - 1e-6),
                                 min(max(ev.position().y(), r.top()), r.bottom() - 1e-6))
            xy = self._field_at(pos)
            if xy is not None:
                self.set_measure_line(self._line[0], xy)
        elif self._drag is not None and f is not None:
            d = ev.position() - self._drag
            r = self.image_rect()
            disp = self.display_transform()
            if disp is not None:  # the drag in the image as scanned
                inv = disp.inverted()[0]
                d = inv.map(ev.position()) - inv.map(self._drag)
            if r.width() > 0 and (abs(d.x()) + abs(d.y())) >= 3:
                cfg = f.config
                um_x = -d.x() / r.width() * cfg.width_um
                um_y = d.y() / r.height() * cfg.height
                c, s = math.cos(cfg.rotation_rad), math.sin(cfg.rotation_rad)
                self.shiftDragged.emit(c * um_x - s * um_y, s * um_x + c * um_y)
                self._drag = ev.position()
        elif self._dpan is not None and self._qimg is not None:
            d = ev.position() - self._dpan
            r = self.image_rect()
            self._dz_c = (self._dz_c[0] - d.x() / r.width(), self._dz_c[1] - d.y() / r.height())
            self._clamp_dz_centre()
            self._dpan = ev.position()
            self.update()
        self.pointerMoved.emit(self._field_at(ev.position()))

    def mouseReleaseEvent(self, ev):  # noqa: N802
        if self._drawing:
            self._drawing = False
            if (self.measure_length_um() or 0.0) <= 0.0:
                self.clear_measure()  # a click without a drag
            return
        self._drag = None
        self._dpan = None
        self.setCursor(QtCore.Qt.CrossCursor)

    def wheelEvent(self, ev):  # noqa: N802
        a = ev.angleDelta()
        delta = a.y() or a.x()  # with Shift some platforms report the wheel as horizontal
        steps = int(round(delta / 120))
        if not steps:
            return
        if ev.modifiers() & QtCore.Qt.ShiftModifier:
            self.zoomSteps.emit(steps)  # the scanned region
        else:
            self.set_digital_zoom(self._dz * (2 ** (steps / 3)), ev.position())  # three notches: ×2

    def leaveEvent(self, ev):  # noqa: N802
        self.pointerMoved.emit(None)
