"""频响曲线解析、标准化和补偿曲线计算。"""

from __future__ import annotations

import codecs
import csv
import io
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import numpy as np

from .models import CurveInfo

DEFAULT_LOW_HZ = 20.0
DEFAULT_HIGH_HZ = 20000.0
MAX_BOOST_DB = 18.0
MAX_CUT_DB = -24.0

_FREQ_HEADERS = {
    "frequency",
    "frequencyhz",
    "frequencykhz",
    "freq",
    "freqhz",
    "freqkhz",
    "hz",
    "khz",
    "frequencyresponse",
    "频率",
    "频率hz",
    "频率khz",
}
_RESPONSE_PRIORITY = (
    "raw",
    "spl",
    "spldb",
    "db",
    "amplitude",
    "magnitude",
    "response",
    "smoothed",
    "target",
    "equalizedraw",
    "measured",
    "level",
)
_NEGATIVE_HEADERS = {"equalization", "equalisation", "error", "parametric", "parametriceq", "phase"}


class CurveError(ValueError):
    pass


@dataclass
class CurveData:
    freq: np.ndarray
    spl: np.ndarray

    def __post_init__(self) -> None:
        self.freq = np.asarray(self.freq, dtype=np.float64)
        self.spl = np.asarray(self.spl, dtype=np.float64)

    def __len__(self) -> int:
        return int(self.freq.size)

    @property
    def f_min(self) -> float:
        return float(self.freq.min())

    @property
    def f_max(self) -> float:
        return float(self.freq.max())

    @property
    def info(self) -> CurveInfo:
        return CurveInfo(self.f_min, self.f_max, len(self))

    def contains(self, hz: float, margin: float = 0.0) -> bool:
        return (self.f_min - margin) <= hz <= (self.f_max + margin)

    def value_at(self, hz: float) -> float:
        if len(self) == 0:
            raise CurveError("曲线为空")
        if not self.contains(hz):
            raise CurveError(f"曲线不包含 {hz:g} Hz")
        return float(np.interp(math.log10(hz), np.log10(self.freq), self.spl))

    def normalized(self, anchor_hz: float = 1000.0, require_anchor: bool = True) -> "CurveData":
        try:
            anchor = self.value_at(anchor_hz)
        except CurveError:
            if require_anchor:
                raise CurveError("曲线需要覆盖 1 kHz 才能进行补偿计算")
            anchor = float(np.median(self.spl))
        return CurveData(self.freq.copy(), self.spl - anchor)


@dataclass
class ParsedCurve:
    curve: CurveData
    detected_header: bool
    frequency_column: int
    response_column: int
    columns: list[str]
    delimiter: str
    frequency_scale: float
    warnings: list[str] = field(default_factory=list)


@dataclass
class CorrectionCurve:
    freq: np.ndarray
    gain_db: np.ndarray
    low_hz: float
    high_hz: float
    anchor_hz: float
    warnings: list[str] = field(default_factory=list)
    source: CurveData | None = None
    target: CurveData | None = None

    def evaluate(self, hz: np.ndarray | float) -> np.ndarray:
        values = np.asarray(hz, dtype=np.float64)
        return np.interp(np.log10(values), np.log10(self.freq), self.gain_db)

    @property
    def max_boost(self) -> float:
        return float(np.max(self.gain_db)) if self.gain_db.size else 0.0

    @property
    def max_cut(self) -> float:
        return float(np.min(self.gain_db)) if self.gain_db.size else 0.0


def _normalize_header(value: str) -> str:
    text = value.strip().lower()
    text = text.replace("（", "(").replace("）", ")")
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text)
    return text


def _parse_number(value: str) -> float | None:
    text = str(value).strip().replace("\u00a0", " ").replace("−", "-")
    if not text:
        return None
    match = re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text)
    if not match:
        return None
    remainder = text[match.end() :].strip()
    if remainder and remainder[0].isdigit():
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _is_comment(line: str) -> bool:
    stripped = line.lstrip()
    return stripped.startswith("#") or stripped.startswith("*") or stripped.startswith("//")


