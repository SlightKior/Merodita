"""Independent preview and portable Beaute preset editor."""
from dataclasses import asdict, replace
import json
from zipfile import BadZipFile
from pathlib import Path

from PySide6.QtCore import Qt, QSettings, QTemporaryDir, QTimer, QSaveFile, QIODevice, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFontComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget,
)
from ..lyrics import ResolvedLyrics, parse_lyrics
from .lyrics_view import LyricsView
from .theme import style_combo_popup
from .theme_pack import PAGES, load_profiles, read_pack, write_pack
from .wallpaper import Appearance, Wallpaper, PALETTES, MODES, MEDIA, ANIMATED


class Preview(Wallpaper):
    crop = Signal(int, int, int)
    dropped = Signal(str)

    def __init__(self, cover):
        super().__init__()
        self.playing = True
        self.setMinimumSize(270, 220)
        self.setAcceptDrops(True)
        self.drag = None
        self.configure(self.options, cover)
        self.artwork = cover
        self.lyrics = None
        self.set_layout("standard")
        self.sample = QTimer(self)
        self.sample.setInterval(2100)
        self.sample.timeout.connect(self.next_line)

    def set_layout(self, key):
        mode = key if key in ("listening", "compact", "immersive") else "standard"
        if self.lyrics is not None:
            if self.lyrics.property("presentation") == mode:
                return
            self.lyrics.hide()
            self.lyrics.deleteLater()
        self.lyrics = LyricsView(self, presentation=mode)
        self.lyrics.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.lyrics.return_button.hide()
        raw = "[00:00]光落在窗边\n[00:02]云影掠过湖面\n[00:04]回声绕过了山间\n[00:06]风停在指尖"
        self.lyrics.set_content(ResolvedLyrics(raw=raw, document=parse_lyrics(raw)),
                                title="Beaute", artist="Merodita", track_id=0)
        self.lyrics._cover = self.artwork
        self.lyrics.setGeometry(self.rect())
        self.lyrics.show()

    def next_line(self):
        self.lyrics.set_position(((self.lyrics._current_index + 1) % 4) * 2000)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.lyrics.setGeometry(self.rect())

    def showEvent(self, event):
        super().showEvent(event)
        self.sample.start()

    def hideEvent(self, event):
        self.sample.stop()
        super().hideEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and event.mimeData().urls()[0].isLocalFile():
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.dropped.emit(event.mimeData().urls()[0].toLocalFile())
        event.acceptProposedAction()

    def mousePressEvent(self, event):
        self.drag = event.position(), self.options

    def mouseMoveEvent(self, event):
        if self.drag and event.buttons() & Qt.LeftButton:
            origin, opt = self.drag
            self.adjust_crop(opt, opt.zoom, event.position() - origin)

    def wheelEvent(self, event):
        zoom = max(100, min(400, self.options.zoom + round(event.angleDelta().y()/12)))
        self.adjust_crop(self.options, zoom, event.position() * (1 - zoom/self.options.zoom))

    def adjust_crop(self, opt, zoom, delta):
        image = self.source
        if image.isNull() or opt.mode not in MEDIA:
            return
        scale = (min if opt.fit else max)(self.width()/image.width(), self.height()/image.height())
        def anchor(view, source, value, move):
            extent = view - source * scale * zoom/100
            old = (view - source * scale * opt.zoom/100) * value/100
            pos = old * zoom/opt.zoom + move
            return max(0, min(100, round(100 * pos/extent))) if abs(extent) > 1 else 50
        self.crop.emit(zoom, anchor(self.width(), image.width(), opt.x, delta.x()),
                       anchor(self.height(), image.height(), opt.y, delta.y()))


