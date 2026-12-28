"""Portable Beaute profiles. Media is staged locally until settings are applied."""
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from .wallpaper import Appearance, MEDIA, MODES

PAGES = {
    "default": "全局默认", "player": "专业试听", "listening": "聆听",
    "compact": "精简歌词", "standard": "标准歌词", "immersive": "沉浸歌词",
    "plugins": "插件", "library": "素材库", "folders": "文件夹", "playlists": "歌单",
    "settings": "设置",
}
MEDIA_NAME = re.compile(r"media/[0-9]+\.(?:png|jpe?g|bmp|webp|gif|mp4|webm|mov|mkv)")
MAX_TOTAL = 2 * 1024**3
MAX_MANIFEST = 256 * 1024


def load_profiles(settings):
    profiles = {"default": Appearance.load(settings)}
    try:
        pages = json.loads(settings.value("beaute/pages", "{}"))
    except (ValueError, TypeError):
        return profiles
    if isinstance(pages, dict):
        for key, raw in pages.items():
            if key in PAGES and key != "default" and isinstance(raw, dict):
                profiles[key] = Appearance.parse(raw)
    return profiles


def save_profiles(settings, profiles):
    profiles["default"].save(settings)
    pages = {key: asdict(opt) for key, opt in profiles.items() if key != "default"}
    settings.setValue("beaute/pages", json.dumps(pages, ensure_ascii=False))


def write_pack(destination, profiles):
    target = Path(destination)
    pages = {}
    sources = {}
    total = 0
    for key, options in profiles.items():
        name = ""
        if options.mode in MEDIA:
            if not options.path or options.path.startswith(("\\\\", "//")):
                raise ValueError(f"{PAGES[key]}需要可用的本地壁纸")
            source = Path(options.path).resolve(strict=True)
            if source == target.resolve() or not source.is_file():
                raise ValueError("请选择不同于壁纸文件的主题包路径")
            if source not in sources:
                name = f"media/{len(sources)}{source.suffix.lower()}"
                if not MEDIA_NAME.fullmatch(name):
                    raise ValueError("不支持的壁纸格式")
                size = source.stat().st_size
                if not size:
                    raise ValueError("无法打包空壁纸文件")
                total += size
                if total > MAX_TOTAL:
                    raise ValueError("主题包媒体总大小超过 2 GiB")
                sources[source] = name
            name = sources[source]
        pages[key] = asdict(replace(options, path=name))
    manifest = json.dumps({"version": 1, "pages": pages}, ensure_ascii=False).encode()
    if len(manifest) > MAX_MANIFEST:
        raise ValueError("主题配置过大")
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        with zipfile.ZipFile(temporary, "w") as archive:
            archive.writestr("theme.json", manifest)
            for source, name in sources.items():
                archive.write(source, name)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def read_pack(filename, directory):
    """Write only referenced files to generated names in a fresh staging directory."""
    with zipfile.ZipFile(filename) as archive:
        entries = archive.infolist()
        names = set(archive.namelist())
        if (len(entries) != len(names) or len(names) > len(PAGES) + 1
                or "theme.json" not in names or archive.getinfo("theme.json").file_size > MAX_MANIFEST
                or sum(item.file_size for item in entries) > MAX_TOTAL + MAX_MANIFEST
                or any(item.compress_type != zipfile.ZIP_STORED for item in entries)):
            raise ValueError("主题包结构或大小不符合要求")
        data = json.loads(archive.read("theme.json"))
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("无法识别主题包版本")
        pages = data.get("pages")
        if not isinstance(pages, dict) or "default" not in pages:
            raise ValueError("缺少全局主题")
        profiles = {}
        files = {}
        for key, raw in pages.items():
            if key not in PAGES or not isinstance(raw, dict) or raw.get("mode") not in tuple(MODES):
                raise ValueError("无效的页面或背景类型")
            opt = Appearance.parse(raw)
            path = ""
            if opt.mode in MEDIA:
                if not MEDIA_NAME.fullmatch(opt.path) or opt.path not in names:
                    raise ValueError("主题包缺少壁纸文件")
                if archive.getinfo(opt.path).file_size == 0:
                    raise ValueError("主题包中存在空壁纸")
                files[opt.path] = Path(directory) / Path(opt.path).name
                path = str(files[opt.path])
            profiles[key] = replace(opt, path=path)
        if set(files) != names - {"theme.json"}:
            raise ValueError("主题包含未引用的文件")
        for name, target in files.items():
            with archive.open(name) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
        return profiles
