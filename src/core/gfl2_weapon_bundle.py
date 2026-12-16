"""한국판 2019.4.29f1 그래픽 묶음에서 품목표가 지정한 무기 그림만 읽는다."""

import io
import re
import struct
from pathlib import Path

from src.core.gfl2_table import valid_icon_key


_PREFIX = b"UnityFS\0\0\0\0\x075.x."
_VERSION = b"2019.4.29f1\0"
_PIXEL_BYTES = 1024 * 512  # DXT5 단일 mip
_READ_ERRORS = (ValueError, OSError, EOFError, struct.error, LookupError, RuntimeError,
                TypeError, AttributeError, OverflowError, AssertionError)


def _unpack(data, size):
    from lz4.block import LZ4BlockError, decompress

    try:
        plain = decompress(data, uncompressed_size=size)
    except LZ4BlockError as exc:
        raise ValueError("손상된 그림 블록입니다.") from exc
    if len(plain) != size:
        raise ValueError("불완전한 그림 블록입니다.")
    return plain


def _read_bundle(stream, names):
    """크기와 블록 목록을 확인하고 직렬화 영역과 선택한 그림 구간만 펼친다."""
    total = stream.seek(0, io.SEEK_END)
    stream.seek(0)
    head = stream.read(32768)
    if len(head) < 64:
        return
    # 한국판 묶음 선두 32 KiB에 적용된 16바이트 반복 마스크.
    mask = bytes(a ^ b for a, b in zip(head, _PREFIX))
    repeated = (mask * 2048)[:len(head)]
    masked = int.from_bytes(head, "little") ^ int.from_bytes(repeated, "little")
    head = masked.to_bytes(len(head), "little")
    if head[16:30] != b"x\0" + _VERSION:
        return

    def read(offset, length):
        prefix = head[offset:offset + length]
        if len(prefix) == length:
            return prefix
        stream.seek(offset + len(prefix))
        data = prefix + stream.read(length - len(prefix))
        if len(data) != length:
            raise ValueError("그림 묶음이 잘렸습니다.")
        return data

    size, packed, plain, flags = struct.unpack_from(">QIII", head, 30)
    if size != total or flags != 67 or not (0 < packed <= 524288 and 24 <= plain <= 524288):
        return
    table = _unpack(read(64, packed), plain)
    count = struct.unpack_from(">I", table, 16)[0]
    pos = 20 + 10 * count
    if not count or pos + 4 > plain or struct.unpack_from(">I", table, pos)[0] != 2:
        return
    # 하나의 직렬화 파일과 바로 이어지는 동일 CAB의 이미지 스트림만 지원한다.
    start, metadata_size, tag = struct.unpack_from(">QQI", table, pos + 4)
    if start or tag != 4 or not 45 <= metadata_size <= 32_000_000:
        return
    end = table.index(b"\0", pos + 24)
    cab = table[pos + 24:end]
    if not re.fullmatch(rb"CAB-[0-9a-f]{32}", cab) or table[end + 21:] != cab + b".resS\0":
        return
    offset, resource_size, tag = struct.unpack_from(">QQI", table, end + 1)
    if offset != metadata_size or resource_size < _PIXEL_BYTES or tag:
        return

    blocks = []
    cursor, file_pos = 0, 64 + packed
    for length, stored, codec in struct.iter_unpack(">IIH", table[20:pos]):
        if not (0 < length <= 1048576 and 0 < stored <= 1048576 and codec in (0, 2, 3)):
            return
        if not codec and length != stored:
            return
        blocks.append((cursor, length, file_pos, stored, codec))
        cursor += length
        file_pos += stored
    if file_pos != total or cursor != metadata_size + resource_size:
        return

    def span(begin, length):
        result = bytearray()
        for base, size, position, stored, codec in blocks:
            if base >= begin + length:
                break
            if base + size <= begin:
                continue
            data = read(position, stored)
            if codec:
                data = _unpack(data, size)
            result.extend(data[max(0, begin - base):begin + length - base])
        return bytes(result)

    raw = span(0, metadata_size)
    header_size, file_size, version, data_offset = struct.unpack_from(">IIII", raw)
    if (file_size != metadata_size or version != 21 or raw[16] or raw[20:32] != _VERSION
            or not 45 <= header_size + 20 <= data_offset < file_size
            or struct.unpack_from("<I", raw, 32)[0] != 19
            or b"Weapon_" not in raw or b"_1024" not in raw):
        return
    from UnityPy.exceptions import TypeTreeError, UnityVersionFallbackError

    try:
        yield from _textures(raw, names, cab.decode("ascii"), resource_size, span)
    except (TypeTreeError, UnityVersionFallbackError) as exc:
        raise ValueError("지원하지 않는 그림 목록입니다.") from exc


def _textures(raw, names, archive, resource_size, span):
    from UnityPy.export.Texture2DConverter import parse_image_data
    from UnityPy.files import SerializedFile
    from UnityPy.streams import EndianBinaryReader

    # 스트림 경로는 문자열 비교에만 쓰고, 외부 파일을 여는 이미지 접근자는 쓰지 않는다.
    expected = f"archive:/{archive}/{archive}.resS"
    assets = SerializedFile(EndianBinaryReader(raw))
    for obj in assets.objects.values():
        if obj.type.name != "Texture2D":
            continue
        name = obj.peek_name()
        if name not in names:
            continue
        png = None
        try:
            texture = obj.parse_as_object()
            info = texture.m_StreamData
            if (texture.m_Name == name and (texture.m_Width, texture.m_Height) == (1024, 512)
                    and texture.m_TextureFormat == 12 and texture.m_MipCount == 1
                    and info and info.path == expected and info.size == _PIXEL_BYTES
                    and 0 <= info.offset <= resource_size - info.size):
                pixels = span(len(raw) + info.offset, info.size)
                image = parse_image_data(pixels, 1024, 512, 12, (2019, 4, 29, 1), 19)
                with io.BytesIO() as output:
                    image.save(output, format="PNG")
                    png = output.getvalue()
        except _READ_ERRORS:
            pass
        yield names[name], png


def read_weapon_images(directory: Path, keys: set[str], *, stopped=None) -> dict[str, bytes]:
    """선택한 키마다 정확히 한 건의 유효한 가로형 그림이 확인된 경우에만 반환한다."""
    names = {f"{key}_1024": key for key in keys if valid_icon_key(key, "weapon")}
    if not names:
        return {}
    found = {}
    for path in directory.iterdir():
        if stopped is not None and stopped():
            return {}
        try:
            if path.suffix.lower() != ".bundle" or path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as stream:
                # 목록 판독 도중 손상이 발견되면 해당 묶음의 부분 결과도 사용하지 않는다.
                matches = list(_read_bundle(stream, names))
        except _READ_ERRORS:
            continue
        for key, png in matches:
            found[key] = None if key in found else png
    if stopped is not None and stopped():
        return {}
    return {key: png for key, png in found.items() if png is not None}