class AppearanceEditor(QWidget):
    def __init__(self, paths, cover):
        super().__init__()
        settings = QSettings(str(paths.settings_path), QSettings.IniFormat)
        self.profiles = load_profiles(settings)
        self.options = self.profiles["default"]
        self.theme_root = paths.root / "themes"
        self.imports = []
        self.preview = Preview(cover)
        self.preview.crop.connect(self.crop)
        self.preview.dropped.connect(self.open_path)
        self.fields = {}
        self.readouts = {}
        self.slider_rows = {}
        root = QHBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(24)
        scroll = QScrollArea()
        scroll.setObjectName("LyricsSettingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(316)
        scroll.setMaximumWidth(390)
        panel = QWidget()
        panel.setObjectName("LyricsSettingsPanel")
        scroll.setWidget(panel)
        root.addWidget(scroll)
        self.form = QFormLayout(panel)
        self.form.setVerticalSpacing(10)
        self.scope = QComboBox()
        for key, label in PAGES.items():
            self.scope.addItem(label, key)
        style_combo_popup(self.scope)
        self.form.addRow("应用页面", self.scope)
        self.inherit = QCheckBox("跟随全局默认")
        self.form.addRow(self.inherit)
        self.scope.currentIndexChanged.connect(self.select_page)
        self.inherit.clicked.connect(self.toggle_inherit)
        self.combo("mode", "背景", MODES)
        self.combo("palette", "色彩预设", {name: name for name in PALETTES})
        self.browse = QPushButton("选择本地文件")
        self.browse.clicked.connect(self.browse_file)
        self.form.addRow("壁纸文件", self.browse)
        self.check("fit", "保留完整构图")
        self.slider("zoom", "缩放", 100, 400)
        self.slider("blur", "柔化", 0, 100)
        self.slider("brightness", "图片亮度", 40, 160)
        self.slider("saturation", "图片饱和度", 0, 180)
        self.check("contrast", "自动保护文字对比度")
        self.slider("veil", "背景遮罩", 15, 95)
        self.slider("panels", "面板不透明度", 35, 100)
        self.combo("fps", "动态帧率", {n: f"{n} FPS" for n in (15, 24, 30, 60)})
        self.slider("speed", "动态速度", 25, 200)
        self.check("pause", "暂停音乐时冻结壁纸")
        self.combo("motion", "歌词滚动", {"soft": "柔顺", "lively": "灵动", "simple": "简洁"})
        self.combo("align", "歌词对齐", {"auto": "自动", "left": "左对齐", "center": "居中", "right": "右对齐"})
        self.font = QFontComboBox()
        self.font.setMinimumWidth(80)
        self.font.setEditable(False)
        self.font.setPlaceholderText("跟随界面")
        self.font.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.font.setMinimumContentsLength(6)
        self.font.currentFontChanged.connect(lambda font: self.change("font", font.family()))
        self.form.addRow("歌词字体", self.font)
        self.slider("weight", "当前句字重", 400, 750)
        self.slider("size", "歌词字号", 70, 150)
        self.slider("spacing", "歌词行距", 50, 180)
        self.slider("dim", "相邻歌词亮度", 45, 150)
        self.slider("translation", "译文字号比例", 45, 100)
        self.slider("anchor", "当前行位置", 30, 70)
        self.slider("pace", "滚动速度", 60, 160)
        self.check("reflection", "聆听与沉浸显示封面倒影")
        self.check("auto_dim", "播放时自动淡化沉浸控制栏")
        self.check("waveform", "聆听与沉浸显示歌曲波形")
        self.check("spectrum", "聆听与沉浸显示实时频谱")
        right = QVBoxLayout()
        root.addLayout(right, 1)
        swatches = QHBoxLayout()
        self.swatches = {}
        for name, colors in PALETTES.items():
            button = QPushButton()
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setFixedSize(34, 34)
            button.setCursor(Qt.PointingHandCursor)
            button.setCheckable(True)
            button.setStyleSheet(
                "QPushButton {padding:0; min-height:30px; max-height:30px; border-radius:17px; border:2px solid transparent;"
                f"background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 {colors[0]},"
                f"stop:0.55 {colors[1]},stop:1 {colors[2]});}}"
                "QPushButton:checked {border:2px solid #6797ea;}"
                "QPushButton:hover {border:2px solid #96c5ff;}"
            )
            button.clicked.connect(lambda checked, key=name: self.set_options(
                replace(self.options, mode="flow", palette=key)
            ))
            self.swatches[name] = button
            swatches.addWidget(button)
        swatches.addStretch()
        right.addLayout(swatches)
        right.addWidget(self.preview, 1)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        right.addWidget(self.hint)
        buttons = QHBoxLayout()
        right.addLayout(buttons)
        for label, action in (("恢复默认", lambda: self.set_options(Appearance())),
                              ("导入预设", self.load_preset), ("保存预设", self.save_preset)):
            button = QPushButton(label)
            button.clicked.connect(action)
            buttons.addWidget(button)
        packs = QHBoxLayout()
        right.addLayout(packs)
        for label, action in (("导入主题包", self.import_pack), ("导出主题包（含壁纸）", self.export_pack)):
            button = QPushButton(label)
            button.clicked.connect(action)
            packs.addWidget(button)
        self.select_page()

    def select_page(self):
        key = self.scope.currentData()
        self.preview.set_layout(key)
        self.form.setRowVisible(self.fields["auto_dim"], key in ("default", "immersive"))
        for name in ("reflection", "spectrum"):
            self.form.setRowVisible(self.fields[name], key in ("default", "listening", "immersive"))
        self.form.setRowVisible(self.inherit, key != "default")
        self.inherit.setChecked(key not in self.profiles)
        self.set_options(self.profiles.get(key, self.profiles["default"]), editing=False)

    def toggle_inherit(self, checked):
        key = self.scope.currentData()
        if checked:
            self.profiles.pop(key, None)
        else:
            self.profiles[key] = self.options
        self.select_page()

    def export_pack(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出全部页面和壁纸", "Beaute.merodita", "Merodita (*.merodita)")
        if not path:
            return
        try:
            write_pack(path, self.profiles)
            self.hint.setText(f"已导出主题包 · {Path(path).name}")
        except (OSError, ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "导出失败", str(error))

    def import_pack(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入主题包", "", "Merodita (*.merodita)")
        if not path:
            return
        try:
            self.theme_root.mkdir(parents=True, exist_ok=True)
            staging = QTemporaryDir(str(self.theme_root / "Beaute-XXXXXX"))
            if not staging.isValid():
                raise OSError(staging.errorString())
            profiles = read_pack(path, staging.path())
        except (OSError, ValueError, RuntimeError, BadZipFile, EOFError) as error:
            QMessageBox.warning(self, "无法导入主题包", str(error))
            return
        self.imports.append(staging)
        self.profiles = profiles
        if self.scope.currentIndex() == 0:
            self.select_page()
        else:
            self.scope.setCurrentIndex(0)
        if not self.preview.error:
            self.hint.setText(f"已预览 {len(profiles)} 项页面配置，点击应用保存")

    def finish(self, *, apply=False):
        self.preview.release()
        self.preview.sample.stop()
        for staging in self.imports:
            if apply and any(Path(opt.path).parent == Path(staging.path())
                             for opt in self.profiles.values()):
                staging.setAutoRemove(False)
            else:
                staging.remove()
        self.imports.clear()

    def combo(self, key, label, choices):
        combo = QComboBox()
        for value, name in choices.items():
            combo.addItem(name, value)
        style_combo_popup(combo)
        combo.currentIndexChanged.connect(lambda: self.change(key, combo.currentData()))
        self.fields[key] = combo
        self.form.addRow(label, combo)

    def check(self, key, label):
        box = QCheckBox(label)
        box.toggled.connect(lambda value: self.change(key, value))
        self.fields[key] = box
        self.form.addRow(box)

    def slider(self, key, label, low, high):
        slider = QSlider(Qt.Horizontal)
        slider.setRange(low, high)
        slider.setAccessibleName(label)
        slider.valueChanged.connect(lambda value: self.change(key, value))
        self.fields[key] = slider
        row = QHBoxLayout()
        row.addWidget(slider, 1)
        value = QLabel()
        value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        value.setMinimumWidth(50)
        self.readouts[key] = value
        row.addWidget(value)
        self.form.addRow(label, row)
        self.slider_rows[key] = row

    def crop(self, zoom, x, y):
        self.set_options(replace(self.options, zoom=zoom, x=x, y=y))

    def change(self, key, value):
        self.set_options(replace(self.options, **{key: value}))

    def set_options(self, opt, *, editing=True):
        if editing:
            self.profiles[self.scope.currentData()] = opt
            self.inherit.setChecked(False)
        self.options = opt
        if self.font.currentText() != opt.font or not opt.font:
            self.font.blockSignals(True)
            self.font.setCurrentIndex(self.font.findText(opt.font) if opt.font else -1)
            self.font.blockSignals(False)
        for key, control in self.fields.items():
            value = getattr(opt, key)
            control.blockSignals(True)
            if isinstance(control, QComboBox):
                control.setCurrentIndex(control.findData(value))
            elif isinstance(control, QCheckBox):
                control.setChecked(value)
            else:
                control.setValue(value)
                text = str(value) if key == "weight" else f"{value}%"
                control.setToolTip(text)
                self.readouts[key].setText(text)
            control.blockSignals(False)
        for name, button in self.swatches.items():
            button.setChecked(opt.mode == "flow" and opt.palette == name)
        media = opt.mode in MEDIA
        self.form.setRowVisible(self.browse, media)
        for key in ("brightness", "saturation"):
            self.form.setRowVisible(self.slider_rows.get(key, self.fields[key]), opt.mode == "image")
        for key in ("zoom", "fit", "blur"):
            self.form.setRowVisible(self.slider_rows.get(key, self.fields[key]), media)
        for key in ("fps", "speed", "pause"):
            self.form.setRowVisible(self.slider_rows.get(key, self.fields[key]), opt.mode in ANIMATED)
        self.form.setRowVisible(self.fields["palette"], opt.mode == "flow")
        show_progress = self.scope.currentData() in ("default", "listening", "immersive")
        self.form.setRowVisible(self.fields["waveform"], show_progress and not opt.spectrum)
        self.preview.configure(opt)
        preview_size = round(opt.size * 0.72) if self.scope.currentData() in ("listening", "immersive") else opt.size
        self.preview.lyrics.apply_appearance(replace(opt, size=preview_size))
        self.hint.setText(self.preview.error or
                          (f"{Path(opt.path).name}   ·   拖动构图，滚轮缩放" if media
                           else "凭栏静听滔滔水 · 内置动态背景" if opt.mode == "river"
                           else "拖入本地图片或视频试用壁纸"))

    def browse_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择壁纸", "",
                    "图片和视频 (*.png *.jpg *.jpeg *.bmp *.webp *.gif *.mp4 *.webm *.mov *.mkv)")
        if path:
            self.open_path(path)

    def open_path(self, path):
        suffix = Path(path).suffix.lower()
        mode = "image"
        if suffix in (".mp4", ".webm", ".mov", ".mkv"):
            mode = "video"
        elif suffix in (".gif", ".webp"):
            from PySide6.QtGui import QImageReader
            if QImageReader(path).supportsAnimation():
                mode = "movie"
        self.set_options(replace(self.options, mode=mode, path=path, zoom=100, x=50, y=50))

    def save_preset(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存预设（媒体使用本地路径）", "Beaute.json", "Beaute (*.json)")
        if not path:
            return
        payload = asdict(self.options)
        if self.options.mode not in MEDIA:
            payload["path"] = ""
        data = json.dumps({"version": 1, "appearance": payload}, ensure_ascii=False, indent=2).encode()
        output = QSaveFile(path)
        if not output.open(QIODevice.WriteOnly) or output.write(data) != len(data) or not output.commit():
            QMessageBox.warning(self, "保存失败", output.errorString())

    def load_preset(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入预设", "", "Beaute (*.json)")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("appearance"), dict):
                raise ValueError("无法识别此预设版本")
            self.set_options(Appearance.parse(data["appearance"]))
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "无法导入", str(error))