def _decode_text(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig", errors="replace")
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        return data.decode("utf-16", errors="replace")
    if b"\x00" in data[:200]:
        try:
            return data.decode("utf-16", errors="replace")
        except UnicodeError:
            pass
    for encoding in ("utf-8-sig", "gb18030", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _split_line(line: str, delimiter: str | None) -> list[str]:
    if delimiter is None:
        return line.split()
    try:
        return next(csv.reader([line], delimiter=delimiter, quotechar='"', skipinitialspace=True))
    except (csv.Error, StopIteration):
        return [part.strip() for part in line.split(delimiter)]


def _prepare_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or _is_comment(stripped):
            continue
        lines.append(stripped)
    return lines


def _detect_delimiter(lines: list[str]) -> str | None:
    candidates: list[str | None] = [",", "\t", ";", None]
    sample = lines[:60]
    best: tuple[tuple[int, int, int], str | None] | None = None
    for delimiter in candidates:
        numeric_lines = 0
        cell_counts: list[int] = []
        for line in sample:
            cells = _split_line(line, delimiter)
            numeric = sum(1 for cell in cells if _parse_number(cell) is not None)
            if numeric >= 2:
                numeric_lines += 1
                cell_counts.append(len(cells))
        if numeric_lines == 0:
            continue
        mode_count = max(set(cell_counts), key=cell_counts.count) if cell_counts else 0
        score = (numeric_lines, mode_count, -candidates.index(delimiter))
        if best is None or score > best[0]:
            best = (score, delimiter)
    if best is not None:
        return best[1]
    # 没有找到明显的数字行时，按常见分隔符统计字段数，选最稳定的一个。
    for delimiter in candidates:
        if all(len(_split_line(line, delimiter)) >= 2 for line in sample[:3]):
            return delimiter
    return None


def _is_frequency_header(header: str) -> bool:
    normalized = _normalize_header(header)
    if not normalized:
        return False
    if normalized in _FREQ_HEADERS:
        return True
    if normalized.startswith("frequency") or normalized.startswith("freq"):
        return True
    if normalized in {"频率", "频率hz", "频率khz"} or normalized.startswith("频率"):
        return True
    return False


def _pick_response_column(headers: list[str], freq_column: int) -> int | None:
    normalized = [_normalize_header(item) for item in headers]
    for key in _RESPONSE_PRIORITY:
        for index, header in enumerate(normalized):
            if index == freq_column:
                continue
            if header == key:
                return index
    for index, header in enumerate(normalized):
        if index != freq_column and header not in _NEGATIVE_HEADERS:
            if header:
                return index
    return None


def _frequency_scale_from_header(header: str, detected_header: bool) -> float:
    if not detected_header:
        return 0.0
    normalized = _normalize_header(header)
    if "khz" in normalized:
        return 1000.0
    if "hz" in normalized:
        return 1.0
    return 0.0


def parse_curve_text(text: str) -> ParsedCurve:
    lines = _prepare_lines(text)
    if not lines:
        raise CurveError("文件里没有可用的数据行")

    delimiter = _detect_delimiter(lines)
    rows = [_split_line(line, delimiter) for line in lines]

    header_index: int | None = None
    headers: list[str] = []
    for index, cells in enumerate(rows[:30]):
        if not cells:
            continue
        freq_candidates = [i for i, cell in enumerate(cells) if _is_frequency_header(cell)]
        if not freq_candidates:
            continue
        response_index = _pick_response_column(cells, freq_candidates[0])
        if response_index is not None:
            header_index = index
            headers = cells
            break

    if header_index is not None:
        freq_column = next(i for i, cell in enumerate(headers) if _is_frequency_header(cell))
        response_column = _pick_response_column(headers, freq_column)
        if response_column is None:
            raise CurveError("无法在表头里找到频响数据列")
        detected_header = True
        start_index = header_index + 1
    else:
        first_numeric_index: int | None = None
        first_numeric_cells: list[str] = []
        for index, cells in enumerate(rows):
            numeric_columns = [i for i, cell in enumerate(cells) if _parse_number(cell) is not None]
            if len(numeric_columns) >= 2:
                first_numeric_index = index
                first_numeric_cells = cells
                break
        if first_numeric_index is None:
            raise CurveError("没有找到两列数字数据，无法识别为频响曲线")
        detected_header = False
        start_index = first_numeric_index
        headers = first_numeric_cells
        numeric_columns = [i for i, cell in enumerate(headers) if _parse_number(cell) is not None]
        freq_column, response_column = numeric_columns[0], numeric_columns[1]

    frequencies: list[float] = []
    levels: list[float] = []
    for cells in rows[start_index:]:
        if len(cells) <= max(freq_column, response_column):
            continue
        frequency = _parse_number(cells[freq_column])
        level = _parse_number(cells[response_column])
        if frequency is None or level is None:
            continue
        if frequency > 0 and math.isfinite(frequency) and math.isfinite(level):
            frequencies.append(frequency)
            levels.append(level)

    if len(frequencies) < 2:
        raise CurveError("有效数据点太少，无法识别为频响曲线")

    freq_array = np.asarray(frequencies, dtype=np.float64)
    level_array = np.asarray(levels, dtype=np.float64)

    scale = _frequency_scale_from_header(headers[freq_column], detected_header)
    if scale <= 0:
        # 无单位时做保守推断，AutoEQ 的 kHz 数据通常从 0.0x 开始到 20 左右。
        if float(np.max(freq_array)) <= 30.0 and float(np.min(freq_array)) < 1.0:
            scale = 1000.0
        else:
            scale = 1.0
    freq_array = freq_array * scale

    order = np.argsort(freq_array)
    freq_array = freq_array[order]
    level_array = level_array[order]

    unique_freq, inverse = np.unique(freq_array, return_inverse=True)
    if unique_freq.size != freq_array.size:
        sums = np.zeros(unique_freq.size, dtype=np.float64)
        counts = np.zeros(unique_freq.size, dtype=np.float64)
        np.add.at(sums, inverse, level_array)
        np.add.at(counts, inverse, 1.0)
        level_array = sums / counts
        freq_array = unique_freq

    if freq_array.size < 2:
        raise CurveError("去重后有效数据点太少")

    warnings: list[str] = []
    if freq_array.min() > 100.0:
        warnings.append("曲线低频从 100 Hz 以上开始，极低频不会进行补偿")
    if freq_array.max() < 8000.0:
        warnings.append("曲线高频只到 8 kHz 以下，高频不会进行补偿")

    curve = CurveData(freq_array, level_array)
    return ParsedCurve(
        curve=curve,
        detected_header=detected_header,
        frequency_column=freq_column,
        response_column=response_column,
        columns=[str(cell) for cell in headers],
        delimiter=delimiter or "空白",
        frequency_scale=scale,
        warnings=warnings,
    )


def parse_curve_file(path: Path | str) -> ParsedCurve:
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CurveError(f"读取曲线文件失败：{path.name}") from exc
    return parse_curve_text(_decode_text(data))


def write_canonical(curve: CurveData, path: Path | str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["frequency_hz", "spl_db"])
    for frequency, level in zip(curve.freq, curve.spl):
        writer.writerow([f"{frequency:.6f}", f"{level:.6f}"])
    path.write_text(buffer.getvalue(), encoding="utf-8", newline="")


def load_curve_file(path: Path | str) -> CurveData:
    parsed = parse_curve_file(path)
    if len(parsed.curve) < 2:
        raise CurveError("曲线文件无效")
    return parsed.curve


def normalize_curve(curve: CurveData, anchor_hz: float = 1000.0) -> CurveData:
    return curve.normalized(anchor_hz=anchor_hz, require_anchor=True)


def correction_curve(source: CurveData, target: CurveData) -> CorrectionCurve:
    if not source.contains(1000.0) or not target.contains(1000.0):
        raise CurveError("源耳机和目标耳机的曲线都需要覆盖 1 kHz")
    source_norm = source.normalized(1000.0)
    target_norm = target.normalized(1000.0)

    low = max(DEFAULT_LOW_HZ, source.f_min, target.f_min)
    high = min(DEFAULT_HIGH_HZ, source.f_max, target.f_max)
    if high <= low * 2.0:
        raise CurveError("两条曲线的公共频率范围太窄，无法计算补偿")
    if low >= 1000.0 or high <= 1000.0:
        raise CurveError("两条曲线的公共范围需要包含 1 kHz")

    octaves = math.log2(high / low)
    point_count = max(1024, int(math.ceil(octaves * 96.0)) + 1)
    freq = np.geomspace(low, high, point_count)
    log_freq = np.log10(freq)

    from scipy.interpolate import PchipInterpolator

    source_interp = PchipInterpolator(np.log10(source_norm.freq), source_norm.spl, extrapolate=False)
    target_interp = PchipInterpolator(np.log10(target_norm.freq), target_norm.spl, extrapolate=False)
    source_values = source_interp(log_freq)
    target_values = target_interp(log_freq)
    gain = target_values - source_values

    warnings: list[str] = []
    unclamped = gain.copy()
    if float(np.max(unclamped)) > MAX_BOOST_DB:
        warnings.append(f"补偿曲线中有超过 +{MAX_BOOST_DB:g} dB 的提升，已做限制")
    if float(np.min(unclamped)) < MAX_CUT_DB:
        warnings.append(f"补偿曲线中有低于 {MAX_CUT_DB:g} dB 的衰减，已做限制")
    gain = np.clip(gain, MAX_CUT_DB, MAX_BOOST_DB)

    return CorrectionCurve(
        freq=freq,
        gain_db=gain,
        low_hz=low,
        high_hz=high,
        anchor_hz=1000.0,
        warnings=warnings,
        source=source_norm,
        target=target_norm,
    )


def curve_summary(curve: CurveData) -> str:
    return f"{format_frequency(curve.f_min)} 至 {format_frequency(curve.f_max)}，{len(curve)} 个点"


def format_frequency(value: float) -> str:
    if value >= 1000.0:
        return f"{value / 1000.0:.1f} kHz".replace(".0 kHz", " kHz")
    return f"{value:.0f} Hz"


def curve_range(curve: CurveData) -> tuple[float, float]:
    return curve.f_min, curve.f_max


def load_curve_paths(paths: Iterable[Path | str]) -> list[CurveData]:
    return [load_curve_file(path) for path in paths]
